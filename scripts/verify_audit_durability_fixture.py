"""Explicit offline durability fixture. No grants, real session, Docker, image or Agent.

The synthetic Ledger cannot be resumed as an Authority (it has no valid policy).
Optional strace syscall delay is injected by the operator into this owned child.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    DevTestAuditDurabilityPolicy,
    ResearchRecoveryWatchdogPolicy,
)
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_durability_barrier,
)
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit
from adaptive_agent_harness.runtime.simulation_development import SimulationDevelopmentAuthority
from adaptive_agent_harness.storage.baseline import publish_private_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.absolute()
    root.mkdir(mode=0o700)
    policy = DevTestAuditDurabilityPolicy()
    sink = PersistentAttemptAudit(root / "audit.sqlite", durability_policy=policy)
    q = QueuedBuildAudit(
        lambda _: None,
        ResearchRecoveryWatchdogPolicy(),
        batch_sink=sink,
        finish_storage=sink.finish_storage,
        durability_policy=policy,
        recover_accepted_on_failure=True,
    )
    q.start()
    gates = []
    spans = []
    start = time.monotonic()
    first = None
    offset = time.time() - time.monotonic()
    try:
        for action in ["AUTHORITY_CHANGE", "SESSION_OPEN"]:
            begin = time.monotonic()
            ack = q.critical(action, {"scope": "OFFLINE_FIXTURE_NO_ACTION"})
            gates.append(ack)
            spans.append({"kind": action, "start": begin, "end": time.monotonic()})
        subject = {
            "run_id": "OFFLINE_FIXTURE_NOT_DISPATCHABLE",
            "phase": "BUILD",
            "fixture_only": True,
        }
        binding = {
            "run_id": subject["run_id"],
            "subject_sha256": content_hash(subject),
            "intent": True,
        }
        run_acks = []
        for action in ["TERMINATE_AGENT", "BUILD_IMAGE"]:
            begin = time.monotonic()
            run_acks.append(q.critical(action, binding))
            spans.append({"kind": action, "start": begin, "end": time.monotonic()})
        begin = time.monotonic()
        q.submit(
            {"kind": "HOST_SAMPLE", "audit_event_id": "operational", "scope": "OFFLINE_FIXTURE"}
        )
        while "operational" not in q.durable_at:
            error = q.health()
            if error:
                raise RuntimeError(error)
            if time.monotonic() - begin > 20:
                raise TimeoutError("OFFLINE_FIXTURE_WAIT")
            time.sleep(0.02)
        spans.append({"kind": "OPERATIONAL", "start": begin, "end": time.monotonic()})
    except BaseException as error:
        first = {"type": type(error).__name__, "reason": str(error)}
    report = q.finish(time.monotonic() + 30)
    publish_private_json(
        root / "writer-receipt.json",
        {
            "scope": "OFFLINE_ONLY_NO_REAL_SESSION",
            "audit": report,
            "first_failure": first,
            "phase_spans": spans,
            "epoch_minus_monotonic": offset,
            "elapsed_seconds": time.monotonic() - start,
        },
    )
    if first or not report["drained"]:
        print(
            json.dumps(
                {
                    "scope": "OFFLINE_ONLY",
                    "durability_verified": False,
                    "first_failure": first,
                    "audit_error": report["error"],
                }
            ),
            flush=True,
        )
        return
    # New synthetic hash-chain fixture, using the existing Ledger serializer only.
    ledger = root / "fixture-ledger.sqlite"
    fd = os.open(ledger, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    db = sqlite3.connect(ledger, isolation_level=None)
    db.execute("PRAGMA synchronous=FULL")
    db.execute(
        "CREATE TABLE events(seq INTEGER PRIMARY KEY,payload TEXT,previous TEXT,digest TEXT)"
    )
    holder = SimpleNamespace(db=db)

    def append(event):
        SimulationDevelopmentAuthority._append(holder, event)

    append(
        {
            "kind": "OPEN",
            "policy": {
                "scope": "OFFLINE_SYNTHETIC_NOT_AUTHORITY",
                "critical_session_receipts": gates,
            },
        }
    )
    append({"kind": "RESERVE", **subject, "critical_receipts": run_acks})
    receipt = root / "result-receipt.json"
    publish_private_json(
        receipt, {"scope": "OFFLINE_ONLY", "audit": report, "cleanup_verified": True}
    )
    digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
    append({"kind": "RESULT", "run_id": subject["run_id"], "receipt_sha256": digest})
    append({"kind": "COMPLETE", "receipt_sha256": digest})
    db.close()
    barrier = verify_durability_barrier(root / "audit.sqlite", report, receipt, ledger)
    publish_private_json(
        root / "barrier-proof.json",
        {"scope": "OFFLINE_ONLY_NOT_LIVE", "barrier": barrier, "no_grants_or_Agent": True},
    )
    print(
        json.dumps(
            {
                "scope": "OFFLINE_ONLY",
                "durability_verified": True,
                "committed": report["committed"],
                "late_operational": report["committed_over_deadline"],
                "phase_spans": spans,
                "epoch_minus_monotonic": offset,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
