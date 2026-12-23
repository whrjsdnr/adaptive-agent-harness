"""Personal Buildx attempts over existing session authority and image qualification."""

import hashlib
import json
import os
import resource
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.build_session import DevBuildCompletion
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.px4 import PX4LocalRuntimeImage
from adaptive_agent_harness.porting.local_oci import verify_oci_layout
from adaptive_agent_harness.porting.px4_runtime_image import (
    runtime_context_inventory,
    verify_local_runtime_image,
    verify_runtime_image_archive,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation
from adaptive_agent_harness.runtime.buildkit_watchdog import (
    LinuxBuildHostSampler,
    claim_build_output,
    observe_owned_build,
    store_build_receipt,
)
from adaptive_agent_harness.runtime.buildx_session import (
    BuildxOwnedJob,
    bounded_command,
    observe_owned_process,
    process_group_members,
)


def _audit_io_snapshot() -> dict:
    """Out-of-band thread/OS observations; never claim these measure SQLite fsync."""
    result = {"monotonic": time.monotonic(), "thread_cpu_seconds": time.thread_time()}
    usage = resource.getrusage(resource.RUSAGE_THREAD)
    result.update(voluntary_switches=usage.ru_nvcsw, involuntary_switches=usage.ru_nivcsw)
    for name, file in (
        ("thread_schedstat", "/proc/thread-self/schedstat"),
        ("thread_io", "/proc/thread-self/io"),
        ("host_io_pressure", "/proc/pressure/io"),
    ):
        try:
            result[name] = Path(file).read_text()[:2048].strip()
        except OSError:
            result[name] = None
    return result


def append_attempt_audit_batch(
    path: Path,
    events: list[dict],
    *,
    transaction_seconds: float = 5,
    clock=time.monotonic,
    connection: sqlite3.Connection | None = None,
    diagnostics: bool = False,
) -> dict:
    """One bounded batch/transaction; timings never append recursively to this Audit.

    SQLite busy/progress timeouts cannot interrupt kernel fsync. The independent
    writer watchdog detects that case; an over-budget COMMIT still fails closed.
    """
    if not events or len(events) > 8 or not 0 < transaction_seconds <= 5:
        raise ValueError("AUDIT_BATCH_OR_TRANSACTION_LIMIT")
    timing = {
        "stages": {},
        "transaction_complete": False,
        "committed": 0,
        "committed_event_ids": [],
        "sqlite_fsync_seconds": None,
        "sqlite_fsync_scope": "INTERNAL_TO_COMMIT_REQUIRES_SYSCALL_TRACE",
    }
    deadline = clock() + transaction_seconds

    def measured(name, operation):
        begin = clock()
        cpu = time.thread_time()
        try:
            return operation()
        finally:
            end = clock()
            timing["stages"][name] = dict(
                start=begin,
                end=end,
                seconds=end - begin,
                thread_cpu_seconds=time.thread_time() - cpu,
            )

    db = connection
    owns_connection = connection is None
    try:
        if owns_connection:
            db = measured(
                "connect", lambda: sqlite3.connect(path, timeout=0.1, isolation_level=None)
            )
        else:
            timing["persistent_connection"] = True
        if diagnostics:
            timing["os_before"] = _audit_io_snapshot()
            timing["sqlite_trace"] = trace = []

            def trace_sql(statement):
                # Do not retain payloads, secrets or bound INSERT values.
                if len(trace) < 24:
                    trace.append(dict(monotonic=clock(), operation=statement.split()[0]))

            db.set_trace_callback(trace_sql)
        db.set_progress_handler(lambda: int(clock() >= deadline), 1000)
        if owns_connection:
            measured(
                "schema",
                lambda: db.executescript(
                    "CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY,payload TEXT,previous TEXT,digest TEXT);"
                    "CREATE TABLE IF NOT EXISTS audit_event_keys(event_id TEXT PRIMARY KEY);"
                ),
            )
        measured("begin_immediate", lambda: db.execute("BEGIN IMMEDIATE"))
        timing["lock_acquired_monotonic"] = clock()
        row = measured(
            "select_head",
            lambda: db.execute("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone(),
        )
        previous = row[0] if row else "0" * 64

        def insert():
            nonlocal previous
            for event in events:
                if clock() >= deadline:
                    raise TimeoutError("AUDIT_TRANSACTION_DEADLINE")
                key = event.get("audit_event_id")
                if key is not None:
                    if not isinstance(key, str) or not 0 < len(key) <= 128:
                        raise ValueError("AUDIT_EVENT_ID_INVALID")
                    try:
                        db.execute("INSERT INTO audit_event_keys VALUES(?)", (key,))
                    except sqlite3.IntegrityError:
                        raise ValueError("AUDIT_DUPLICATE_EVENT") from None
                raw = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
                digest = hashlib.sha256((previous + raw).encode()).hexdigest()
                db.execute(
                    "INSERT INTO audit(payload,previous,digest) VALUES(?,?,?)",
                    (raw, previous, digest),
                )
                previous = digest

        measured("insert", insert)
        measured("commit", lambda: db.execute("COMMIT"))
        # COMMIT may finish durably after the watchdog deadline. Preserve this
        # physical fact before raising; the caller must still fail the operation.
        timing.update(
            committed=len(events),
            committed_event_ids=[e.get("audit_event_id") for e in events],
            transaction_complete=True,
        )
        if clock() >= deadline:
            timing["deadline_exceeded"] = True
            raise TimeoutError("AUDIT_TRANSACTION_COMMITTED_OVER_DEADLINE")
        return timing
    except BaseException as error:
        if db is not None and db.in_transaction:
            db.rollback()
        # Diagnostics are carried out of band, even when COMMIT/lock acquisition failed.
        error.audit_timing = timing
        raise
    finally:
        if db is not None:
            if diagnostics:
                timing["os_after"] = _audit_io_snapshot()
                db.set_trace_callback(None)
            if owns_connection:
                measured("close", db.close)
            else:
                db.set_progress_handler(None, 0)


class PersistentAttemptAudit:
    """Opt-in, fresh DB only: one Writer connection, WAL/FULL and explicit final checkpoint.

    Use as QueuedBuildAudit's batch_sink and its finish_storage callback. Initialization,
    transactions and finalization all run on the existing Writer thread. Accepted
    rows retain the same hash chain and duplicate guard. No old DB is migrated.
    """

    def __init__(
        self,
        path: Path,
        *,
        clock=time.monotonic,
        maximum_wal_bytes=64 * 1024**2,
        durability_policy: DevTestAuditDurabilityPolicy | None = None,
    ):
        if not 1024**2 <= maximum_wal_bytes <= 64 * 1024**2:
            raise ValueError("AUDIT_WAL_LIMIT_INVALID")
        self.path, self.clock, self.maximum_wal_bytes = Path(path), clock, maximum_wal_bytes
        self.db = None
        self.initialization = None
        self.finalization = None
        self.durability_policy = durability_policy
        self.submitted_events = 0
        self.committed_events = 0
        self.commit_errors = []

    def _open(self):
        from adaptive_agent_harness.harness._utils import no_symlink_ancestors

        no_symlink_ancestors(self.path)
        if any(Path(str(self.path) + suffix).exists() for suffix in ("", "-wal", "-shm")):
            raise FileExistsError("AUDIT_FRESH_DATABASE_REQUIRED")
        begin = self.clock()
        self.initialization = {"start": begin, "stages": {}}

        def measured(name, operation):
            start = self.clock()
            try:
                return operation()
            finally:
                end = self.clock()
                self.initialization["stages"][name] = dict(
                    start=start, end=end, seconds=end - start
                )

        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        self.db = measured(
            "connect", lambda: sqlite3.connect(self.path, timeout=0.1, isolation_level=None)
        )
        if (
            measured("enable_WAL", lambda: self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            != "wal"
        ):
            raise ValueError("AUDIT_WAL_UNAVAILABLE")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA wal_autocheckpoint=0")
        self.db.execute("PRAGMA busy_timeout=100")
        measured(
            "schema",
            lambda: self.db.executescript(
                "CREATE TABLE audit(seq INTEGER PRIMARY KEY,payload TEXT,previous TEXT,digest TEXT);"
                "CREATE TABLE audit_event_keys(event_id TEXT PRIMARY KEY);"
            ),
        )
        # Persist the directory entry as well; WAL/FULL preserves transaction durability.
        parent = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            measured("directory_fsync", lambda: os.fsync(parent))
        finally:
            os.close(parent)
        self.initialization.update(
            {
                "end": self.clock(),
                "journal_mode": "wal",
                "synchronous": self.db.execute("PRAGMA synchronous").fetchone()[0],
                "wal_autocheckpoint": self.db.execute("PRAGMA wal_autocheckpoint").fetchone()[0],
                "busy_timeout_ms": self.db.execute("PRAGMA busy_timeout").fetchone()[0],
            }
        )

    def __call__(self, events: list[dict]) -> dict:
        if self.finalization is not None:
            raise RuntimeError("AUDIT_WRITER_FINALIZED")
        self.submitted_events += len(events)
        try:
            result = self._append(events)
        except BaseException as error:
            self.committed_events += getattr(error, "audit_timing", {}).get("committed", 0)
            self.commit_errors.append({"type": type(error).__name__, "reason": str(error)})
            raise
        self.committed_events += result["committed"]
        return result

    def _append(self, events: list[dict]) -> dict:
        begin = self.clock()
        if self.db is None:
            self._open()
        if Path(str(self.path) + "-wal").stat().st_size >= self.maximum_wal_bytes:
            raise RuntimeError("AUDIT_WAL_LIMIT_REACHED")
        result = append_attempt_audit_batch(
            self.path, events, clock=self.clock, connection=self.db, diagnostics=True
        )
        result["initialization"] = self.initialization
        result["wal_bytes"] = Path(str(self.path) + "-wal").stat().st_size
        if result["wal_bytes"] > self.maximum_wal_bytes or self.clock() - begin >= 5:
            # COMMIT already happened: expose durable facts to the existing Queue.
            result["deadline_exceeded"] = self.clock() - begin >= 5
            result["post_commit_failure"] = (
                "WAL_LIMIT"
                if result["wal_bytes"] > self.maximum_wal_bytes
                else "INITIALIZATION_DEADLINE"
            )
            error_type = (
                RuntimeError if result["post_commit_failure"] == "WAL_LIMIT" else TimeoutError
            )
            error = error_type("AUDIT_WAL_LIMIT_OR_INITIALIZATION_DEADLINE")
            error.audit_timing = result
            raise error
        return result

    def finish_storage(self) -> dict:
        """Separate from COMMIT; caller must not publish success before this returns."""
        if self.finalization is not None:
            return self.finalization
        if self.db is None:
            return {"opened": False, "verified": True}
        begin = self.clock()
        result = {"start": begin, "verified": False, "os_before": _audit_io_snapshot()}
        limit = self.durability_policy.finalizer_seconds if self.durability_policy else 5
        try:
            self.db.set_progress_handler(None, 0)
            row = self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            result["checkpoint"] = list(row)
            result["checkpoint_end"] = self.clock()
            if row[0] != 0 or row[1] != row[2]:
                raise RuntimeError("AUDIT_CHECKPOINT_INCOMPLETE")
            if self.clock() - begin >= limit:
                raise TimeoutError("AUDIT_CHECKPOINT_DEADLINE")
            result["verified"] = True
            return result
        finally:
            result["close_start"] = self.clock()
            try:
                self.db.close()
            except BaseException as error:
                result["verified"] = False
                result["close_error"] = {"type": type(error).__name__, "reason": str(error)}
                raise
            finally:
                self.db = None
                result["end"] = self.clock()
                result["close_seconds"] = result["end"] - result["close_start"]
                result["os_after"] = _audit_io_snapshot()
                if result["end"] - begin >= limit:
                    result["verified"] = False
                self.finalization = result
        # finish_storage errors stay latched by the Queue and never clear a prior failure.


def append_attempt_audit(path: Path, event: dict) -> dict:
    """Preserve the existing hash-chain schema and single-event entry point."""
    return append_attempt_audit_batch(path, [event])


def persistent_audit_observation(
    sample,
    policy,
    path: Path,
    *,
    clock=time.monotonic,
    durability_policy: DevTestAuditDurabilityPolicy | None = None,
):
    """Wire the existing observer to fresh WAL/FULL storage and mandatory finalization.

    Construction supplies no execution authority and does not open the database.
    This opt-in factory prevents callers omitting the storage finalizer.
    """
    from adaptive_agent_harness.contracts.buildkit_watchdog import ResearchRecoveryWatchdogPolicy

    if not isinstance(policy, ResearchRecoveryWatchdogPolicy):
        raise ValueError("RESEARCH_RECOVERY_WATCHDOG_REQUIRED")
    sink = PersistentAttemptAudit(path, clock=clock, durability_policy=durability_policy)
    return BuildObservation(
        sample,
        policy,
        lambda event: sink([event]),
        clock=clock,
        batch_sink=sink,
        finish_storage=sink.finish_storage,
        durability_policy=durability_policy,
        recover_accepted_on_failure=True,
        batch_window_seconds=1,
    )


def verify_durability_barrier(audit: Path, writer: dict, receipt: Path, ledger: Path) -> dict:
    """Final success gate over stopped storage, with independent read-only restoration.

    No Authority is resumed or created. Late Operational COMMITs may be durable;
    critical, uncertain, lost, rejected and pending events can never pass.
    """
    if (
        writer.get("error")
        or not writer.get("thread_stopped")
        or not writer.get("drained")
        or writer.get("enqueued") != writer.get("committed")
        or writer.get("pending") != 0
        or writer.get("rejected") != 0
        or writer.get("failed_records")
        or writer.get("uncommitted_events")
        or writer.get("committed_post_failure", 0) != 0
        or writer.get("acknowledged_within_budget", 0) + writer.get("committed_over_deadline", 0)
        != writer.get("committed")
        or writer.get("storage_finalization", {}).get("verified") is not True
    ):
        raise ValueError("AUDIT_DURABILITY_PRECONDITIONS_FAILED")
    code = (
        "import json,sys;from pathlib import Path;"
        "from adaptive_agent_harness.porting.runtime_build_session import _restore_durability_files;"
        "print(json.dumps(_restore_durability_files(*[Path(p) for p in sys.argv[1:]])))"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(audit.resolve()),
            str(receipt.resolve()),
            str(ledger.resolve()),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    restored = json.loads(result.stdout)
    if restored["writer"] != writer:
        raise ValueError("AUDIT_DURABILITY_RECEIPT_SNAPSHOT_CHANGED")
    return {
        "verified": True,
        "independent_process_restore": True,
        "audit": restored["audit"],
        "Ledger_tail": restored["Ledger_tail"],
        "critical_events_verified": restored["critical_events_verified"],
        "receipt_sha256": restored["receipt_sha256"],
    }


def _restore_durability_files(audit: Path, receipt: Path, ledger: Path) -> dict:
    """Read-only half of the gate, run in a new process by verify_durability_barrier."""
    raw = receipt.read_bytes()
    payload = json.loads(raw)
    writer = payload.get("audit", payload.get("observation", {}).get("audit"))
    if not isinstance(writer, dict):
        raise ValueError("AUDIT_RECEIPT_SNAPSHOT_MISSING")
    physical = verify_attempt_audit(audit, writer["committed"])
    with closing(sqlite3.connect(audit.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("AUDIT_SQLITE_INTEGRITY_FAILED")
        records = {
            json.loads(row[0])["audit_event_id"]: json.loads(row[0])
            for row in db.execute("SELECT payload FROM audit")
        }
        keys = {row[0] for row in db.execute("SELECT event_id FROM audit_event_keys")}
        if keys != set(records) or len(keys) != writer["committed"]:
            raise ValueError("AUDIT_EVENT_KEY_COUNT_FAILED")
    late = writer.get("delayed_operational_event_ids", [])
    if len(late) != writer["committed_over_deadline"] or any(
        identifier not in records or records[identifier].get("audit_class") != "OPERATIONAL"
        for identifier in late
    ):
        raise ValueError("AUDIT_NONOPERATIONAL_DELAY_OR_COUNT")
    previous, events = "0" * 64, []
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
        for seq, text, prior, digest in db.execute("SELECT * FROM events ORDER BY seq"):
            if (
                seq != len(events) + 1
                or prior != previous
                or hashlib.sha256((str(seq) + prior + text).encode()).hexdigest() != digest
            ):
                raise ValueError("AUDIT_LEDGER_CHAIN_FAILED")
            previous = digest
            events.append(json.loads(text))
    receipt_sha = hashlib.sha256(raw).hexdigest()
    if (
        not events
        or events[-1]["kind"] != "COMPLETE"
        or any(e["kind"] == "HALT" for e in events)
        or not any(e.get("receipt_sha256") == receipt_sha for e in events)
    ):
        raise ValueError("AUDIT_LEDGER_RECEIPT_OR_COMPLETION_FAILED")
    reservations = {e["run_id"] for e in events if e["kind"] == "RESERVE"}
    results = {e["run_id"] for e in events if e["kind"] == "RESULT"}
    if reservations != results:
        raise ValueError("AUDIT_LEDGER_PENDING")
    required = list(events[0].get("policy", {}).get("critical_session_receipts", []))
    if {a["action"] for a in required} != {"AUTHORITY_CHANGE", "SESSION_OPEN"}:
        raise ValueError("AUDIT_SESSION_CRITICAL_COVERAGE_FAILED")
    for event in events:
        if event["kind"] == "RESERVE":
            expected = "BUILD_IMAGE" if event["phase"] == "BUILD" else "EXECUTE_AGENT"
            receipts = event.get("critical_receipts", [])
            if not {expected, "TERMINATE_AGENT"} <= {a["action"] for a in receipts}:
                raise ValueError("AUDIT_RUN_CRITICAL_COVERAGE_FAILED")
            if event.get("execution_revision") and "POLICY_CHANGE" not in {
                a["action"] for a in receipts
            }:
                raise ValueError("AUDIT_REVISION_CRITICAL_COVERAGE_FAILED")
            for ack in receipts:
                binding = records.get(ack["audit_event_id"], {}).get("payload", {})
                subject = {
                    k: v
                    for k, v in event.items()
                    if k not in {"kind", "at", "grants", "critical_receipts"}
                }
                if (
                    binding.get("run_id") != event["run_id"]
                    or binding.get("subject_sha256") != content_hash(subject)
                    or binding.get("intent") is not True
                ):
                    raise ValueError("AUDIT_CRITICAL_RUN_BINDING_FAILED")
        required.extend(event.get("critical_receipts", []))
    if not required:
        raise ValueError("AUDIT_CRITICAL_RECEIPTS_MISSING")
    if len({a["audit_event_id"] for a in required}) != len(required) or {
        a["audit_event_id"] for a in required
    } != {key for key, row in records.items() if row.get("audit_class") == "CRITICAL"}:
        raise ValueError("AUDIT_CRITICAL_ID_COVERAGE_FAILED")
    for ack in required:
        record = records.get(ack["audit_event_id"])
        if (
            not record
            or record.get("audit_class") != "CRITICAL"
            or record["kind"] != ack["action"]
            or not ack.get("durable")
            or not ack.get("deadline_met")
            or ack["committed_monotonic"] >= ack["deadline_monotonic"]
        ):
            raise ValueError("AUDIT_CRITICAL_PROOF_FAILED")
    return {
        "writer": writer,
        "audit": physical,
        "Ledger_tail": previous,
        "critical_events_verified": len(required),
        "receipt_sha256": receipt_sha,
    }


def verify_attempt_audit(path: Path, expected: int) -> dict:
    previous, count = "0" * 64, 0
    identifiers = set()
    with closing(sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)) as db:
        for raw, prior, digest in db.execute(
            "SELECT payload,previous,digest FROM audit ORDER BY seq"
        ):
            if prior != previous or hashlib.sha256((prior + raw).encode()).hexdigest() != digest:
                raise ValueError("BUILD_SESSION_AUDIT_CHANGED")
            key = json.loads(raw).get("audit_event_id")
            if key is not None:
                if key in identifiers:
                    raise ValueError("AUDIT_DUPLICATE_EVENT")
                identifiers.add(key)
            previous, count = digest, count + 1
    if count != expected:
        raise ValueError("BUILD_SESSION_AUDIT_COUNT_MISMATCH")
    return dict(events=count, tail=previous, chain_verified=True)


class RuntimeBuildSessionExecutor:
    """No grant on construction. Caller reserves and settles through BuildSessionAuthority.

    No daemon-wide cancellation, pull, container creation, package installation or
    cache pruning. Failed/partial images are quarantined, never auto reused.
    """

    def __init__(self, client, qualification_template: dict, disk_roots: tuple[Path, ...]):
        self.client, self.template, self.disk_roots = client, qualification_template, disk_roots
        self.base = None

    def docker(self, args, *, timeout):
        result = bounded_command(
            ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args],
            cwd=self.client.config_root,
            env=self.client.env,
            timeout=timeout,
        )
        if result["returncode"]:
            raise ValueError("LOCAL_DOCKER_QUERY_FAILED")
        return result["stdout"]

    def preflight(self) -> None:
        self.client.preflight()
        scope = self.client.scope
        oci = verify_oci_layout(
            Path(scope.base_oci_root),
            "sha256:" + scope.base_image_id,
            deadline=time.monotonic() + 120,
        )
        image = json.loads(
            self.docker(["image", "inspect", "sha256:" + scope.base_image_id], timeout=10)
        )[0]
        info = json.loads(self.docker(["info", "--format", "{{json .}}"], timeout=10))
        if (
            info.get("KernelVersion") != os.uname().release
            or info.get("Name") != socket.gethostname()
            or Path(info.get("DockerRootDir", "")) not in self.disk_roots
        ):
            raise ValueError("BUILD_SESSION_DAEMON_RESOURCE_DOMAIN_UNKNOWN")
        if (
            image.get("Id") != "sha256:" + scope.base_image_id
            or image.get("Descriptor", {}).get("digest") != oci["manifest_digest"]
            or image.get("RootFS", {}).get("Layers") != oci["rootfs_diff_ids"]
            or tuple(oci["rootfs_diff_ids"]) != tuple(self.template["base_rootfs_diff_ids"])
        ):
            raise ValueError("BUILD_SESSION_LOCAL_BASE_CHANGED")
        self.base = oci

    def execute(self, plan: dict, approval, deadline: float) -> tuple[DevBuildCompletion, Path]:
        approval.require(IntegrationAction.BUILD, content_hash(plan))
        if self.base is None:
            raise ValueError("BUILD_SESSION_PREFLIGHT_REQUIRED")
        scope, output = self.client.scope, Path(plan["output_root"])
        # reserve() has validated the exact input; check again at the dispatch boundary.
        inventory = runtime_context_inventory(Path(scope.context_root))
        if content_hash(inventory) != plan["context_sha256"]:
            raise ValueError("BUILD_SESSION_INPUT_CHANGED_BEFORE_DISPATCH")
        tag = "aah-px4-runtime:" + plan["run_id"]
        if self.docker(
            ["image", "ls", "-q", tag], timeout=min(5, deadline - time.monotonic())
        ).strip():
            raise ValueError("BUILD_SESSION_IMAGE_TAG_COLLISION")
        claim_build_output(output, plan["run_id"], approval.review_sha256)
        audit_path = output / "scope-ledger.sqlite"

        def audit(event):
            append_attempt_audit(audit_path, event)

        audit(
            dict(
                kind="SESSION_ATTEMPT",
                plan_sha256=content_hash(plan),
                approval_id=str(approval.approval_id),
            )
        )
        sampler = LinuxBuildHostSampler(self.disk_roots, observe_oom=True)
        monitor = BuildObservation(
            sampler.sample,
            scope.watchdog,
            audit,
            batch_sink=lambda events: append_attempt_audit_batch(audit_path, events),
        )
        job = BuildxOwnedJob(self.client, plan, output)
        result = dict(
            status="FAILED",
            run_id=plan["run_id"],
            hard_daemon_limits_enforced=False,
            image_id=None,
            manifest_digest=None,
            first_failure=None,
        )
        started, proof, watchdog = time.monotonic(), None, None
        save_process = None
        monitor.start()
        try:
            if time.monotonic() + scope.watchdog.build_seconds + 10 >= deadline:
                raise TimeoutError("BUILD_SESSION_TOTAL_BUDGET_INSUFFICIENT")
            watchdog = observe_owned_build(
                job, sampler.sample, scope.watchdog, audit, monitor=monitor
            )
            result["watchdog"] = watchdog
            result["history"] = job.record
            result["client_error"] = job.error
            if watchdog["status"] != "COMPLETED" or not watchdog["cleanup_verified"]:
                if (
                    job.error
                    and job.process is not None
                    and job.process.returncode == 0
                    and job.record is None
                ):
                    raise RuntimeError("BUILD_TERMINATION_EVIDENCE_FAILED:" + job.error)
                raise RuntimeError(watchdog["first_failure"] or "BUILDX_TERMINATION_UNKNOWN")
            monitor.check()
            image = json.loads(
                self.docker(["image", "inspect", tag], timeout=min(10, deadline - time.monotonic()))
            )[0]
            template = {
                **self.template,
                "context_sha256": plan["context_sha256"],
                "recipe_sha256": plan["recipe_sha256"],
            }
            proof = PX4LocalRuntimeImage(
                **template,
                image_id=image["Id"],
                manifest_digest=image.get("Descriptor", {}).get("digest", ""),
            )
            verify_local_runtime_image(image, proof)
            archive = output / "runtime-image.tar"
            # Export is read-only. Owned child is bounded, observed and reaped.
            with (output / "image-save.stderr").open("xb") as err:
                process = subprocess.Popen(
                    [
                        "/usr/bin/docker",
                        "--host",
                        "unix:///var/run/docker.sock",
                        "image",
                        "save",
                        "--output",
                        str(archive),
                        proof.image_id,
                    ],
                    cwd=output,
                    env=self.client.env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=err,
                    start_new_session=True,
                )
                save_process = process
                exported = observe_owned_process(
                    process,
                    deadline=min(deadline, time.monotonic() + 120),
                    cleanup_seconds=5,
                    observe=monitor.check,
                    archive=archive,
                )
                result["image_export"] = exported
                if not exported["cleanup_verified"]:
                    result["cleanup_failure"] = "IMAGE_SAVE_EXIT_OR_DESCENDANTS_UNCONFIRMED"
                if exported["first_failure"]:
                    result["first_failure"] = exported["first_failure"]
                    raise RuntimeError(exported["first_failure"]["reason"])
                if not exported["cleanup_verified"]:
                    raise RuntimeError(result["cleanup_failure"])
            result["archive_validation"] = verify_runtime_image_archive(
                archive,
                proof,
                inventory,
                deadline=min(deadline, time.monotonic() + 180),
                observe=monitor.check,
            )
            if runtime_context_inventory(Path(scope.context_root)) != inventory:
                raise ValueError("BUILD_SESSION_CONTEXT_CHANGED_DURING_BUILD")
            result.update(image_id=proof.image_id, manifest_digest=proof.manifest_digest)
        except Exception as error:
            result["first_failure"] = result["first_failure"] or dict(
                type=type(error).__name__, reason=str(error)[:1024]
            )
        finally:
            if save_process is not None and (
                save_process.poll() is None or process_group_members(save_process.pid)
            ):
                result["cleanup_failure"] = "IMAGE_SAVE_EXIT_OR_DESCENDANTS_UNCONFIRMED"
            if job.alive():
                try:
                    job.cancel(min(5, max(0, deadline - time.monotonic())))
                except Exception as error:
                    result["cleanup_failure"] = type(error).__name__
                if job.alive():
                    try:
                        job.close_transport()
                        job.thread.join(timeout=min(5, max(0, deadline - time.monotonic())))
                    except Exception as error:
                        result["cleanup_failure"] = type(error).__name__
            observation = monitor.finish(min(deadline, time.monotonic() + 5))
            result["observation"] = observation
            result["cleanup_verified"] = bool(
                not job.alive()
                and job.terminal()
                and observation["observer_stopped"]
                and observation["audit"]["drained"]
                and not result.get("cleanup_failure")
            )
            result["elapsed_seconds"] = time.monotonic() - started
            if not result["first_failure"] and (
                not result["cleanup_verified"] or not observation["verified"]
            ):
                result["first_failure"] = dict(
                    reason=observation["first_failure"] or "BUILD_SESSION_CLEANUP_UNCONFIRMED"
                )
            try:
                result["audit_chain"] = verify_attempt_audit(
                    audit_path, 1 + observation["audit"]["committed"]
                )
            except Exception as error:
                result["audit_failure"] = type(error).__name__
                result["cleanup_verified"] = False
                result["first_failure"] = result["first_failure"] or dict(
                    reason="BUILD_SESSION_AUDIT_UNVERIFIED"
                )
            if time.monotonic() >= deadline:
                result["first_failure"] = result["first_failure"] or dict(
                    reason="BUILD_SESSION_OPERATION_TIMEOUT"
                )
            result["status"] = (
                "RUNTIME_OCI_IMAGE_VERIFIED"
                if proof is not None and not result["first_failure"]
                else "BLOCKED"
            )
            result["partial_image_disposition"] = (
                "RETAINED_QUALIFIED"
                if result["status"] == "RUNTIME_OCI_IMAGE_VERIFIED"
                else "QUARANTINED_NO_REUSE_NO_PRUNE"
            )
            result["worker_exit_code"] = job.process.returncode if job.process else None
            result["client_process_evidence"] = dict(
                pid=getattr(job.process, "pid", None),
                starttime=getattr(job, "pid_starttime", None),
                process_group=getattr(job.process, "pid", None),
                descendants_clear=getattr(job, "descendants_clear", None),
                observed_finished_monotonic=getattr(job, "finished_monotonic", None),
            )
            store_build_receipt(output, result, audit)
        raw = (output / "receipt.json").read_bytes()
        success = result["status"] == "RUNTIME_OCI_IMAGE_VERIFIED"
        failure = result["first_failure"] or {}
        reason = str(failure.get("reason", "UNKNOWN"))
        safe = bool(observation["verified"] and result["cleanup_verified"])
        repairable = (
            not success and safe and job.record and "no active sessions" in json.dumps(job.record)
        )
        code = "BUILDKIT_SESSION_UNAVAILABLE" if repairable else "BUILD_SESSION_FAILED"
        completion = DevBuildCompletion(
            status="SUCCESS" if success else "FAILED",
            failure_code=None if success else code,
            error_fingerprint=None if success else content_hash(dict(code=code, reason=reason)),
            receipt_sha256=hashlib.sha256(raw).hexdigest(),
            terminated=not job.alive(),
            cleanup_verified=result["cleanup_verified"],
            evidence_preserved=True,
            safety_verified=observation["verified"],
            integrity_verified=not any(word in reason for word in ("CHANGED", "HASH", "INTEGRITY")),
            ownership_verified=result["cleanup_verified"],
        )
        return completion, output / "receipt.json"
