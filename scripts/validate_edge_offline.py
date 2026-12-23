"""Inert process/wait4 and read-only ledger restore fixture. Never run Docker/Agent."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.vision_standalone_review import digest, save_once
from adaptive_agent_harness.runtime.child_measurement import MeasuredChild
from adaptive_agent_harness.runtime.edge_validation import (
    EdgeValidationAuthority,
    EdgeValidationSessionPolicy,
)
from adaptive_agent_harness.runtime.vision_standalone import approval_subjects


def restore(root):
    authority = EdgeValidationAuthority.__new__(EdgeValidationAuthority)
    authority.path = root / "fixture.sqlite"
    authority.policy = EdgeValidationSessionPolicy.model_validate_json(
        (root / "policy.json").read_bytes()
    )
    authority.db = sqlite3.connect("file:" + str(authority.path) + "?mode=ro", uri=True)
    try:
        state = authority.snapshot()
    finally:
        authority.close()
    expected = json.loads((root / "expected.json").read_bytes())
    if state["head"] != expected["head"] or not state["chain_verified"] or state["pending"]:
        raise ValueError("OFFLINE_FIXTURE_RESTORE_FAILED")
    return {
        "read_only": True,
        "fixture_chain_verified": True,
        "head": state["head"],
        "scope": "INERT_LEDGER_FIXTURE_NOT_LIVE_SESSION",
    }


def run(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    process = MeasuredChild(
        [sys.executable, "-I", "-S", "-c", "sum(x*x for x in range(100000))"],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        if process.wait(timeout=5) != 0 or not process.measurement:
            raise ValueError("INERT_CHILD_MEASUREMENT_FAILED")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
    now = datetime.now(UTC)
    scope = {"protocol": "OFFLINE_LEDGER_FIXTURE_NO_RUNTIME_COMMAND", "session_id": str(uuid4())}
    policy = EdgeValidationSessionPolicy(
        project_root=str(Path.cwd()),
        created_at=now,
        expires_at=now + timedelta(hours=8),
        review_sha256="f" * 64,
        scope_sha256=content_hash(scope),
    )
    grants = [
        dict(
            action=a,
            subject_sha256=s,
            status="APPROVED",
            approved_by="INERT_FIXTURE_ONLY",
            expires_at=policy.expires_at.isoformat(),
            review_sha256=policy.review_sha256,
        )
        for a, s in approval_subjects(scope).items()
    ]
    authority = EdgeValidationAuthority(
        root / "fixture.sqlite", policy, scope=scope, grants=grants, create=True
    )
    try:
        run_id = authority.reserve_operation(
            "probe",
            revision_sha256="e" * 64,
            rationale="Storage fixture, not an ABI or Docker invocation",
        )
        authority.settle_phase(run_id, "a" * 64, accepted=True)
        state = authority.snapshot()
    finally:
        authority.close()
    save_once(root / "policy.json", policy.model_dump(mode="json"))
    save_once(root / "expected.json", {"head": state["head"]})
    before = digest((root / "fixture.sqlite").read_bytes())
    child = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).absolute()), "--restore", str(root)],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    if digest((root / "fixture.sqlite").read_bytes()) != before:
        raise ValueError("OFFLINE_READONLY_FIXTURE_CHANGED")
    result = {
        "scope": "OFFLINE_INERT_PROCESSES_NOT_AGENT_BENCHMARK",
        "actual_live_runs": 0,
        "actual_docker_calls": 0,
        "actual_agent_runs": 0,
        "wait4": process.measurement,
        "separate_process_restore": json.loads(child.stdout),
        "fixture_sqlite_sha256": before,
        "inert_child_reaped": process.returncode == 0,
    }
    save_once(root / "result.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--restore", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            restore(args.restore.absolute()) if args.restore else run(args.output.absolute()),
            indent=2,
        )
    )
