"""Pure, fail-closed acquisition/runtime review beside the existing Worker executor."""

from adaptive_agent_harness.contracts.laya_readiness import (
    InferenceReadinessEvidence,
    InferenceReadinessReport,
)


def assess_inference_readiness(evidence: InferenceReadinessEvidence) -> InferenceReadinessReport:
    e = InferenceReadinessEvidence.model_validate_json(evidence.model_dump_json())
    blockers = []
    if not e.model_manifest.sha256_complete:
        blockers.append("MODEL_FULL_SHA256_INCOMPLETE")
    for field in (
        "local_model_verified",
        "complete_local_wheel_closure_verified",
        "runtime_image_verified",
        "separate_user_namespace_verified",
        "cgroup_and_network_verified",
        "remote_code_disabled_verified",
        "memory_measurement_environment_matches",
        "fresh_execution_approval_verified",
    ):
        if not getattr(e, field):
            blockers.append(field.upper() + "_REQUIRED")
    if (
        e.memory_available_bytes is None
        or e.memory_available_bytes < e.memory_budget_bytes + e.headroom_bytes
    ):
        blockers.append("AVAILABLE_RAM_UNKNOWN_OR_INSUFFICIENT")
    if e.memory_psi_avg10 is None or e.memory_psi_avg10 > 0:
        blockers.append("MEMORY_PRESSURE_UNKNOWN_OR_PRESENT")
    for field in (
        "measured_torch_initialization_peak_rss_bytes",
        "measured_worker_loading_peak_rss_bytes",
        "measured_worker_inference_peak_rss_bytes",
    ):
        peak = getattr(e, field)
        if peak is None:
            blockers.append(field.upper() + "_UNKNOWN")
        elif peak > e.memory_budget_bytes:
            blockers.append("MEMORY_BUDGET_EXCEEDED:" + field.upper())
    return InferenceReadinessReport(
        status="BLOCKED_NOT_EXECUTABLE"
        if blockers
        else "PRECONDITIONS_OBSERVED_REQUIRES_EXECUTION_GATE",
        blockers=tuple(blockers),
    )


def verify_cpu_wheel_compatibility(wheel, requires_python, *, python_version="3.12.14"):
    """Static current-host tags/Requires-Python check; never a native ABI execution proof."""
    import platform

    from packaging.specifiers import SpecifierSet
    from packaging.tags import sys_tags
    from packaging.utils import canonicalize_name, parse_wheel_filename
    from packaging.version import Version

    from adaptive_agent_harness.contracts.environment import WheelArtifact

    wheel = WheelArtifact.model_validate_json(wheel.model_dump_json())
    if requires_python is None:
        raise ValueError("CPU_WHEEL_REQUIRES_PYTHON_UNKNOWN")
    if Version(python_version) not in SpecifierSet(requires_python):
        raise ValueError("CPU_WHEEL_PYTHON_VERSION_MISMATCH")
    if platform.python_version() != python_version:
        raise ValueError("CPU_WHEEL_RUNTIME_VERSION_MISMATCH")
    name, version, _, tags = parse_wheel_filename(wheel.filename)
    if not tags.intersection(sys_tags()):
        raise ValueError("CPU_WHEEL_ABI_TAG_MISMATCH")
    if canonicalize_name(name) == "torch" and version.local != "cpu":
        raise ValueError("CPU_ONLY_TORCH_VARIANT_REQUIRED")
    return {
        "python_requirement_compatible": True,
        "current_host_wheel_tag_compatible": True,
        "native_linking_verified": False,
        "execution_authority": False,
    }
