"""Explicitly approved R1 orchestration over the existing Vision host lifecycle."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from adaptive_agent_harness.benchmark.vision_paired import analyze_vision_trial
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.edge_validation import EdgeBenchmarkPlan
from adaptive_agent_harness.contracts.persistence import HostCheckpoint
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.user_incubation import AgentRegistration, IncubationProject
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.state_codec import capture_host, restore_host
from adaptive_agent_harness.orchestration.user_incubation import _event
from adaptive_agent_harness.porting.edge_validation_results import (
    accepted_operation,
    benchmark_record,
    failed_operation,
    plan_memory_candidate,
    require_candidate,
)
from adaptive_agent_harness.porting.edge_validation_review import EdgeDispatchContext
from adaptive_agent_harness.porting.vision_standalone_review import digest, save_once, verify_tree
from adaptive_agent_harness.runtime.edge_validation import (
    EdgeValidationAuthority,
    EdgeValidationSessionPolicy,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def ledger(root):
    obj = EdgeValidationAuthority.__new__(EdgeValidationAuthority)
    obj.policy = EdgeValidationSessionPolicy.model_validate_json(
        (root / "session-policy.json").read_bytes()
    )
    obj.db = sqlite3.connect("file:" + str(root / "session.sqlite") + "?mode=ro", uri=True)
    try:
        return obj.snapshot()
    finally:
        obj.close()


def manager():
    return HostHarnessManager(
        ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3),
        max_concurrent=1,
        allow_priority=True,
        availability=HostResourceAvailability(
            cpu_cores=known(2, "Approved session allocatable pool, not physical CPU measurement"),
            ram_bytes=known(3 * 1024**3, "Approved session pool, separate host watchdog required"),
        ),
    )


def restore_aggregate(root):
    data = json.loads((root / "aggregate.json").read_bytes())
    review = json.loads(Path(data["review_path"]).read_bytes())
    if digest(Path(data["review_path"]).read_bytes()) != data["review_sha256"]:
        raise ValueError("EDGE_AGGREGATE_REVIEW_CHANGED")
    for name, expected in review["bound_files"].items():
        if digest(Path(name).read_bytes()) != expected:
            raise ValueError("EDGE_AGGREGATE_INPUT_CHANGED")
    verify_tree(Path(review["scope"]["runtime_root"]), review["runtime_manifest"])
    verify_tree(Path(review["scope"]["support_root"]), review["support_manifest"])
    state_root = Path(review["scope"]["execution_root"])
    state = ledger(state_root)
    if state["halted"] or state["pending"]:
        raise ValueError("EDGE_AGGREGATE_LEDGER_NOT_SAFE")
    reservations = {e["run_id"]: e for e in state["events"] if e["kind"] == "RESERVE"}
    rows = []
    for run in data["operations"]:
        if run.get("accepted") is False:
            if failed_operation(Path(run["root"]), review, state) != run:
                raise ValueError("EDGE_AGGREGATE_FAILED_OPERATION_CHANGED")
            continue
        operation = accepted_operation(Path(run["root"]), review)
        if operation["receipt_sha256"] != run["receipt_sha256"]:
            raise ValueError("EDGE_AGGREGATE_RECEIPT_CHANGED")
        if run["operation"] == "benchmark":
            rows.append(
                benchmark_record(
                    Path(run["root"]), review, reservations[operation["outcome"]["run_id"]]
                )
            )
    plan = EdgeBenchmarkPlan.model_validate(data["plan"])
    if content_hash(require_candidate(state_root, review)) != plan.candidate_evidence_sha256:
        raise ValueError("EDGE_AGGREGATE_CANDIDATE_CHANGED")
    result = analyze_vision_trial(plan, tuple(rows))
    if result != data["evaluation"]:
        raise ValueError("EDGE_AGGREGATE_EVALUATION_CHANGED")
    scheduler = HostCheckpoint.model_validate_json((root / "scheduler.json").read_bytes())
    host = manager()
    restore_host(host, scheduler, recovered=True)
    if host.resource_snapshot().reservations or host.queue():
        raise ValueError("EDGE_SCHEDULER_RECOVERY_NOT_DRAINED")
    active = HostCheckpoint.model_validate_json((root / "scheduler-before-start.json").read_bytes())
    held = manager()
    restore_host(held, active, recovered=True)
    if not held.resource_snapshot().reservations or not any(
        r.state == "UNKNOWN" for r in held.list()
    ):
        raise ValueError("EDGE_SCHEDULER_ACTIVE_RESERVATION_RECOVERY_FAILED")
    with SQLiteHarnessStateStore(root / "results.sqlite", read_only=True) as store:
        saved = store.load()
        for name in ("aggregate.json", "scheduler.json", "scheduler-before-start.json"):
            if saved.artifacts[name] != digest((root / name).read_bytes()):
                raise ValueError("EDGE_AGGREGATE_SQLITE_ARTIFACT_CHANGED")
    return {
        "read_only": True,
        "benchmark_live_verified": result["benchmark_live_verified"],
        "operations": len(data["operations"]),
        "aggregate_sha256": digest((root / "aggregate.json").read_bytes()),
        "scheduler_reservations": 0,
        "ledger_chain_verified": state["chain_verified"],
    }


def run(review_path: Path, sha: str, authorization: Path):
    context = EdgeDispatchContext(review_path, sha, "probe", authorization)
    review = context.validate(
        review_path, sha, fresh=not Path(context.review["scope"]["execution_root"]).exists()
    )
    # Keep original three exact command variants; dispatcher sees only the phase's variant.
    review = context.review
    scope = review["scope"]
    session = Path(scope["execution_root"])
    records = []
    if session.exists():
        prior = ledger(session)
        if prior["pending"] or prior["halted"] or prior["completed"]:
            raise ValueError("EDGE_SESSION_NOT_RESUMABLE")
        for root in [
            session,
            *sorted(session.glob("attempt-*"), key=lambda p: int(p.name.split("-")[-1])),
        ]:
            if (root / "live-execution-assessment.json").exists():
                assessment = json.loads((root / "live-execution-assessment.json").read_bytes())
                if assessment["status"] != "R1_OPERATION_VERIFIED":
                    failed = failed_operation(root, review, prior)
                    if failed["operation"] == "benchmark":
                        raise ValueError("EDGE_BENCHMARK_FAILED_TRIAL_HOLD_NO_RUN_DROPPING")
                    records.append(failed)
                    continue
                proof = accepted_operation(root, review)
                records.append(
                    {
                        "root": str(root),
                        "operation": proof["operation"],
                        "receipt_sha256": proof["receipt_sha256"],
                    }
                )

    def dispatch(operation):
        before = ledger(session) if session.exists() else {"used": 0}
        root = session / ("attempt-" + str(before["used"] + 1)) if session.exists() else session
        env = dict(os.environ)
        env.pop("AAH_CAMERA_REVIEW_PATH", None)
        env.pop("AAH_CWD_RECOVERY", None)
        env.update(
            AAH_EDGE_REVIEW_PATH=str(review_path.absolute()),
            AAH_EDGE_REVIEW_SHA256=sha,
            AAH_EDGE_AUTHORIZATION=str(authorization.absolute()),
            AAH_EDGE_OPERATION=operation,
        )
        command = [
            sys.executable,
            "-B",
            str(Path("scripts/run_vision_integrated_review.py").absolute()),
        ]
        # Existing driver owns subprocess groups, containers, timeout, Audit and cleanup.
        log_stem = review_path.parent / ("dispatch-" + str(uuid4()))
        with (
            log_stem.with_suffix(".stdout").open("xb") as out,
            log_stem.with_suffix(".stderr").open("xb") as err,
        ):
            completed = subprocess.run(command, env=env, stdout=out, stderr=err, check=False)
        save_once(
            log_stem.with_suffix(".json"),
            {
                "operation": operation,
                "argv": command,
                "exit_code": completed.returncode,
                "stdout_sha256": digest(log_stem.with_suffix(".stdout").read_bytes()),
                "stderr_sha256": digest(log_stem.with_suffix(".stderr").read_bytes()),
            },
        )
        if completed.returncode:
            if root.exists() and not (root / "live-execution-assessment.json").exists():
                raise RuntimeError(
                    "AUDIT_OR_CLEANUP_R1_DRIVER_FINALIZATION_UNVERIFIED:" + str(log_stem)
                )
            raise ValueError("EDGE_DISPATCH_DRIVER_EXIT:" + str(completed.returncode))
        result = accepted_operation(root, review)
        records.append(
            {"root": str(root), "operation": operation, "receipt_sha256": result["receipt_sha256"]}
        )
        return root

    if not any(r["operation"] == "probe" and r.get("accepted") is not False for r in records):
        dispatch("probe")
    baseline = next(
        (
            Path(r["root"])
            for r in records
            if r["operation"] == "harness" and r.get("accepted") is not False
        ),
        None,
    )
    if baseline is None:
        baseline = dispatch("harness")
    candidate_path = session / "candidate.json"
    if not candidate_path.exists():
        save_once(candidate_path, plan_memory_candidate(baseline, review))
    auth = json.loads(authorization.read_bytes())
    policy = EdgeValidationSessionPolicy.model_validate_json(
        (session / "session-policy.json").read_bytes()
    )
    authority = EdgeValidationAuthority(
        session / "session.sqlite", policy, scope=scope, grants=auth["grants"]
    )
    try:
        anchors = [e for e in authority.snapshot()["events"] if e["kind"] == "R1_CANDIDATE"]
        candidate_sha = digest(candidate_path.read_bytes())
        if anchors and anchors[-1]["sha256"] != candidate_sha:
            raise ValueError("INTEGRITY_CANDIDATE_CHANGED")
        if not anchors:
            authority._append({"kind": "R1_CANDIDATE", "sha256": candidate_sha})
    finally:
        authority.close()

    # Actual runner Handle is scheduled through the existing host FIFO/priority API.
    scheduler_path = session / "scheduler-checkpoint.json"
    if not scheduler_path.exists():
        host = manager()

        class Handle:
            def __init__(self):
                self.root = None
                self.failure = None

            def start(self):
                try:
                    checkpoint = session / ("scheduler-before-start-" + str(uuid4()) + ".json")
                    save_once(
                        checkpoint, capture_host(host, datetime.now(UTC)).model_dump(mode="json")
                    )
                    self.before_start = checkpoint
                    self.root = dispatch("scheduler")
                except BaseException as exc:
                    self.failure = exc
                    raise

            def stop(self):
                return (
                    self.root is not None
                    and accepted_operation(self.root, review)["operation"] == "scheduler"
                )

        first, second = Handle(), Handle()
        requests = [
            HarnessQueueRequest(
                harness_id=UUID(scope["harness_id"]),
                run_id=uuid4(),
                limits=ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3),
                priority=p,
            )
            for p in (1, 2)
        ]
        for request, handle in zip(requests, (first, second), strict=True):
            host.submit(request, handle)
        active = host.dispatch_next()
        if second.failure is not None:
            raise second.failure
        if active.request != requests[1] or second.root is None:
            raise ValueError("EDGE_SCHEDULER_ACTUAL_RUNNER_NOT_STARTED")
        host.finish(requests[1].run_id, exit_code=0)
        if not second.stop():
            raise ValueError("CLEANUP_SCHEDULER_IDEMPOTENT_STOP_FAILED")
        host.cancel(requests[0].request_id)
        if host.resource_snapshot().reservations or first.root is not None:
            raise ValueError("EDGE_SCHEDULER_RESERVATION_OR_PRIORITY_FAILED")
        save_once(
            session / "scheduler-before-start-reference.json",
            {"path": str(second.before_start), "sha256": digest(second.before_start.read_bytes())},
        )
        save_once(scheduler_path, capture_host(host, datetime.now(UTC)).model_dump(mode="json"))

    started = sum(
        e["kind"] == "RESERVE" and e["phase"] == "benchmark" for e in ledger(session)["events"]
    )
    for _ in range(started, 22):
        dispatch("benchmark")
    candidate = json.loads(candidate_path.read_bytes())
    plan = EdgeBenchmarkPlan(
        source_sha256=scope["agent_source_sha256"],
        input_sha256=scope["input_sha256"],
        image_id=scope["image_id"].removeprefix("sha256:"),
        dependency_lock_sha256=scope["static_lock_sha256"],
        measurement_sha256=scope["measurement_sha256"],
        baseline_configuration_sha256=content_hash(review["commands"]["agent"]),
        candidate_configuration_sha256=content_hash(review["commands"]["adapted"]),
        candidate_evidence_sha256=content_hash(candidate),
        candidate_ram_bytes=2 * 1024**3,
    )
    by_run = {e["run_id"]: e for e in ledger(session)["events"] if e["kind"] == "RESERVE"}
    measured = []
    for row in records:
        if row["operation"] == "benchmark":
            proof = accepted_operation(Path(row["root"]), review)
            measured.append(
                benchmark_record(Path(row["root"]), review, by_run[proof["outcome"]["run_id"]])
            )
    evaluation = analyze_vision_trial(plan, tuple(measured))
    aggregate = session / "aggregate"
    aggregate.mkdir(mode=0o700)
    save_once(
        aggregate / "aggregate.json",
        {
            "review_path": str(review_path.absolute()),
            "review_sha256": sha,
            "plan": plan.model_dump(mode="json"),
            "operations": records,
            "evaluation": evaluation,
            "phase6a": "BLOCKED / INCONCLUSIVE",
        },
    )
    save_once(aggregate / "scheduler.json", json.loads(scheduler_path.read_bytes()))
    reference = json.loads((session / "scheduler-before-start-reference.json").read_bytes())
    checkpoint = Path(reference["path"])
    if digest(checkpoint.read_bytes()) != reference["sha256"]:
        raise ValueError("INTEGRITY_SCHEDULER_START_CHECKPOINT_CHANGED")
    save_once(aggregate / "scheduler-before-start.json", json.loads(checkpoint.read_bytes()))
    state = IncubationProject(
        session_id=UUID(scope["session_id"]),
        project_root=str(Path.cwd()),
        workspace_root=str(aggregate),
        objective="Phase17 R1 measured evidence; no ARM64 device claim",
        agent=AgentRegistration.model_validate_json(Path(scope["original_manifest"]).read_bytes()),
        artifacts={
            name: digest((aggregate / name).read_bytes())
            for name in ("aggregate.json", "scheduler.json", "scheduler-before-start.json")
        },
    )
    state = _event(state, "TOOL_RESULT", {"benchmark": evaluation, "review_sha256": sha})
    with SQLiteHarnessStateStore(aggregate / "results.sqlite") as store:
        store.save(state, operation="CHECKPOINT")
    with sqlite3.connect(aggregate / "results.sqlite") as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    restored = subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(__file__).absolute()),
            "--restore-aggregate",
            str(aggregate),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    save_once(
        aggregate / "independent-restore.json",
        {"exit_code": restored.returncode, "stdout": restored.stdout, "stderr": restored.stderr},
    )
    auth = json.loads(authorization.read_bytes())
    policy = EdgeValidationSessionPolicy.model_validate_json(
        (session / "session-policy.json").read_bytes()
    )
    authority = EdgeValidationAuthority(
        session / "session.sqlite", policy, scope=scope, grants=auth["grants"]
    )
    try:
        if restored.returncode:
            authority._append(
                {"kind": "HALT", "reason": "AUDIT_AGGREGATE_INDEPENDENT_RESTORE_FAILED"}
            )
            raise ValueError("EDGE_AGGREGATE_RESTORE_FAILED:" + restored.stderr)
        last = [e for e in authority.snapshot()["events"] if e["kind"] == "RESULT"][-1]
        authority._append(
            {
                "kind": "R1_AGGREGATE",
                "sha256": digest((aggregate / "aggregate.json").read_bytes()),
                "restore_sha256": digest((aggregate / "independent-restore.json").read_bytes()),
            }
        )
        if evaluation["benchmark_live_verified"]:
            authority.complete(last["receipt_sha256"])
    finally:
        authority.close()
    return {
        "status": evaluation["status"],
        "optimization_verified": evaluation["optimization_verified"],
        "aggregate": str(aggregate),
        "actual_operations": len(records),
    }


def preserve_failure(
    review_path: Path, sha: str, exc: BaseException, authorization: Path | None = None
):
    """Append a protective stop only to this exact, already-open owned session."""
    if digest(review_path.read_bytes()) != sha:
        return
    review = json.loads(review_path.read_bytes())
    scope = review["scope"]
    session = Path(scope["execution_root"])
    reason = type(exc).__name__ + ":" + str(exc)
    missing_bound_input = isinstance(exc, FileNotFoundError) and not (
        authorization is not None
        and exc.filename is not None
        and Path(exc.filename).absolute() == authorization.absolute()
    )
    protected = missing_bound_input or any(
        tag in reason.upper()
        for tag in (
            "OOM",
            "RESOURCE",
            "AUDIT",
            "INTEGRITY",
            "CLEANUP",
            "OWNERSHIP",
            "CHANGED",
            "RESTORE_FAILED",
        )
    )
    state = None
    if (session / "session-policy.json").exists():
        policy = EdgeValidationSessionPolicy.model_validate_json(
            (session / "session-policy.json").read_bytes()
        )
        if (
            str(policy.session_id) != scope["session_id"]
            or policy.review_sha256 != sha
            or policy.scope_sha256 != content_hash(scope)
        ):
            raise ValueError("FAILURE_FINALIZER_SESSION_OWNERSHIP_MISMATCH")
        from adaptive_agent_harness.runtime.simulation_development import (
            SimulationDevelopmentAuthority,
        )

        # Safe finalization records no execution, grant or budget reset. It must
        # remain possible after grant expiry; normal dispatch still checks grants.
        authority = SimulationDevelopmentAuthority(session / "session.sqlite", policy)
        try:
            state = authority.snapshot()
            if protected and not state["halted"] and not state["completed"]:
                authority._append({"kind": "HALT", "reason": reason})
            state = authority.snapshot()
        finally:
            authority.close()
    save_once(
        review_path.parent / ("diagnostic-" + str(uuid4()) + ".json"),
        {
            "status": "HALTED" if state and state["halted"] else "HOLD",
            "first_failure": reason,
            "protected": protected,
            "ledger": state,
            "existing_driver_owns_container_cleanup": True,
            "new_live_attempt_from_finalizer": False,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--authorization", type=Path)
    parser.add_argument("--restore-aggregate", type=Path)
    args = parser.parse_args()
    if args.restore_aggregate:
        print(json.dumps(restore_aggregate(args.restore_aggregate)))
    elif args.review and args.sha256 and args.authorization:
        try:
            print(json.dumps(run(args.review, args.sha256, args.authorization), indent=2))
        except BaseException as exc:
            preserve_failure(args.review, args.sha256, exc, args.authorization)
            raise
    else:
        parser.error("Exact review, SHA and external authorization required")
