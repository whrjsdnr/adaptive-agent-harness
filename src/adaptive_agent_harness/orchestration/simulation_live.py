"""Read and attach completed Fixture observations without dispatch or metric invention."""

import hashlib
import json
from pathlib import Path

from adaptive_agent_harness.benchmark.px4 import validate_telemetry
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.px4 import TelemetryResult
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.contracts.simulation_incubation import (
    SimulationIncubationState,
    SimulationLiveReference,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.simulation_incubation import read_bound_json


def inspect_fixture_live(state: SimulationIncubationState, ref: SimulationLiveReference) -> dict:
    """Recheck bytes and result binding on every view; historical success is not liveness."""
    for name in (ref.scope_path, ref.receipt_path):
        path = Path(name)
        if not path.is_absolute() or not path.is_relative_to(
            Path(state.plan.request.project_root) / "artifacts"
        ):
            raise ValueError("SIMULATION_LIVE_EVIDENCE_PATH_INVALID")
        no_symlink_ancestors(path)
    scope = PX4SimulationSession.model_validate(
        read_bound_json(Path(ref.scope_path), ref.scope_sha256)
    )
    receipt = read_bound_json(Path(ref.receipt_path), ref.receipt_sha256, maximum=16 * 1024**2)
    request = state.plan.request
    if (
        request.agent.origin != "FIXTURE"
        or request.world_kind != "VERIFIED_DEFAULT"
        or scope.run_id != ref.run_id
        or scope.project_root != request.project_root
        or Path(ref.receipt_path) != Path(scope.execution_root) / "receipt.json"
        or scope.specification.agent_source_sha256 != state.plan.agent.source.content_sha256
        or scope.profile.model_dump(exclude={"workload_id"})
        != request.runtime.model_dump(exclude={"workload_id"})
        or receipt.get("scope_sha256") != content_hash(scope.model_dump(mode="json"))
        or receipt.get("status") != "LIVE_VALIDATED"
        or receipt.get("first_failure")
        or receipt.get("cleanup_failure")
        or receipt.get("audit_failure")
        or not receipt.get("host_observation", {}).get("verified")
        or receipt.get("adapter", {}).get("observe") != "OK"
    ):
        raise ValueError("SIMULATION_LIVE_BINDING_OR_OUTCOME_INVALID")
    component = receipt["component_evidence"]
    cleanup = component["cleanup"]
    actual = receipt["container_state"]
    config = actual["HostConfig"]
    if (
        actual["State"]["Running"]
        or actual["State"]["ExitCode"] != 0
        or actual["State"].get("OOMKilled") is not False
        or actual["Config"]["Image"] != request.runtime.local_runtime.image_id
        or config["Memory"] != 3 * 1024**3
        or config["NanoCpus"] != 2_000_000_000
        or config["PidsLimit"] != 128
        or config["NetworkMode"] != "none"
        or config["ReadonlyRootfs"] is not True
        or len(cleanup) != 4
        or {c["component"] for c in cleanup} != {"gazebo", "px4", "dds", "ros"}
        or not all(c["clean"] for c in cleanup)
    ):
        raise ValueError("SIMULATION_LIVE_POLICY_OR_CLEANUP_INVALID")
    # Reuse the actual bounded telemetry validator, including topic types and clock checks.
    # Rechecking historical bytes cannot issue a fresh runtime attestation. Preserve
    # the original result, and require the static check's sole missing evidence to
    # be the original observer attestation rather than a topic/schema failure.
    checked = validate_telemetry(json.dumps(component["telemetry"]).encode(), scope.profile)
    result = TelemetryResult.model_validate(receipt["result"])
    if (
        checked.error_code != "APPROVED_RUNTIME_ATTESTATION_REQUIRED"
        or result.status != "LIVE_VALIDATED"
        or checked.report_sha256 != result.report_sha256
        or [t.model_dump(exclude={"created_at"}) for t in checked.topics]
        != [t.model_dump(exclude={"created_at"}) for t in result.topics]
    ):
        raise ValueError("SIMULATION_LIVE_TELEMETRY_CHANGED")
    return {
        "run_id": str(ref.run_id),
        "warmup": ref.warmup,
        "receipt_path": ref.receipt_path,
        "receipt_sha256": ref.receipt_sha256,
        "status": "LIVE_VALIDATED",
        "elapsed_seconds": receipt["elapsed_seconds"],
        "topics": [t.model_dump(mode="json") for t in result.topics],
        "resource_samples": receipt["samples"],
        "reader_kernel_memory_peak_charged_bytes": result.kernel_memory_peak_charged_bytes,
        "capture_limit_drops": component["telemetry"]["dropped_after_capture_limit"],
        "applied_limits": {
            k: config[k]
            for k in (
                "Memory",
                "NanoCpus",
                "PidsLimit",
                "NetworkMode",
                "ReadonlyRootfs",
                "CpusetCpus",
            )
        },
        "cleanup_verified": True,
        "current_liveness": "UNKNOWN",
        "agent_processing_latency_ms": None,
        "final_agent_cpu_seconds": None,
        "lifetime_agent_rss_swap_bytes": None,
        "benchmark_status": "PARTIAL_RECEIVER_OBSERVATIONS_ONLY",
        "executed_implementation_sha256": scope.implementation_sha256,
    }


def attach_fixture_live(
    state: SimulationIncubationState,
    scope_path: Path,
    receipt_path: Path,
    receipt_sha256: str,
    *,
    warmup: bool = False,
) -> SimulationIncubationState:
    """Attach exact completed receipts; duplicate runs and changed old evidence fail closed."""
    raw, _ = read_regular(scope_path.parent, scope_path.name, 4 * 1024**2, reject_hardlinks=True)
    scope = PX4SimulationSession.model_validate_json(raw)
    ref = SimulationLiveReference(
        run_id=scope.run_id,
        scope_path=str(scope_path),
        scope_sha256=hashlib.sha256(raw).hexdigest(),
        receipt_path=str(receipt_path),
        receipt_sha256=receipt_sha256,
        warmup=warmup,
    )
    if any(old.run_id == ref.run_id for old in state.live_runs):
        raise ValueError("SIMULATION_LIVE_RUN_ALREADY_RECORDED")
    for old in state.live_runs:
        inspect_fixture_live(state, old)
    inspect_fixture_live(state, ref)
    event = SessionEvent(
        sequence=len(state.reports.audit) + 1,
        kind="RESPONSE",
        subject_sha256=content_hash(ref.model_dump(mode="json")),
        result_sha256=receipt_sha256,
        artifact_reference=str(receipt_path),
    )
    return SimulationIncubationState.model_validate(
        {
            **state.model_dump(mode="json"),
            "live_runs": [
                *(r.model_dump(mode="json") for r in state.live_runs),
                ref.model_dump(mode="json"),
            ],
            "stage": "LIVE_OBSERVED",
            "adaptation_status": "HOLD",
            "reports": SessionAudit(audit=(*state.reports.audit, event)).model_dump(mode="json"),
        }
    )
