"""Deterministic requirement checks, without optimization or runtime support guesses."""

from uuid import NAMESPACE_URL, uuid5

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

from adaptive_agent_harness.contracts import (
    AgentProfile,
    CompatibilityCheck,
    CompatibilityReport,
    CompatibilityVerdict,
    Fact,
    TargetProfile,
)
from adaptive_agent_harness.contracts.hardware_planning import EvidenceCompatibilityReport
from adaptive_agent_harness.contracts.sensors import (
    DataCompatibilityReport,
    DroneDataProfile,
    SensorRequirement,
)

V = CompatibilityVerdict


class CompatibilityEngine:
    def assess_data(
        self,
        source_hash: str,
        requirements: tuple[SensorRequirement, ...],
        profile: DroneDataProfile,
        bindings: dict[str, str],
    ) -> DataCompatibilityReport:
        """Compare sensor contracts alongside existing resource/runtime checks."""
        from .sensor_data import assess_data

        return assess_data(source_hash, requirements, profile, bindings)

    def assess_evidence(
        self, agent: AgentProfile, target: TargetProfile
    ) -> EvidenceCompatibilityReport:
        """Extend existing checks with source-bound observations; no execution authority."""
        from adaptive_agent_harness.contracts.base import content_hash
        from adaptive_agent_harness.contracts.hardware_planning import (
            EvidenceCompatibilityCheck,
            OperationalReference,
            RequirementReference,
            TargetReference,
        )
        from adaptive_agent_harness.contracts.requirements import RequirementType as T
        from adaptive_agent_harness.contracts.requirements import requirement_analysis_for

        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        target = TargetProfile.model_validate_json(target.model_dump_json())
        analysis = requirement_analysis_for(agent)
        profile_hash = content_hash(agent.model_dump(mode="json"))
        analysis_hash = content_hash(analysis.model_dump(mode="json"))
        target_data = target.model_dump(mode="json")
        base = self.assess(agent, target)
        mapping = {
            "os": ((), ("os",), ("hardware.platform.os",)),
            "architecture": ((), ("architecture",), ("hardware.platform.architecture",)),
            "cpu_capacity": ((T.CPU,), ("min_cpu_cores",), ("hardware.resources.cpu_cores",)),
            "ram_capacity": ((T.MEMORY,), ("min_ram_bytes",), ("hardware.resources.ram_bytes",)),
            "gpu": ((T.GPU,), ("gpu_required",), ("hardware.gpu_present",)),
            "cuda": ((T.GPU,), ("cuda_required",), ("deployment.cuda",)),
            "python_runtime": ((T.RUNTIME,), ("python_specifier",), ("runtimes",)),
            "deployment": ((T.ENTRYPOINT,), ("execution_mode",), ("deployment",)),
            "docker_cli": ((), ("execution_mode",), ("deployment.docker_cli",)),
            "docker_access": ((), ("execution_mode",), ("deployment.docker_access",)),
            "dependencies": ((T.DEPENDENCY,), (), ("hardware.platform", "runtimes")),
        }
        linked = []

        def link(check, rows, fields=(), paths=()):
            evidence = []
            for path in paths:
                value = target_data
                for part in path.split("."):
                    value = value[part]
                evidence.append(
                    TargetReference(path=path, snapshot=value, sha256=content_hash(value))
                )
            data = dict(
                check=check,
                requirements=tuple(
                    RequirementReference(
                        requirement_id=row.requirement_id,
                        evidence_id=content_hash(row.model_dump(mode="json")),
                    )
                    for row in rows
                ),
                operational_fields=fields,
                operational_evidence=tuple(
                    OperationalReference(
                        requirement_id=uuid5(NAMESPACE_URL, profile_hash + ":operational:" + field),
                        evidence_id=content_hash(
                            getattr(agent.requirements, field).model_dump(mode="json")
                        ),
                        field=field,
                        fact=getattr(agent.requirements, field).model_dump(mode="json"),
                    )
                    for field in fields
                ),
                target_evidence=tuple(evidence),
                unknowns=(check.reason,) if check.verdict == V.UNKNOWN else (),
                validation_conditions=(
                    "Revalidate source, analysis, operational declarations and Target fingerprints",
                    "Confirm runtime necessity, functional quality and execution policy before execution",
                ),
            )
            # Contract timestamps are not part of semantic identities.
            payload = EvidenceCompatibilityCheck.model_construct(**data).model_dump(
                mode="json", exclude={"check_id"}
            )
            linked.append(EvidenceCompatibilityCheck(check_id=content_hash(payload), **data))

        for check in base.checks:
            kinds, fields, paths = mapping[check.area.split(":")[0]]
            if ":simulation" in check.area:
                paths += ("simulated_limits",)
            link(
                check,
                [r for r in analysis.requirements if r.requirement_type in kinds],
                fields,
                paths,
            )
        # Every observation remains traceable, including absent/UNKNOWN connection categories.
        # Syntax and imports are never converted to hardware minima or granted permissions.
        for kind in T:
            rows = analysis.of_type(kind)
            link(
                CompatibilityCheck(
                    area="observation:" + kind.value,
                    verdict=V.UNKNOWN,
                    reason="Static observations do not establish runtime necessity or authorized access",
                    sources=("RequirementAnalysis:" + analysis_hash,),
                ),
                rows,
            )
        checks = tuple(item.check for item in linked)
        verdict = next(
            v
            for v in (V.UNSUPPORTED, V.UNKNOWN, V.ADAPT_REQUIRED, V.FIT)
            if any(c.verdict == v for c in checks)
        )
        return EvidenceCompatibilityReport(
            agent_profile_sha256=profile_hash,
            analysis_sha256=analysis_hash,
            target_sha256=content_hash(target_data),
            report=CompatibilityReport(
                agent_id=agent.agent_id,
                target_id=target.target_id,
                verdict=verdict,
                checks=checks,
                unknowns=tuple(f"{c.area}: {c.reason}" for c in checks if c.verdict == V.UNKNOWN),
            ),
            checks=tuple(linked),
        )

    def validate_evidence(
        self, agent: AgentProfile, target: TargetProfile, report: EvidenceCompatibilityReport
    ) -> None:
        """Recompute before consuming a saved review; hashes are bindings, not approvals."""
        from adaptive_agent_harness.contracts.base import content_hash

        report = EvidenceCompatibilityReport.model_validate_json(report.model_dump_json())
        expected = self.assess_evidence(agent, target)
        if content_hash(report.model_dump(mode="json")) != content_hash(
            expected.model_dump(mode="json")
        ):
            raise ValueError("PLANNING_CONTEXT_MISMATCH")

    def assess(self, agent: AgentProfile, target: TargetProfile) -> CompatibilityReport:
        checks: list[CompatibilityCheck] = []
        req = agent.requirements

        def record(area: str, verdict: V, reason: str, *facts: Fact) -> None:
            checks.append(
                CompatibilityCheck(
                    area=area,
                    verdict=verdict,
                    reason=reason,
                    sources=tuple(f.source for f in facts),
                )
            )

        def equal(area: str, needed: Fact, available: Fact, aliases: dict[str, str]) -> None:
            if needed.value is None or available.value is None:
                record(
                    area,
                    V.UNKNOWN,
                    "Required or target platform information is UNKNOWN",
                    needed,
                    available,
                )
                return
            a, b = str(needed.value).lower(), str(available.value).lower()
            a, b = aliases.get(a, a), aliases.get(b, b)
            record(
                area,
                V.FIT if a == b else V.UNSUPPORTED,
                "Platform matches" if a == b else "Platform mismatch; emulation is out of scope",
                needed,
                available,
            )

        equal("os", req.os, target.hardware.platform.os, {"darwin": "macos", "win32": "windows"})
        equal(
            "architecture",
            req.architecture,
            target.hardware.platform.architecture,
            {"amd64": "x86_64", "x64": "x86_64", "arm64": "aarch64"},
        )

        for area, required, actual, limit in (
            (
                "cpu_capacity",
                req.min_cpu_cores,
                target.hardware.resources.cpu_cores,
                target.simulated_limits.cpu_cores if target.simulated_limits else None,
            ),
            (
                "ram_capacity",
                req.min_ram_bytes,
                target.hardware.resources.ram_bytes,
                target.simulated_limits.ram_bytes if target.simulated_limits else None,
            ),
        ):
            if required.value is None or actual.value is None:
                record(
                    area, V.UNKNOWN, "Physical requirement or capacity is UNKNOWN", required, actual
                )
            else:
                fits = actual.value >= required.value
                record(
                    area,
                    V.FIT if fits else V.UNSUPPORTED,
                    "Physical capacity satisfies requirement"
                    if fits
                    else "Physical capacity is insufficient",
                    required,
                    actual,
                )
            if limit is not None:
                if actual.value is not None and limit > actual.value:
                    record(
                        area + ":simulation_capacity",
                        V.ADAPT_REQUIRED,
                        "Simulated limit exceeds physical capacity; it cannot create hardware resources",
                        actual,
                    )
                if required.value is None:
                    record(
                        area + ":simulation",
                        V.UNKNOWN,
                        "Requirement for simulated limit is UNKNOWN",
                        required,
                    )
                else:
                    fits = limit >= required.value
                    record(
                        area + ":simulation",
                        V.FIT if fits else V.ADAPT_REQUIRED,
                        "Simulated resource limit satisfies requirement"
                        if fits
                        else "Simulated limit is too low; revise limit, not physical hardware claim",
                        required,
                    )

        for area, required, capability in (
            ("gpu", req.gpu_required, target.hardware.gpu_present),
            ("cuda", req.cuda_required, target.deployment.cuda),
        ):
            if required.value is False:
                record(area, V.FIT, "Capability explicitly not required", required)
            elif required.value is None or capability.value is None:
                record(
                    area, V.UNKNOWN, "Requirement or capability is UNKNOWN", required, capability
                )
            else:
                record(
                    area,
                    V.FIT if capability.value else V.UNSUPPORTED,
                    "Required capability is confirmed"
                    if capability.value
                    else "Required capability unavailable",
                    required,
                    capability,
                )

        python_runtimes = [r for r in target.runtimes if r.name.lower() == "python"]
        confirmed = [r for r in python_runtimes if r.available.value is True and r.version.value]
        if req.python_specifier.value is None:
            record(
                "python_runtime",
                V.UNKNOWN,
                "Agent Python requirement is UNKNOWN",
                req.python_specifier,
            )
        elif not confirmed:
            explicitly_absent = python_runtimes and all(
                r.available.value is False for r in python_runtimes
            )
            record(
                "python_runtime",
                V.ADAPT_REQUIRED if explicitly_absent else V.UNKNOWN,
                "Python runtime needs provisioning"
                if explicitly_absent
                else "Target Python runtime is UNKNOWN",
            )
        else:
            try:
                spec = SpecifierSet(req.python_specifier.value)
                matches = any(Version(r.version.value) in spec for r in confirmed)
                record(
                    "python_runtime",
                    V.FIT if matches else V.ADAPT_REQUIRED,
                    "Python version satisfies requirement"
                    if matches
                    else "A compatible Python runtime is needed",
                    req.python_specifier,
                    *[r.version for r in confirmed],
                )
            except InvalidVersion:
                record("python_runtime", V.UNKNOWN, "Target runtime version cannot be interpreted")

        if req.execution_mode.value is None:
            record(
                "deployment", V.UNKNOWN, "Required execution mode is UNKNOWN", req.execution_mode
            )
        else:
            mode = req.execution_mode.value.value.lower()
            capability = getattr(target.deployment, mode)
            record(
                "deployment",
                V.UNKNOWN
                if capability.value is None
                else V.FIT
                if capability.value
                else V.UNSUPPORTED,
                "Execution mode not confirmed"
                if capability.value is None
                else "Execution mode available"
                if capability.value
                else "Execution mode unavailable",
                req.execution_mode,
                capability,
            )
            if mode == "docker":
                for area in ("docker_cli", "docker_access"):
                    fact = getattr(target.deployment, area)
                    verdict = (
                        V.UNKNOWN
                        if fact.value is None
                        else V.FIT
                        if fact.value
                        else V.ADAPT_REQUIRED
                    )
                    record(
                        area,
                        verdict,
                        "Docker prerequisite status; separate from hardware capacity",
                        fact,
                    )
        if agent.dependencies:
            record(
                "dependencies",
                V.UNKNOWN,
                "Dependency installation and binary/ABI compatibility not tested",
            )
        priority = (V.UNSUPPORTED, V.UNKNOWN, V.ADAPT_REQUIRED, V.FIT)
        verdict = next(v for v in priority if any(c.verdict == v for c in checks))
        return CompatibilityReport(
            agent_id=agent.agent_id,
            target_id=target.target_id,
            verdict=verdict,
            checks=tuple(checks),
            unknowns=tuple(f"{c.area}: {c.reason}" for c in checks if c.verdict == V.UNKNOWN),
        )
