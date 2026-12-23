"""One newly approved capture/ABBA session; ordinary failures never reset spending."""

import hashlib
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.benchmark.simulation_paired import analyze_simulation_trial
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.contracts.simulation_benchmark import SimulationBenchmarkRun
from adaptive_agent_harness.orchestration.simulation_incubation import (
    checkpoint_simulation,
    inspect_simulation,
    read_bound_json,
)
from adaptive_agent_harness.orchestration.simulation_live import attach_fixture_live
from adaptive_agent_harness.runtime.px4_simulation import run_simulation
from adaptive_agent_harness.runtime.simulation_benchmark_replay import run_replay
from adaptive_agent_harness.runtime.simulation_benchmark_session import SimulationBenchmarkAuthority
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def run_benchmark_session(review_path: Path, approvals: tuple[IntegrationApproval, ...]) -> dict:
    digest = hashlib.sha256(review_path.read_bytes()).hexdigest()
    review = read_bound_json(review_path, digest)
    root = Path(review["output_root"])
    db = root / "authority.sqlite"
    authority = SimulationBenchmarkAuthority(db, review_path, approvals, create=not db.exists())
    try:
        if authority.snapshot()["used"] or authority.snapshot()["completed"]:
            raise ValueError("BENCHMARK_SESSION_ALREADY_USED_RESTART_DOES_NOT_RESET")
        state = inspect_simulation(root / "state.sqlite")
        capture_sha = None
        input_sha = None
        last_sha = None
        for index in range(23):
            grants = authority.reserve_index(index)
            receipt_path = None
            try:
                if index == 0:
                    scope = PX4SimulationSession.model_validate_json(
                        Path(review["capture"]["scope_path"]).read_bytes()
                    )
                    run_id = scope.run_id
                    with SQLiteHarnessStateStore(
                        Path(review["capture"]["scope_path"]).parent / "session.sqlite"
                    ) as store:
                        receipt = run_simulation(scope, store=store, **grants)
                    receipt_path = Path(scope.execution_root) / "receipt.json"
                    good = receipt["status"] == "LIVE_VALIDATED" and not receipt.get(
                        "audit_failure"
                    )
                else:
                    attempt = review["replay_attempts"][index - 1]
                    run_id = UUID(attempt["run_id"])
                    receipt = run_replay(review, attempt, input_sha, grants)
                    receipt_path = Path(attempt["output"]) / "receipt.json"
                    good = receipt["status"] == "MEASURED"
                last_sha = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
                authority.settle(
                    run_id,
                    receipt_sha256=last_sha,
                    safety_failure=None if good else "BENCHMARK_STOP_ON_FIRST_FAILURE",
                )
                if not good:
                    raise RuntimeError("BENCHMARK_ATTEMPT_FAILED_CLOSED")
                if index == 0:
                    capture_sha = last_sha
                    input_sha = authority.bind_capture(receipt_path, last_sha)
                    state = attach_fixture_live(
                        state, Path(review["capture"]["scope_path"]), receipt_path, last_sha
                    )
                    bound = state.benchmark_trial.plan.model_copy(
                        update={"input_sha256": input_sha, "capture_receipt_sha256": capture_sha}
                    )
                    state = state.model_copy(
                        update={
                            "benchmark_trial": state.benchmark_trial.model_copy(
                                update={"plan": bound}
                            )
                        }
                    )
                    checkpoint_simulation(state, root / "state.sqlite")
                else:
                    trial = state.benchmark_trial
                    m = receipt["measurement"]
                    captured = read_bound_json(
                        root / "input/input.json", input_sha, maximum=2 * 1024**2
                    )
                    if m["processed"] != len(captured["records"]) * trial.plan.rounds:
                        raise ValueError("BENCHMARK_REPLAY_COUNT_CHANGED")
                    keys = (
                        "processing_mean_seconds",
                        "processing_p95_seconds",
                        "processing_wall_seconds",
                        "processed",
                        "output_sha256",
                        "final_cpu_seconds",
                        "lifetime_rss_bytes",
                        "sampled_rss_swap_bytes",
                        "lifetime_rss_swap_bytes",
                        "swap_disabled_kernel_verified",
                        "queue_capacity",
                        "queue_peak",
                        "queue_drops",
                        "invalid_outputs",
                        "exit_code",
                        "timeout",
                        "cleanup_verified",
                    )
                    measured = SimulationBenchmarkRun(
                        **{k: m[k] for k in keys},
                        run_id=run_id,
                        plan_sha256=trial.plan.digest,
                        input_sha256=input_sha,
                        fixture_sha256=trial.plan.fixture_sha256,
                        arm=attempt["arm"],
                        order=attempt["order"],
                        evidence=receipt.get("evidence", "SIMULATED"),
                        started_monotonic=receipt["started_monotonic"],
                        finished_monotonic=receipt["finished_monotonic"],
                        audit_verified=receipt["host_observation"]["verified"],
                        policy_verified=receipt.get("policy_verified", False),
                        core_fit=ContainerHarnessSpecification.model_validate(
                            review["baseline_harness"]
                            if attempt["arm"] == "A"
                            else review["adapted_harness"]
                        ).compatibility.verdict.value
                        == "FIT",
                        container_cpu_percent_peak=max(
                            (r["cpu_percent"] for r in receipt["samples"]), default=None
                        ),
                        container_memory_sampled_peak_bytes=max(
                            (r["container_ram_bytes"] for r in receipt["samples"]), default=None
                        ),
                        receipt_path=str(receipt_path),
                        receipt_sha256=last_sha,
                    )
                    trial = trial.model_copy(
                        update={
                            "runs": (*trial.runs, measured),
                            "status": "COMPLETED" if index == 22 else "PREPARED",
                        }
                    )
                    state = state.model_copy(update={"benchmark_trial": trial})
                if index:
                    event = SessionEvent(
                        sequence=len(state.reports.audit) + 1,
                        kind="RESPONSE",
                        subject_sha256=content_hash({"index": index, "run_id": str(run_id)}),
                        result_sha256=last_sha,
                        artifact_reference=str(receipt_path),
                    )
                    state = state.model_copy(
                        update={"reports": SessionAudit(audit=(*state.reports.audit, event))}
                    )
                checkpoint_simulation(state, root / "state.sqlite")
            except Exception as error:
                failure = {
                    "index": index,
                    "type": type(error).__name__,
                    "reason": str(error),
                    "raw_receipt": str(receipt_path) if receipt_path is not None else None,
                }
                path = root / f"failure-{index:02d}.json"
                publish_private_json(path, failure)
                snapshot = authority.snapshot()
                if snapshot["pending"]:
                    authority.settle(
                        snapshot["events"][-1]["run_id"],
                        receipt_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                        safety_failure="BENCHMARK_DRIVER_AUDIT_OR_INTEGRITY_FAILURE",
                    )
                elif not snapshot["halted"]:
                    authority._append(
                        {"kind": "HALT", "reason": "BENCHMARK_POST_EXECUTION_INTEGRITY_FAILURE"}
                    )
                failed = state.benchmark_trial.model_copy(update={"status": "FAILED"})
                event = SessionEvent(
                    sequence=len(state.reports.audit) + 1,
                    kind="ERROR",
                    subject_sha256=content_hash(failure),
                    artifact_reference=str(path),
                )
                checkpoint_simulation(
                    state.model_copy(
                        update={
                            "stage": "BLOCKED",
                            "benchmark_trial": failed,
                            "reports": SessionAudit(audit=(*state.reports.audit, event)),
                        }
                    ),
                    root / "state.sqlite",
                )
                raise
        authority.complete(last_sha)
        analysis = analyze_simulation_trial(state.benchmark_trial)
        checkpoint_simulation(
            state.model_copy(
                update={
                    "stage": "EVALUATED",
                    "adaptation_status": "MEASURED_IMPROVEMENT"
                    if analysis["optimization_verified"]
                    else "HOLD",
                }
            ),
            root / "state.sqlite",
        )
        result = {
            "analysis": analysis,
            "authority": authority.snapshot(),
            "capture_receipt_sha256": capture_sha,
            "input_sha256": input_sha,
            "automatic_adoption": False,
        }
        publish_private_json(root / "session-receipt.json", result)
        return result
    finally:
        authority.close()
