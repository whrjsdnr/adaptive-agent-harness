"""Pure target-aware distribution planning using the existing dependency search."""

import hashlib
import json
import re
import tomllib
from email.parser import BytesParser
from typing import TYPE_CHECKING

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.analyzer import CompatibilityEngine
from adaptive_agent_harness.contracts import AgentProfile, CompatibilityVerdict, TargetProfile
from adaptive_agent_harness.contracts.base import Fact, content_hash
from adaptive_agent_harness.contracts.distributions import (
    DistributionVariant,
    HardwareCandidateResult,
    HardwareEnvironmentOption,
    HardwareResolutionPlan,
    PackageHardwareEvidence,
)
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    CompatibilityUnit,
    DependencyReconciliation,
    DistributionMetadata,
    EnvironmentSearchOption,
    WheelArtifact,
)

if TYPE_CHECKING:
    from .dependencies import EnvironmentDependencyResolver


def verify_distribution_metadata(
    wheel: WheelArtifact, raw: bytes, *, reference: str
) -> DistributionMetadata:
    """Verify pinned METADATA bytes without importing, fetching or extracting a package."""
    wheel = WheelArtifact.model_validate_json(wheel.model_dump_json())
    if len(raw) > 2 * 1024**2:
        raise ValueError("DISTRIBUTION_METADATA_SIZE_LIMIT")
    sha256 = hashlib.sha256(raw).hexdigest()
    if wheel.metadata_sha256 is None or sha256 != wheel.metadata_sha256:
        raise ValueError("REVIEWED_METADATA_HASH_REQUIRED_OR_MISMATCH")
    msg = BytesParser().parsebytes(raw)
    if (
        not msg.get("Name")
        or not msg.get("Version")
        or (canonicalize_name(msg["Name"]), Version(msg["Version"]))
        != (canonicalize_name(wheel.name), Version(wheel.version))
    ):
        raise ValueError("DISTRIBUTION_METADATA_IDENTITY_MISMATCH")
    requires = tuple(msg.get_all("Requires-Dist", []))
    if any(Requirement(text).url for text in requires):
        raise ValueError("DIRECT_DEPENDENCY_REQUIRES_REVIEW")
    if msg.get("Requires-Python"):
        SpecifierSet(msg["Requires-Python"])
    return DistributionMetadata(
        name=canonicalize_name(msg["Name"]),
        version=msg["Version"],
        requires_python=msg.get("Requires-Python"),
        requirements=requires,
        provides_extras=tuple(msg.get_all("Provides-Extra", [])),
        sha256=sha256,
        reference=reference,
        origin="WHEEL",
    )


def _inline(value: object) -> str:
    """Serialize only literal lock fields consumed by the existing resolver."""
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + "=" + _inline(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_inline(v) for v in value) + "]"
    if not isinstance(value, (str, int, bool)):
        raise ValueError("UNSUPPORTED_LOCK_LITERAL")
    return json.dumps(value)


def _variant_locks(
    locks: tuple[bytes, ...], variants: tuple[DistributionVariant, ...]
) -> tuple[bytes, ...]:
    names = {canonicalize_name(v.requirement_name) for v in variants}
    output = []
    for raw in locks:
        packages = tomllib.loads(raw.decode()).get("package", [])
        if len(packages) > 2000:
            raise ValueError("LOCK_PACKAGE_LIMIT")
        text = []
        for p in packages:
            if canonicalize_name(p["name"]) in names:
                continue
            text.append("[[package]]")
            for field in (
                "name",
                "version",
                "source",
                "dependencies",
                "optional-dependencies",
                "metadata",
            ):
                if field in p:
                    text.append(field + "=" + _inline(p[field]))
            if "wheels" in p:
                wheels = [{k: w[k] for k in ("url", "hash", "size")} for w in p["wheels"]]
                text.append("wheels=" + _inline(wheels))
        output.append(("\n".join(text) + "\n").encode())
    added = []
    for v in variants:
        if v.wheel.source_url is None:
            raise ValueError("PINNED_VARIANT_PROVENANCE_REQUIRED")
        added.extend(
            (
                "[[package]]",
                "name=" + json.dumps(canonicalize_name(v.wheel.name)),
                "version=" + json.dumps(v.wheel.version),
                "wheels="
                + _inline(
                    [
                        {
                            "url": v.wheel.source_url,
                            "hash": "sha256:" + v.wheel.sha256,
                            "size": v.wheel.size_bytes,
                        }
                    ]
                ),
            )
        )
    if added:
        output.append(("\n".join(added) + "\n").encode())
    return tuple(output)


def _wheel_abi(wheel: WheelArtifact, context: CompatibilityTarget, target: TargetProfile) -> str:
    """FIT/UNKNOWN/UNSUPPORTED for known Python ABI and Linux libc floors."""
    runtimes = [
        r
        for r in target.runtimes
        if r.name.lower() == "python"
        and r.available.value is True
        and r.version.value
        and Version(r.version.value) == Version(context.python_version)
    ]
    if not runtimes:
        return "UNKNOWN"
    abis = {r.python_abi.value for r in runtimes if r.python_abi and r.python_abi.value}
    compatible = set(context.compatible_tags)
    tags = [t for t in parse_wheel_filename(wheel.filename)[3] if str(t) in compatible]
    if not tags:
        return "UNSUPPORTED"
    uncertain = False
    for tag in tags:
        if tag.abi == "abi3":
            if not abis:
                uncertain = True
                continue
            if not any(re.fullmatch(r"cp\d+", abi) for abi in abis):
                continue
        if tag.abi not in ("none", "abi3"):
            if not abis:
                uncertain = True
                continue
            if tag.abi not in abis:
                continue
        if tag.platform == "any":
            return "FIT"
        if context.sys_platform == "linux":
            libc = target.hardware.platform.abi.value or ""
            match = re.fullmatch(r"glibc (\d+)\.(\d+)", libc)
            floor = re.match(r"manylinux_(\d+)_(\d+)_", tag.platform)
            legacy = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}
            needed = (
                tuple(map(int, floor.groups()))
                if floor
                else next((v for k, v in legacy.items() if tag.platform.startswith(k + "_")), None)
            )
            if not match or needed is None:
                uncertain = True
                continue
            if tuple(map(int, match.groups())) < needed:
                continue
        return "FIT"
    return "UNKNOWN" if uncertain else "UNSUPPORTED"


def search_hardware(
    resolver: "EnvironmentDependencyResolver",
    agent: AgentProfile,
    target: TargetProfile,
    *,
    context: CompatibilityTarget,
    locks: tuple[bytes, ...],
    metadata: tuple[DistributionMetadata, ...],
    variants: tuple[DistributionVariant, ...],
    options: tuple[HardwareEnvironmentOption, ...],
    hardware_evidence: tuple[PackageHardwareEvidence, ...] = (),
    extra_requirements: tuple[str, ...] = (),
    current_versions: dict[str, str] | None = None,
    available_wheels: tuple[WheelArtifact, ...] = (),
    max_search_steps: int = 1000,
) -> HardwareResolutionPlan:
    if not 1 <= len(options) <= 32 or len({o.candidate_id for o in options}) != len(options):
        raise ValueError("INVALID_HARDWARE_OPTIONS")
    if len(variants) > 256 or len({v.variant_id for v in variants}) != len(variants):
        raise ValueError("INVALID_DISTRIBUTION_VARIANTS")
    if not 1 <= len(locks) <= 31 or len(metadata) > 4096 or len(hardware_evidence) > 4096:
        raise ValueError("HARDWARE_INPUT_LIMIT")
    if not 1 <= max_search_steps <= 10000:
        raise ValueError("INVALID_RESOLUTION_SEARCH_BUDGET")
    # Revalidate boundary values, including model_copy callers.
    agent = AgentProfile.model_validate_json(agent.model_dump_json())
    target = TargetProfile.model_validate_json(target.model_dump_json())
    context = CompatibilityTarget.model_validate_json(context.model_dump_json())
    variants = tuple(DistributionVariant.model_validate_json(v.model_dump_json()) for v in variants)
    options = tuple(
        HardwareEnvironmentOption.model_validate_json(o.model_dump_json()) for o in options
    )
    metadata = tuple(
        DistributionMetadata.model_validate_json(m.model_dump_json()) for m in metadata
    )
    hardware_evidence = tuple(
        PackageHardwareEvidence.model_validate_json(p.model_dump_json()) for p in hardware_evidence
    )
    available_wheels = tuple(
        WheelArtifact.model_validate_json(w.model_dump_json()) for w in available_wheels
    )
    by_id = {v.variant_id: v for v in variants}
    compatibility = CompatibilityEngine().assess(agent, target)
    shared_bad = [
        "TARGET:" + c.area + ":" + c.reason
        for c in compatibility.checks
        if c.verdict == CompatibilityVerdict.UNSUPPORTED
        or (
            c.verdict == CompatibilityVerdict.ADAPT_REQUIRED
            and c.area.startswith(("cpu_capacity", "ram_capacity"))
        )
    ]
    shared_unknown = [
        "TARGET_UNKNOWN:" + c.area
        for c in compatibility.checks
        if c.verdict in (CompatibilityVerdict.UNKNOWN, CompatibilityVerdict.ADAPT_REQUIRED)
        and c.area != "dependencies"  # Actual installation stays UNKNOWN in the retained report.
    ]
    aliases = {
        "linux": "linux",
        "windows": "win32",
        "win32": "win32",
        "macos": "darwin",
        "darwin": "darwin",
        "amd64": "x86_64",
        "x64": "x86_64",
        "arm64": "aarch64",
    }
    for field, actual in (("os", context.sys_platform), ("architecture", context.architecture)):
        value = getattr(target.hardware.platform, field).value
        if value is None:
            shared_unknown.append("TARGET_CONTEXT_UNKNOWN:" + field)
        elif aliases.get(value.lower(), value.lower()) != aliases.get(
            actual.lower(), actual.lower()
        ):
            shared_bad.append("TARGET_CONTEXT_MISMATCH:" + field)
    results, remaining = [], max_search_steps
    for option in options:
        if (
            len(set(option.variant_ids)) != len(option.variant_ids)
            or set(option.variant_ids) - by_id.keys()
        ):
            raise ValueError("INVALID_VARIANT_REFERENCE")
        chosen = tuple(by_id[n] for n in option.variant_ids)
        replaced = {canonicalize_name(v.requirement_name) for v in chosen}
        if len(replaced) != len(chosen):
            raise ValueError("MULTIPLE_VARIANTS_FOR_ONE_DISTRIBUTION")
        bad, unknown, refs = list(shared_bad), list(shared_unknown), set()
        if option.scope == "CPU_ONLY" and (
            agent.requirements.gpu_required.value is True
            or agent.requirements.cuda_required.value is True
        ):
            bad.append("AGENT_GPU_OR_CUDA_REQUIREMENT_MUST_BE_PRESERVED")
        candidate_metadata = tuple(m for m in metadata if canonicalize_name(m.name) not in replaced)
        for variant in chosen:
            refs.update(variant.evidence_references)
            fit = _wheel_abi(variant.wheel, context, target)
            if fit == "UNSUPPORTED":
                bad.append("WHEEL_ABI_OR_TAG_INCOMPATIBLE:" + variant.wheel.filename)
            elif fit == "UNKNOWN":
                unknown.append("WHEEL_ABI_OR_RUNTIME_UNKNOWN:" + variant.wheel.filename)
            if (
                agent.requirements.gpu_required.value is True
                or agent.requirements.cuda_required.value is True
            ):
                if variant.compute.value == "CPU_ONLY":
                    bad.append("VARIANT_CANNOT_SATISFY_AGENT_GPU_REQUIREMENT:" + variant.variant_id)
                elif variant.compute.value is None:
                    unknown.append("VARIANT_GPU_CAPABILITY_EVIDENCE_REQUIRED:" + variant.variant_id)
            if variant.metadata is None:
                unknown.append("VARIANT_METADATA_REQUIRED:" + variant.variant_id)
            else:
                # A per-archive override avoids conflating same-version CPU/GPU Wheels.
                bound = variant.metadata_for_wheel_sha256 == variant.wheel.sha256
                candidate_metadata += (
                    variant.metadata
                    if bound
                    else variant.metadata.model_copy(update={"origin": "UNBOUND_CACHE"}),
                )
                if not bound:
                    unknown.append("VARIANT_WHEEL_METADATA_BINDING_REQUIRED:" + variant.variant_id)
            if option.scope == "CPU_ONLY":
                if variant.compute.value is None:
                    unknown.append("VARIANT_COMPUTE_EVIDENCE_REQUIRED:" + variant.variant_id)
                elif variant.compute.value != "CPU_ONLY":
                    bad.append("VARIANT_NOT_CPU_ONLY:" + variant.variant_id)
            if variant.compute.value == "CUDA_REQUIRED":
                for label, fact in (
                    ("GPU", target.hardware.gpu_present),
                    ("CUDA", target.deployment.cuda),
                ):
                    if fact.value is False:
                        bad.append("REQUIRED_VARIANT_CAPABILITY_UNAVAILABLE:" + label)
                    elif fact.value is None:
                        unknown.append("REQUIRED_VARIANT_CAPABILITY_UNKNOWN:" + label)
            for lib in variant.native_libraries:
                refs.add(lib.evidence_reference)
                if lib.available.value is False:
                    bad.append("NATIVE_LIBRARY_UNAVAILABLE:" + lib.name)
                elif lib.available.value is None:
                    unknown.append("NATIVE_LIBRARY_UNKNOWN:" + lib.name)
        if remaining > 0:
            pins = tuple(v.requirement_name + "==" + v.wheel.version for v in chosen)
            base_plan = resolver.search(
                agent,
                locks=_variant_locks(locks, chosen),
                metadata=candidate_metadata,
                options=(
                    EnvironmentSearchOption(
                        candidate_id=option.candidate_id,
                        strategy="PACKAGE_VERSIONS",
                        agent_source_sha256=agent.source.content_sha256,
                        preserves_required_features="YES",
                        units=(
                            CompatibilityUnit(
                                name="target",
                                target=context,
                                requirements=extra_requirements + pins,
                            ),
                        ),
                    ),
                ),
                current_python=context.python_version,
                current_versions=current_versions or {},
                available_wheels=available_wheels,
                max_search_steps=remaining,
            )
            unit = base_plan.candidates[0].units[0]
            reconciliation, wheels, source_wheels, diff = (
                unit.reconciliation,
                unit.required_wheels,
                unit.wheel_builds,
                unit.dependency_diff,
            )
            remaining -= reconciliation.search_steps
            unknown.extend(unit.unknowns)
            new_bytes = sum(w.size_bytes for w in unit.new_downloads)
            derived_hashes = base_plan.lock_sha256
        else:
            reconciliation = DependencyReconciliation(
                status="SEARCH_LIMIT",
                search_steps=0,
                reasons=("RESOLUTION_SEARCH_BUDGET_EXHAUSTED",),
            )
            wheels, source_wheels, diff, new_bytes = (), (), {}, None
            derived_hashes = ()
        if reconciliation.status != "SATISFIABLE":
            unknown.extend(reconciliation.reasons)
        if source_wheels:
            unknown.append("SOURCE_WHEEL_BUILDS_REQUIRED")
        selected = reconciliation.selected_versions
        selected_meta = {(canonicalize_name(m.name), m.version): m for m in candidate_metadata}
        gpu = set()
        for proof in hardware_evidence:
            name = canonicalize_name(proof.name)
            if name not in selected:
                continue
            item = selected_meta.get((name, selected[name]))
            if item is None or item.sha256 != proof.metadata_sha256:
                unknown.append("HARDWARE_METADATA_EVIDENCE_MISMATCH:" + name)
            else:
                gpu.add(name)
                refs.add(proof.reference)
        if option.scope == "CPU_ONLY" and gpu:
            bad.append("ACTIVE_GPU_DISTRIBUTION_REQUIREMENTS:" + ",".join(sorted(gpu)))
        for wheel in wheels:
            fit = _wheel_abi(wheel, context, target)
            if fit == "UNSUPPORTED":
                bad.append("WHEEL_ABI_OR_TAG_INCOMPATIBLE:" + wheel.filename)
            elif fit == "UNKNOWN":
                unknown.append("WHEEL_ABI_OR_RUNTIME_UNKNOWN:" + wheel.filename)
        for label, need, capacity in (
            ("RAM", option.min_ram_bytes, target.hardware.resources.ram_bytes),
            (
                "DISK",
                option.installed_size_bytes,
                target.hardware.resources.storage_available_bytes or Fact(),
            ),
        ):
            if need.value is None or capacity.value is None:
                unknown.append("ENVIRONMENT_" + label + "_REQUIREMENT_OR_CAPACITY_UNKNOWN")
            elif need.value > capacity.value:
                bad.append("ENVIRONMENT_" + label + "_CAPACITY_EXCEEDED")
            if (
                label == "RAM"
                and need.value
                and target.simulated_limits
                and target.simulated_limits.ram_bytes
                and need.value > target.simulated_limits.ram_bytes
            ):
                bad.append("ENVIRONMENT_RAM_LIMIT_EXCEEDED")
        for variant in chosen:
            for label, minimum, capacity in (
                ("RAM", variant.min_ram_bytes.value, target.hardware.resources.ram_bytes.value),
                (
                    "DISK",
                    variant.installed_size_bytes.value,
                    (target.hardware.resources.storage_available_bytes or Fact()).value,
                ),
            ):
                if minimum is not None and capacity is not None and minimum > capacity:
                    bad.append("VARIANT_" + label + "_CAPACITY_EXCEEDED:" + variant.variant_id)
            if (
                variant.min_ram_bytes.value
                and target.simulated_limits
                and target.simulated_limits.ram_bytes
                and variant.min_ram_bytes.value > target.simulated_limits.ram_bytes
            ):
                bad.append("VARIANT_RAM_LIMIT_EXCEEDED:" + variant.variant_id)
        if reconciliation.status == "CONFLICT":
            status = "CONFLICT"
        else:
            status = "UNSUPPORTED" if bad else "UNKNOWN" if unknown else "STATIC_FIT"
        archive_complete = bool(selected) and len(wheels) == len(selected)
        results.append(
            HardwareCandidateResult(
                candidate_id=option.candidate_id,
                scope=option.scope,
                status=status,
                reconciliation=reconciliation,
                selected_variants=option.variant_ids,
                selected_distributions=chosen,
                derived_lock_sha256=derived_hashes,
                metadata_sha256={
                    name + "==" + version: selected_meta[(name, version)].sha256
                    for name, version in selected.items()
                    if (name, version) in selected_meta
                },
                selected_wheels=wheels,
                source_wheels_needed=source_wheels,
                dependency_diff=diff,
                gpu_dependencies=tuple(sorted(gpu)),
                reasons=tuple(sorted(set(bad + unknown))),
                evidence_references=tuple(sorted(refs)),
                declared_archive_bytes=sum(w.size_bytes for w in wheels)
                if archive_complete
                else None,
                new_download_bytes=new_bytes if archive_complete else None,
                known_registry_archive_bytes=sum(w.size_bytes for w in wheels)
                if selected
                else None,
                known_registry_download_bytes=new_bytes if selected else None,
                installed_size_bytes=option.installed_size_bytes,
                min_ram_bytes=option.min_ram_bytes,
            )
        )
    eligible = [r for r in results if r.status == "STATIC_FIT"]
    # CPU preference never overrides explicit GPU requirements or unknown evidence.
    best = min(
        eligible,
        key=lambda r: (
            r.scope != "CPU_ONLY" if agent.requirements.gpu_required.value is not True else False,
            r.new_download_bytes if r.new_download_bytes is not None else float("inf"),
            r.candidate_id,
        ),
        default=None,
    )
    return HardwareResolutionPlan(
        agent_source_sha256=agent.source.content_sha256,
        target_sha256=content_hash(target.model_dump(mode="json")),
        input_lock_sha256=tuple(hashlib.sha256(raw).hexdigest() for raw in locks),
        target_compatibility=compatibility,
        candidates=tuple(results),
        recommended_candidate_id=best.candidate_id if best else None,
        gpu_requirement=agent.requirements.gpu_required,
        cuda_requirement=agent.requirements.cuda_required,
        gpu_present=target.hardware.gpu_present,
        cuda_supported=target.deployment.cuda,
        approval_required=(
            "Exact official metadata URLs, counts, byte/time budgets before discovery",
            "Pinned Wheel acquisition and source builds after metadata verification",
            "Separate exact Native install / image build / functional validation approvals",
        ),
        rollback=(
            "Retain originals and existing environments; create new candidates only",
            "No automatic activation, retry, dependency omission or source mutation",
        ),
    )
