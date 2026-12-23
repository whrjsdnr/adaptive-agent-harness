"""Generate versioned container specifications from explicit, observed inputs."""

from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

from adaptive_agent_harness.analyzer import CompatibilityEngine
from adaptive_agent_harness.contracts import (
    AgentProfile,
    CompatibilityReport,
    CompatibilityVerdict,
    EvidenceKind,
    ExecutionMode,
    Fact,
    HostProfile,
    Knowledge,
    OperationalRequirements,
    ResourceLimits,
    TargetProfile,
)
from adaptive_agent_harness.contracts.campaign import AgentBinding, ResourceProposal
from adaptive_agent_harness.contracts.hardware_planning import (
    EvidenceCompatibilityReport,
    HardwareHarnessPlan,
    HarnessPlanningOption,
    PlanningField,
)
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessRequest,
    ContainerHarnessSpecification,
    ContainerPlatform,
    InstallationMode,
    NetworkMode,
    StaticReadiness,
)
from adaptive_agent_harness.contracts.requirements import (
    RequirementAnalysis,
    requirement_analysis_for,
)

from ._utils import HarnessError, content_hash, stamp_created_at, validate_mount_scope

V = CompatibilityVerdict


class HarnessSpecificationGenerator:
    @staticmethod
    def propose_device_configuration(
        target: TargetProfile,
        *,
        allowed_devices: tuple[str, ...],
        availability: dict[str, bool | None],
    ) -> dict:
        """Select a static device candidate without importing Torch or granting devices.

        Availability is caller-supplied evidence for the target runtime, not the
        development interpreter. Unknown support never enables an accelerator.
        The caller must bind the returned plan into the reviewed Harness command.
        """
        target = TargetProfile.model_validate_json(target.model_dump_json())
        order = ("cuda", "mps", "cpu")
        if (
            not isinstance(allowed_devices, tuple)
            or len(set(allowed_devices)) != len(allowed_devices)
            or set(allowed_devices) - set(order)
            or set(availability) - set(order)
            or any(v is not None and type(v) is not bool for v in availability.values())
        ):
            raise ValueError("DEVICE_POLICY_INVALID")
        system = (target.hardware.platform.os.value or "").lower()
        gpu = target.hardware.gpu_present.value is True
        compatible = {
            "cuda": gpu and system in {"linux", "ubuntu", "windows", "win32"},
            "mps": gpu and system in {"darwin", "macos"},
            "cpu": system in {"linux", "ubuntu", "darwin", "macos", "windows", "win32"},
        }
        rows = []
        for device in order:
            reasons = []
            if device not in allowed_devices:
                reasons.append("RESOURCE_POLICY_DENIED")
            if not compatible[device]:
                reasons.append("HARDWARE_UNSUPPORTED_OR_UNKNOWN")
            if availability.get(device) is not True:
                reasons.append("RUNTIME_UNAVAILABLE_OR_UNKNOWN")
            rows.append({"device": device, "eligible": not reasons, "reasons": reasons})
        selected = next((r["device"] for r in rows if r["eligible"]), None)
        inputs = {
            "target_sha256": content_hash(target.model_dump(mode="json")),
            "allowed_devices": list(allowed_devices),
            "availability": dict(availability),
        }
        return {
            **inputs,
            "input_sha256": content_hash(inputs),
            "candidates": rows,
            "selected": selected,
            "status": "STATIC_CANDIDATE" if selected else "BLOCKED_UNKNOWN",
            "automation": "AAH_AUTOMATED",
            "scope": "DECLARED_TARGET_CAPABILITIES_NOT_RUNTIME_PROBE",
            "runtime_verified": False,
            "execution_authority": False,
        }

    @staticmethod
    def propose_resource_budget(
        host: HostProfile,
        *,
        available_ram_bytes: int | None,
        cpu_quota: float | None,
        agent_bytes: int | None,
        overhead_bytes: int,
    ) -> ResourceProposal:
        """Transparent workload estimate, bounded by measured capacity; no fixed ML budget."""
        import math

        from adaptive_agent_harness.contracts.campaign import ResourceProposal

        host = HostProfile.model_validate_json(host.model_dump_json())
        total = host.hardware.resources.ram_bytes.value
        cores = host.hardware.resources.cpu_cores.value
        values = (available_ram_bytes, cpu_quota, agent_bytes, overhead_bytes)
        if type(overhead_bytes) is not int or any(
            v is not None and type(v) is not int for v in (available_ram_bytes, agent_bytes)
        ):
            raise ValueError("RESOURCE_ESTIMATE_INVALID")
        if any(
            v is not None and (type(v) not in (int, float) or not math.isfinite(v) or v < 0)
            for v in values
        ):
            raise ValueError("RESOURCE_ESTIMATE_INVALID")
        reasons, limits = [], None
        if (
            total is None
            or cores is None
            or available_ram_bytes is None
            or cpu_quota is None
            or agent_bytes is None
        ):
            reasons.append("WORKLOAD_OR_HOST_CAPACITY_UNKNOWN")
        else:
            need = math.ceil((agent_bytes + overhead_bytes) / 1024**2) * 1024**2
            # Leave a quarter of available memory outside the Harness proposal.
            ceiling = min(total, int(available_ram_bytes * 0.75))
            cpu = min(cores, cpu_quota)
            if need <= 0 or need > ceiling or cpu <= 0:
                reasons.append("HARDWARE_CAPACITY_INSUFFICIENT")
            else:
                limits = ResourceLimits(cpu_cores=float(cpu), ram_bytes=need)
                reasons.append("WORKLOAD_PLUS_OVERHEAD_ESTIMATE_REQUIRES_RUNTIME_VALIDATION")
        return ResourceProposal(
            host_sha256=content_hash(host.model_dump(mode="json")),
            limits=limits,
            available_ram_bytes=available_ram_bytes,
            host_ram_bytes=total,
            estimated_agent_bytes=agent_bytes,
            supervisor_collector_bytes=overhead_bytes,
            reasons=tuple(reasons),
        )

    @staticmethod
    def bind_agent(
        specification: ContainerHarnessSpecification,
        agent: AgentProfile,
        *,
        model_files: dict[str, str] | None = None,
        model_root: Path | str | None = None,
        io_contract: dict[str, str] | None = None,
    ) -> AgentBinding:
        """Source-bound static attachment. Does not materialize or execute the Agent."""
        from adaptive_agent_harness.contracts.campaign import AgentBinding

        specification = ContainerHarnessSpecification.model_validate_json(
            specification.model_dump_json()
        )
        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        models = model_files or {}
        if (
            specification.agent_id != agent.agent_id
            or specification.agent_source_sha256 != agent.source.content_sha256
            or specification.source_files != agent.source.file_hashes
        ):
            raise ValueError("AGENT_BINDING_SOURCE_MISMATCH")
        if models:
            from pathlib import Path

            model_root = str(Path(model_root or agent.source.root).absolute())
        return AgentBinding(
            agent_source_sha256=agent.source.content_sha256,
            hardware_sha256=specification.input_fingerprints["target"],
            specification_sha256=content_hash(specification.model_dump(mode="json")),
            argv=specification.argv,
            source_files=specification.source_files,
            model_files=models,
            model_root=str(model_root) if model_root else None,
            io_contract=io_contract or {},
        )

    def plan_hardware(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        *,
        compatibility: EvidenceCompatibilityReport | None = None,
    ) -> HardwareHarnessPlan:
        """Pure static review, separate from generate() and all executable specifications."""
        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        target = TargetProfile.model_validate_json(target.model_dump_json())
        engine = CompatibilityEngine()
        if compatibility is not None:
            engine.validate_evidence(agent, target, compatibility)
        report = engine.assess_evidence(agent, target)
        options = []
        limits, ceilings = {}, {}

        def option(field, areas, proposed, constraint):
            checks = [c for c in report.checks if c.check.area in areas]
            verdict = next(
                v
                for v in (V.UNSUPPORTED, V.UNKNOWN, V.ADAPT_REQUIRED, V.FIT)
                if any(c.check.verdict == v for c in checks)
            )
            options.append(
                HarnessPlanningOption(
                    field=field,
                    verdict=verdict,
                    proposed_value=proposed,
                    constraint=constraint,
                    check_ids=tuple(c.check_id for c in checks),
                    reason="; ".join(dict.fromkeys(c.check.reason for c in checks)),
                    expected_impact="Compatibility review only; runtime sufficiency and performance effect are unmeasured",
                    risks=(
                        "Static evidence may be incomplete; permissions and execution remain unapproved",
                    ),
                    validation_conditions=(
                        "Revalidate source, report and Target fingerprints before any later materialization",
                        "Obtain exact input, security, resource and execution approval; validate functional equivalence",
                    ),
                )
            )

        for field, required_field, area, kind in (
            ("cpu_cores", "min_cpu_cores", "cpu_capacity", PlanningField.CPU),
            ("ram_bytes", "min_ram_bytes", "ram_capacity", PlanningField.MEMORY),
        ):
            capacity = getattr(target.hardware.resources, field).value
            simulated = getattr(target.simulated_limits, field) if target.simulated_limits else None
            ceiling = (
                min(v for v in (capacity, simulated) if v is not None)
                if capacity is not None
                else None
            )
            required = getattr(agent.requirements, required_field).value
            if ceiling is not None:
                ceilings[field] = ceiling
            # A simulated limit cannot create missing physical capacity. No guessed defaults.
            proposed = (
                required
                if required is not None and ceiling is not None and required <= ceiling
                else None
            )
            if report.report.verdict == V.UNSUPPORTED:
                proposed = None
            if proposed is not None:
                limits[field] = proposed
            option(
                kind,
                (area, area + ":simulation", area + ":simulation_capacity"),
                proposed,
                "Explicit declared minimum within physical and simulated Target ceilings; not a measured optimum",
            )

        versions = []
        specifier = agent.requirements.python_specifier.value
        if specifier is not None:
            for runtime in target.runtimes:
                if (
                    runtime.name.lower() == "python"
                    and runtime.available.value is True
                    and runtime.version.value
                ):
                    try:
                        if Version(runtime.version.value) in SpecifierSet(specifier):
                            versions.append(runtime.version.value)
                    except InvalidVersion:
                        pass  # Existing compatibility check keeps invalid versions UNKNOWN.
        versions = tuple(sorted(set(versions)))
        option(
            PlanningField.PYTHON,
            ("python_runtime",),
            versions[0] if len(versions) == 1 else None,
            specifier or "Python runtime requirement UNKNOWN; do not select latest",
        )
        for field, area in ((PlanningField.GPU, "gpu"), (PlanningField.CUDA, "cuda")):
            option(
                field,
                (area,),
                getattr(agent.requirements, area + "_required").value,
                "Requirement declaration only; no device or privilege grant",
            )
        option(
            PlanningField.DEPENDENCIES,
            ("dependencies", "observation:DEPENDENCY"),
            None,
            "Resolve actual distribution metadata, markers, extras, ABI and hashes through PortingManager.resolve_hardware_environment; no version substitution",
        )
        mode = agent.requirements.execution_mode.value
        option(
            PlanningField.EXECUTION,
            ("deployment", "docker_cli", "docker_access"),
            mode.value if mode else None,
            "Declared execution mode only; host availability, sandbox and approval require separate validation; VM remains outside executable Harness support",
        )
        connection_areas = tuple(
            "observation:" + kind
            for kind in (
                "DATA_INPUT",
                "DATA_OUTPUT",
                "DATA_PIPELINE",
                "EXTERNAL_API",
                "EXTERNAL_SERVICE",
                "TOOL",
                "MODEL_ARTIFACT",
                "LOG_OUTPUT",
                "FILESYSTEM",
                "NETWORK",
                "ENVIRONMENT",
            )
        )
        option(
            PlanningField.CONNECTIONS,
            connection_areas,
            None,
            "Porting Manager must bind approved adapters, data, artifacts and endpoints; no access inferred from syntax",
        )
        option(
            PlanningField.SECURITY,
            ("observation:NETWORK", "observation:FILESYSTEM", "observation:TOOL"),
            None,
            "Network none, nonprivileged execution, no new mounts, devices, capabilities or Docker socket; obtain exact policy review",
        )
        return HardwareHarnessPlan(
            compatibility=report,
            options=tuple(options),
            resource_limits=ResourceLimits(**limits) if limits else None,
            resource_ceiling=ResourceLimits(**ceilings) if ceilings else None,
            python_versions=versions,
        )

    def validate_hardware_plan(
        self, agent: AgentProfile, target: TargetProfile, plan: HardwareHarnessPlan
    ) -> None:
        plan = HardwareHarnessPlan.model_validate_json(plan.model_dump_json())
        expected = self.plan_hardware(agent, target)
        if content_hash(plan.model_dump(mode="json")) != content_hash(
            expected.model_dump(mode="json")
        ):
            raise ValueError("HARNESS_PLANNING_CONTEXT_MISMATCH")

    @staticmethod
    def requirement_analysis(agent: AgentProfile) -> RequirementAnalysis:
        return requirement_analysis_for(agent)

    def generate(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        host: HostProfile,
        compatibility: CompatibilityReport,
        request: ContainerHarnessRequest,
        *,
        operational_requirements: OperationalRequirements | None = None,
    ) -> ContainerHarnessSpecification:
        # Revalidate wire snapshots; do not trust mutable dictionaries or model_copy(update=...).
        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        target = TargetProfile.model_validate_json(target.model_dump_json())
        host = HostProfile.model_validate_json(host.model_dump_json())
        compatibility = CompatibilityReport.model_validate_json(compatibility.model_dump_json())
        request = ContainerHarnessRequest.model_validate_json(request.model_dump_json())
        if compatibility.agent_id != agent.agent_id or compatibility.target_id != target.target_id:
            raise HarnessError("INPUT_MISMATCH", "Compatibility report belongs to different inputs")
        if compatibility.verdict == V.UNSUPPORTED:
            raise HarnessError("UNSUPPORTED", "Compatibility report blocks generation")
        if target.based_on_host_id not in (None, host.host_id):
            raise HarnessError("INPUT_MISMATCH", "Resource simulation belongs to a different host")
        if not request.argv:
            raise HarnessError(
                "MISSING_REQUIREMENTS",
                "An explicit entrypoint is required",
                unknowns=("argv UNKNOWN; static declarations are not a confirmed command",),
            )
        timestamp = request.created_at.isoformat()

        def fact(value, source):
            return Fact(
                status=Knowledge.KNOWN,
                value=value,
                source=source,
                evidence=EvidenceKind.DECLARED,
                created_at=request.created_at,
            )

        # Additional requirements may tighten minima or fill unknowns, never silently weaken them.
        requirements = agent.requirements
        if operational_requirements is not None:
            operational_requirements = OperationalRequirements.model_validate_json(
                operational_requirements.model_dump_json()
            )
            data = requirements.model_dump()
            for field in OperationalRequirements.model_fields:
                current, extra = (
                    getattr(requirements, field),
                    getattr(operational_requirements, field),
                )
                if (
                    not isinstance(current, Fact)
                    or not isinstance(extra, Fact)
                    or extra.value is None
                ):
                    continue
                if current.value is None or current.value == extra.value:
                    data[field] = extra
                elif field in ("min_cpu_cores", "min_ram_bytes"):
                    data[field] = extra if extra.value > current.value else current
                elif field in ("gpu_required", "cuda_required"):
                    data[field] = extra if extra.value else current
                elif field == "python_specifier":
                    data[field] = fact(
                        str(SpecifierSet(f"{current.value},{extra.value}")),
                        "Intersection of Agent and operational Python requirements",
                    )
                elif (
                    field == "execution_mode"
                    and current.value == ExecutionMode.PYTHON
                    and extra.value == ExecutionMode.DOCKER
                ):
                    data[field] = extra
                elif (
                    field in ("os", "architecture")
                    and str(current.value).lower() == str(extra.value).lower()
                ):
                    data[field] = extra
                else:
                    raise HarnessError(
                        "REQUIREMENT_CONFLICT",
                        "Operational requirements contradict Agent declarations",
                    )
            requirements = OperationalRequirements.model_validate(data)
        if requirements.execution_mode.value == ExecutionMode.VM:
            raise HarnessError(
                "UNSUPPORTED", "VM execution requirements are outside container generation scope"
            )
        effective_agent = AgentProfile.model_validate(
            {**agent.model_dump(), "requirements": requirements, "requirement_analysis": None}
        )
        engine = CompatibilityEngine()
        reports = (
            compatibility,
            engine.assess(agent, target),
            engine.assess(effective_agent, target),
        )
        if any(r.verdict == V.UNSUPPORTED for r in reports):
            raise HarnessError("UNSUPPORTED", "Current requirements or target block generation")
        checks = []
        seen = set()
        for report in reports:
            for check in report.checks:
                key = (check.area, check.verdict, check.reason, check.sources)
                if key not in seen:
                    checks.append(check)
                    seen.add(key)
        verdict = next(
            v for v in (V.UNKNOWN, V.ADAPT_REQUIRED, V.FIT) if any(c.verdict == v for c in checks)
        )
        report = CompatibilityReport.model_validate(
            stamp_created_at(
                {
                    **compatibility.model_dump(mode="json"),
                    "verdict": verdict,
                    "checks": [c.model_dump(mode="json") for c in checks],
                    "unknowns": [f"{c.area}: {c.reason}" for c in checks if c.verdict == V.UNKNOWN],
                },
                timestamp,
            )
        )
        unknowns = list(report.unknowns)
        for field in OperationalRequirements.model_fields:
            observation = getattr(requirements, field)
            if isinstance(observation, Fact) and observation.evidence in (
                EvidenceKind.ESTIMATED,
                EvidenceKind.SIMULATED,
            ):
                unknowns.append(
                    f"Operational requirement {field} is {observation.evidence.value}; confirmation pending"
                )
        for field in ("working_directory", "network_required"):
            observation = getattr(request, field)
            if observation.evidence in (EvidenceKind.ESTIMATED, EvidenceKind.SIMULATED):
                unknowns.append(
                    f"Requested {field} is {observation.evidence.value}; Agent requirement not confirmed"
                )
        platform = Fact(source="Target OS or architecture UNKNOWN", created_at=request.created_at)
        target_os, architecture = (
            target.hardware.platform.os.value,
            target.hardware.platform.architecture.value,
        )
        if target_os is not None and target_os.lower() != "linux":
            raise HarnessError("UNSUPPORTED", "Only Linux container targets are supported")
        architectures = {
            "x86_64": ContainerPlatform.LINUX_AMD64,
            "amd64": ContainerPlatform.LINUX_AMD64,
            "x64": ContainerPlatform.LINUX_AMD64,
            "arm64": ContainerPlatform.LINUX_ARM64,
            "aarch64": ContainerPlatform.LINUX_ARM64,
        }
        if architecture is not None and architecture.lower() not in architectures:
            raise HarnessError("UNSUPPORTED", "Target CPU architecture is unsupported")
        if target_os is not None and architecture is not None:
            platform = fact(
                architectures[architecture.lower()],
                "Mapping from declared target OS and CPU architecture",
            )
        else:
            unknowns.append(
                "Container image platform UNKNOWN; host architecture is not substituted"
            )
        if not request.image.platforms:
            unknowns.append("Base image architecture support UNKNOWN; registry was not inspected")
        elif platform.value is not None and platform.value not in request.image.platforms:
            raise HarnessError(
                "UNSUPPORTED", "Base image does not declare the target container architecture"
            )
        if "@sha256:" not in request.image.reference:
            unknowns.append("Base image digest is not pinned; tag contents may change")
        python = request.image.python_version
        if python.value is None or python.evidence in (
            EvidenceKind.ESTIMATED,
            EvidenceKind.SIMULATED,
        ):
            unknowns.append("Base image Python runtime compatibility UNKNOWN")
        elif requirements.python_specifier.value is None:
            unknowns.append("Agent Python requirement UNKNOWN")
        else:
            try:
                if Version(python.value) not in SpecifierSet(requirements.python_specifier.value):
                    raise HarnessError(
                        "UNSUPPORTED", "Base image Python runtime violates Agent requirements"
                    )
            except InvalidVersion:
                unknowns.append("Base image Python version cannot be interpreted")
        if (
            request.image.gpu_runtime_compatible.value is False
            and request.image.gpu_runtime_compatible.evidence
            in (EvidenceKind.DECLARED, EvidenceKind.STATIC, EvidenceKind.MEASURED)
            and (
                requirements.gpu_required.value is True or requirements.cuda_required.value is True
            )
        ):
            raise HarnessError("UNSUPPORTED", "Image declares incompatible GPU runtime")
        if requirements.gpu_required.value is True or requirements.cuda_required.value is True:
            unknowns.append(
                "GPU device mapping, CUDA/TensorRT and host driver compatibility require separate verification"
            )
        limits = request.resource_limits or target.simulated_limits
        if request.resource_limits is not None and target.simulated_limits is not None:
            limits = ResourceLimits(
                created_at=request.created_at,
                cpu_cores=request.resource_limits.cpu_cores
                if request.resource_limits.cpu_cores is not None
                else target.simulated_limits.cpu_cores,
                ram_bytes=request.resource_limits.ram_bytes
                if request.resource_limits.ram_bytes is not None
                else target.simulated_limits.ram_bytes,
            )
        capacities = target.hardware.resources
        for field in ("cpu_cores", "ram_bytes"):
            value = getattr(limits, field) if limits else None
            if value is None:
                unknowns.append(
                    f"Container {field} limit UNKNOWN; no default allocation is assumed"
                )
                continue
            ceilings = [getattr(capacities, field).value]
            if target.simulated_limits is not None:
                ceilings.append(getattr(target.simulated_limits, field))
            if any(ceiling is not None and value > ceiling for ceiling in ceilings):
                raise HarnessError(
                    "RESOURCE_CONSTRAINT",
                    "Requested allocation exceeds declared target limit or capacity",
                )
            minimum = getattr(requirements, "min_" + field).value
            if minimum is not None and value < minimum:
                unknowns.append(
                    f"Configured {field} limit is below Agent minimum; revision is required"
                )
        if request.working_directory.value is None:
            unknowns.append("Agent working directory UNKNOWN; no WORKDIR is inferred")
        if request.source_complete.value is not True or request.source_complete.evidence in (
            EvidenceKind.ESTIMATED,
            EvidenceKind.SIMULATED,
        ):
            unknowns.append(
                "Source allowlist completeness UNKNOWN; analyzed-files fingerprint is not a complete backup"
            )
        if not request.source_files:
            unknowns.append("Agent source payload missing; package is preparation material only")
        if agent.requirement_analysis is not None:
            analysis = self.requirement_analysis(agent)
            unknowns.append(
                "Requirement evidence STATIC_ONLY: "
                + content_hash(analysis.model_dump(mode="json"))
            )
            unknowns.append(
                "Requirement necessity, external connections and execution remain unverified"
            )
            for name, digest in request.source_files.items():
                if name in analysis.analyzed_files and analysis.analyzed_files[name] != digest:
                    raise HarnessError(
                        "SOURCE_VERSION_MISMATCH", "Payload conflicts with requirement evidence"
                    )
        for name, digest in request.source_files.items():
            if name in agent.source.file_hashes and agent.source.file_hashes[name] != digest:
                raise HarnessError(
                    "SOURCE_VERSION_MISMATCH",
                    "Source allowlist conflicts with analyzed Agent version",
                )
            if name not in agent.source.file_hashes:
                unknowns.append(
                    f"Additional payload tracked separately from analyzed fingerprint: {name}"
                )
            if name.endswith((".so", ".dll", ".dylib", ".whl", ".bin", ".a", ".o")):
                unknowns.append(f"Binary payload target ABI/architecture UNKNOWN: {name}")
        if request.installation.mode == InstallationMode.UNRESOLVED:
            unknowns.append("Dependency installation strategy UNKNOWN")
        elif request.installation.mode == InstallationMode.NONE and agent.dependencies:
            raise HarnessError(
                "REQUIREMENT_CONFLICT", "Declared dependencies cannot be silently omitted"
            )
        elif request.installation.mode == InstallationMode.PREINSTALLED:
            if (
                request.image.dependencies_preinstalled.value is not True
                or request.image.dependencies_preinstalled.evidence
                in (EvidenceKind.ESTIMATED, EvidenceKind.SIMULATED)
            ):
                unknowns.append("Dependencies in base image are not confirmed")
        elif request.installation.mode in (InstallationMode.REQUIREMENTS, InstallationMode.PROJECT):
            unknowns.append(
                "Installer availability, dependency fetch/build hooks and target ABI require build validation"
            )
        for variable in agent.environment_variables:
            if variable.name not in request.environment_references:
                unknowns.append(f"Environment binding missing: {variable.name}")
            if variable.required.value is None:
                unknowns.append(f"Environment necessity UNKNOWN: {variable.name}")
        if request.network_required.value is None:
            unknowns.append(
                "Agent network requirement UNKNOWN; default security policy denies access"
            )
        elif (
            request.network_required.value is True
            and request.network.mode != NetworkMode.UNRESTRICTED
        ):
            unknowns.append(
                "Requested network access is blocked until the declared policy can be enforced"
            )
        if request.network.mode in (NetworkMode.ALLOWLIST, NetworkMode.UNKNOWN):
            unknowns.append(
                "Selective network policy is declarative only; effective runtime network is none"
            )
        if request.security.read_only_rootfs_compatible.value is None:
            unknowns.append(
                "Read-only root filesystem compatibility UNKNOWN; option is not applied"
            )
        if target.deployment.docker.value is not True:
            unknowns.append(
                "Target container execution not confirmed; Docker provisioning or runtime validation pending"
            )
        validate_mount_scope(request.mounts, request.allowed_host_paths)
        source_root = Path(agent.source.root)
        for mount in request.mounts:
            source = Path(mount.source)
            if not mount.read_only and (
                source.is_relative_to(source_root) or source_root.is_relative_to(source)
            ):
                raise HarnessError(
                    "UNSAFE_MOUNT", "Writable mounts must not expose original Agent source"
                )
        if request.mounts:
            unknowns.append(
                "Bind-mount permissions and socket/symlink checks must be repeated on deployment host"
            )
        unknowns = tuple(dict.fromkeys(unknowns))
        identity = content_hash(
            {
                "agent": agent.model_dump(mode="json"),
                "target": target.model_dump(mode="json"),
                "host": host.model_dump(mode="json"),
                "request": request.model_dump(mode="json"),
                "requirements": requirements.model_dump(mode="json"),
                "compatibility": report.model_dump(mode="json"),
            }
        )
        return ContainerHarnessSpecification(
            placement=request.placement,
            data_requirement=request.data_requirement,
            created_at=request.created_at,
            harness_id=uuid5(NAMESPACE_URL, "adaptive-harness:" + identity),
            agent_id=agent.agent_id,
            agent_source_sha256=agent.source.content_sha256,
            input_fingerprints={
                "agent": content_hash(agent.model_dump(mode="json")),
                "target": content_hash(target.model_dump(mode="json")),
                "host": content_hash(host.model_dump(mode="json")),
            },
            target_id=target.target_id,
            host_id=host.host_id,
            target_kind=target.kind,
            version=request.version,
            parent_harness_id=request.parent_harness_id,
            execution_mode=ExecutionMode.DOCKER,
            argv=request.argv,
            base_image=fact(request.image.reference, "Explicit base image request"),
            image=request.image,
            target_os=target.hardware.platform.os,
            target_architecture=target.hardware.platform.architecture,
            container_platform=platform,
            working_directory=request.working_directory,
            resource_limits=limits,
            environment_references=request.environment_references,
            network=request.network,
            network_required=request.network_required,
            security=request.security,
            allowed_host_paths=request.allowed_host_paths,
            mounts=request.mounts,
            source_files=request.source_files,
            support_files=request.support_files,
            source_complete=request.source_complete,
            installation=request.installation,
            operational_requirements=requirements,
            compatibility=report,
            unknowns=unknowns,
            static_readiness=StaticReadiness.REVIEW_REQUIRED
            if unknowns or verdict != V.FIT
            else StaticReadiness.STATIC_READY,
        )
