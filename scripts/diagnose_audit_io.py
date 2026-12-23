"""Bounded offline SQLite/export contention fixture. Never contacts Docker or executes an Agent."""

import argparse
import hashlib
import io
import json
import statistics
import time
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildKitWatchdogPolicy
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    append_attempt_audit_batch,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit
from adaptive_agent_harness.runtime.buildx_session import stream_local_image_archive
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import publish_private_json


class Response(io.BytesIO):
    status = 200


class Connection:
    def __init__(self, *a, **kw):
        pass

    def request(self, *a, **kw):
        pass

    def getresponse(self):
        return Response(b"x" * (20 * 1024**2))

    def close(self):
        pass


def percentile(values):
    return sorted(values)[max(0, int(len(values) * 0.95) - 1)] if values else None


def trial(root, mode, rate):
    directory = root / (mode + "-" + str(rate))
    directory.mkdir(mode=0o700)
    db = directory / "audit.sqlite"
    export = {}
    failure = []
    stop = Event()

    def archive():
        try:
            # Real archive writer, rate limiting/fsync/cache advice; simulated local bytes only.
            with (
                patch("adaptive_agent_harness.runtime.buildx_session.socket.socket"),
                patch(
                    "adaptive_agent_harness.runtime.buildx_session.http.client.HTTPConnection",
                    Connection,
                ),
            ):
                export.update(
                    stream_local_image_archive(
                        "sha256:" + "a" * 64,
                        directory / "synthetic.tar",
                        deadline=time.monotonic() + 20,
                        bytes_per_second=rate * 1024**2,
                        sync_interval_bytes=16 * 1024**2,
                        release_synced_cache=True,
                        diagnostics=True,
                    )
                )
        except BaseException as e:
            failure.append(type(e).__name__ + ":" + str(e))

    sink = PersistentAttemptAudit(db) if mode == "wal-full" else None
    storage_spans = []

    def store(events):
        try:
            timing = (
                sink(events) if sink else append_attempt_audit_batch(db, events, diagnostics=True)
            )
        except BaseException as error:
            storage_spans.append(getattr(error, "audit_timing", {}))
            raise
        storage_spans.append(timing)
        return timing

    q = QueuedBuildAudit(
        lambda _: None,
        BuildKitWatchdogPolicy(),
        batch_sink=store,
        finish_storage=sink.finish_storage if sink else None,
        batch_window_seconds=0.1,
        recover_accepted_on_failure=True,
    )
    task = Thread(target=archive) if rate else None
    started = time.monotonic()
    q.start()
    if task:
        task.start()
    accepted = 0
    for i in range(200):
        if not q.submit(
            {"audit_event_id": str(i), "kind": "OFFLINE_SAMPLE", "payload": "y" * 1024}
        ):
            break
        accepted += 1
        if q.health():
            break
        stop.wait(0.05)
    result = q.finish(time.monotonic() + 10)
    if task:
        task.join(20)
    if task and task.is_alive():
        raise RuntimeError("OFFLINE_EXPORT_NOT_TERMINATED")
    actual = verify_attempt_audit(db, result["committed"])
    commits = [
        t["stages"]["commit"]["seconds"] for t in storage_spans if "commit" in t.get("stages", {})
    ]
    waits = []
    import sqlite3

    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        for (raw,) in conn.execute("SELECT payload FROM audit"):
            waits.append(json.loads(raw)["audit_transport"]["queue_wait_seconds"])
    evidence = {
        "mode": mode,
        "export_rate_MiB_s": rate,
        "scope": "OFFLINE_SYNTHETIC_BYTES_REAL_EXPORT_WRITER_REAL_SQLITE; not OCI/Live",
        "events_offered": 200,
        "accepted": accepted,
        "audit": result,
        "physical": actual,
        "export": export,
        "export_errors": failure,
        "elapsed_seconds": time.monotonic() - started,
        "commit_all_mean_seconds": statistics.mean(commits) if commits else None,
        "commit_all_P95_seconds": percentile(commits),
        "commit_worst_all_seconds": max(
            t["duration_seconds"] for t in [result["slowest_timing"]] if t
        ),
        "queue_wait_P95_seconds": percentile(waits),
        "fsync_attribution": "strace file, not COMMIT wall time",
        "successful": result["drained"] and not failure and result["committed"] == 200,
    }
    publish_private_json(directory / "receipt.json", evidence)
    publish_private_json(directory / "storage-spans.json", storage_spans)
    return {k: v for k, v in evidence.items() if k not in ["audit", "export"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(mode=0o700)
    publish_private_json(
        args.output / "implementation.json",
        {
            "implementation_sha256": implementation_hash(),
            "tool_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "SQLite_fs_sync": "FULL in WAL candidate; no durability weakening",
        },
    )
    results = []
    for rate in (0, 2, 8):
        for mode in ("legacy-delete", "wal-full"):
            row = trial(args.output, mode, rate)
            results.append(row)
            print(json.dumps(row), flush=True)
            if not row["successful"]:
                break
        if not results[-1]["successful"]:
            break
    publish_private_json(
        args.output / "comparison.json",
        {
            "scope": "bounded offline fixture; export rate is not proven to fix historical Live stall",
            "trials": results,
            "no_Docker_or_Agent_execution": True,
            "total_archive_maximum_bytes": 80 * 1024**2,
            "no_approval_or_session_created": True,
        },
    )


if __name__ == "__main__":
    main()
