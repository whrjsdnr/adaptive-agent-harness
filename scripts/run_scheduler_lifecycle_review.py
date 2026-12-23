"""Approved-only R2 controller over the existing Vision/Audit/Scheduler lifecycle."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.porting.scheduler_lifecycle import LifecycleDispatchContext
from adaptive_agent_harness.porting.vision_standalone_review import digest, save_once
from adaptive_agent_harness.runtime.scheduler_lifecycle import (
    LifecycleAuthority,
    LifecycleSessionPolicy,
)


def context_for(review, sha, operation, authorization):
    if json.loads(review.read_bytes())["scope"]["protocol"] == "PHASE17_R4_MID_PROCESSING_STOP_V1":
        from adaptive_agent_harness.porting.mid_processing import MidProcessingDispatchContext

        return MidProcessingDispatchContext(review, sha, operation, authorization)
    return LifecycleDispatchContext(review, sha, operation, authorization)


def policy_for(raw):
    if json.loads(raw)["authority"] == "EXPLICIT_USER_PHASE17_R4_MID_PROCESSING":
        from adaptive_agent_harness.porting.mid_processing import MidProcessingPolicy

        return MidProcessingPolicy.model_validate_json(raw)
    return LifecycleSessionPolicy.model_validate_json(raw)


def snapshot(root):
    obj = LifecycleAuthority.__new__(LifecycleAuthority)
    obj.policy = policy_for((root / "session-policy.json").read_bytes())
    obj.db = sqlite3.connect("file:" + str(root / "session.sqlite") + "?mode=ro", uri=True)
    try:
        return obj.snapshot()
    finally:
        obj.close()


def authenticate(root, review, expected):
    assessment = json.loads((root / "live-execution-assessment.json").read_bytes())
    receipt = json.loads((root / "receipt.json").read_bytes())
    restored = json.loads((root / "independent-restore.json").read_bytes())
    if (
        assessment["status"] != expected
        or assessment["failures"]
        or receipt["failures"]
        or restored["exit_code"] != 0
        or assessment["receipt_sha256"] != digest((root / "receipt.json").read_bytes())
        or receipt["review_sha256"] != digest(review.read_bytes())
        or receipt["session_id"] != json.loads(review.read_bytes())["scope"]["session_id"]
    ):
        raise ValueError("LIFECYCLE_ATTEMPT_NOT_VERIFIED:" + json.dumps(assessment["failures"]))
    if expected in {
        "SCHEDULER_LIVE_STOP_VERIFIED",
        "SCHEDULER_MID_PROCESSING_STOP_VERIFIED",
    } and not receipt.get("scheduler_stop"):
        raise ValueError("LIFECYCLE_STOP_RECEIPT_MISSING")
    return receipt


def run(review, sha, authorization):
    review = review.absolute()
    mid = (
        json.loads(review.read_bytes())["scope"]["protocol"] == "PHASE17_R4_MID_PROCESSING_STOP_V1"
    )
    context = context_for(review, sha, "scheduler" if mid else "probe", authorization)
    root = Path(context.review["scope"]["execution_root"])
    context.validate(review, sha, fresh=not root.exists())
    if root.exists():
        state = snapshot(root)
        if state["completed"] or state["halted"] or state["pending"]:
            raise ValueError("LIFECYCLE_SESSION_STOPPED_OR_PENDING")

    def dispatch(operation):
        context = context_for(review, sha, operation, authorization)
        context.validate(review, sha, fresh=not root.exists())
        attempt = root / ("attempt-" + str(snapshot(root)["used"] + 1)) if root.exists() else root
        env = dict(os.environ)
        for key in ("AAH_CAMERA_REVIEW_PATH", "AAH_CWD_RECOVERY"):
            env.pop(key, None)
        env.update(
            AAH_EDGE_REVIEW_PATH=str(review),
            AAH_EDGE_REVIEW_SHA256=sha,
            AAH_EDGE_OPERATION=operation,
            AAH_EDGE_AUTHORIZATION=str(authorization.absolute()),
        )
        stem = review.parent / ("lifecycle-dispatch-" + str(uuid4()))
        with (
            stem.with_suffix(".stdout").open("xb") as out,
            stem.with_suffix(".stderr").open("xb") as err,
        ):
            child = subprocess.run(
                [sys.executable, "-B", "scripts/run_vision_integrated_review.py"],
                env=env,
                stdout=out,
                stderr=err,
                check=False,
            )
        save_once(
            stem.with_suffix(".json"),
            {
                "operation": operation,
                "exit_code": child.returncode,
                "stdout_sha256": digest(stem.with_suffix(".stdout").read_bytes()),
                "stderr_sha256": digest(stem.with_suffix(".stderr").read_bytes()),
            },
        )
        if child.returncode:
            raise RuntimeError("AUDIT_LIFECYCLE_DRIVER_FINALIZATION_UNVERIFIED:" + str(stem))
        authenticate(
            attempt,
            review,
            "LIFECYCLE_ABI_VERIFIED"
            if operation == "probe"
            else "SCHEDULER_MID_PROCESSING_STOP_VERIFIED"
            if mid
            else "SCHEDULER_LIVE_STOP_VERIFIED",
        )
        return attempt

    if not mid and (
        not root.exists()
        or not any(
            e["kind"] == "RESULT" and e.get("phase") == "probe" and e.get("accepted")
            for e in snapshot(root)["events"]
        )
    ):
        dispatch("probe")
    stopped = dispatch("scheduler")
    auth = json.loads(authorization.read_bytes())
    policy = policy_for((root / "session-policy.json").read_bytes())
    authority = context.authority_class(
        root / "session.sqlite", policy, scope=context.review["scope"], grants=auth["grants"]
    )
    try:
        authority._append(
            {
                "kind": "R2_RESTORED_STOP",
                "receipt_sha256": digest((stopped / "receipt.json").read_bytes()),
                "restore_sha256": digest((stopped / "independent-restore.json").read_bytes()),
            }
        )
        receipt = json.loads((stopped / "receipt.json").read_bytes())
        authority.complete(receipt["outcomes"][0]["journal_sha256"])
        state = authority.snapshot()
    finally:
        authority.close()
    result = {
        "SCHEDULER_LIVE_STOP_VERIFIED": True,
        "SCHEDULER_RESOURCE_RELEASE_VERIFIED": True,
        "scope": "ACTIVE_FRAME_PROCESSING_LOOP"
        if mid
        else "ORIGINAL_AGENT_PROCESS_STARTUP_SIGTERM; frames before Stop UNKNOWN",
        "ledger": state,
        "receipt_root": str(stopped),
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    if mid:
        result.update(
            SCHEDULER_MID_PROCESSING_STOP_VERIFIED=True, PARTIAL_RESULT_HANDLING_VERIFIED=True
        )
    save_once(review.parent / "lifecycle-live-result.json", result)
    return result


def finalize_failure(review, sha, failure):
    data = json.loads(review.read_bytes())
    if digest(review.read_bytes()) != sha:
        raise ValueError("LIFECYCLE_FAILURE_REVIEW_CHANGED")
    root = Path(data["scope"]["execution_root"])
    reason = type(failure).__name__ + ":" + str(failure)
    protected = any(
        k in reason.upper()
        for k in ("OOM", "RESOURCE", "AUDIT", "CLEANUP", "OWNERSHIP", "INTEGRITY", "CHANGED")
    )
    if root.exists() and (root / "session-policy.json").exists():
        from adaptive_agent_harness.runtime.simulation_development import (
            SimulationDevelopmentAuthority,
        )

        policy = policy_for((root / "session-policy.json").read_bytes())
        if str(policy.session_id) != data["scope"]["session_id"] or policy.review_sha256 != sha:
            raise ValueError("LIFECYCLE_FAILURE_OWNERSHIP_CHANGED")
        authority = SimulationDevelopmentAuthority(root / "session.sqlite", policy)
        try:
            state = authority.snapshot()
            if protected and not state["halted"] and not state["completed"]:
                authority._append({"kind": "HALT", "reason": reason})
        finally:
            authority.close()
    save_once(
        review.parent / ("lifecycle-failure-" + str(uuid4()) + ".json"),
        {"first_failure": reason, "protected": protected, "automatic_retry": False},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--authorization", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run(args.review, args.sha256, args.authorization)
        print(json.dumps({k: v for k, v in result.items() if k != "ledger"}, indent=2))
    except BaseException as exc:
        finalize_failure(args.review, args.sha256, exc)
        raise
