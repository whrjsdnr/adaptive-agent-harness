"""Single-writer private SQLite checkpoints and locally tamper-evident audit chains.

No migration is implicit. A future format requires a separately validated offline
migration/backup procedure. Same-UID attackers or a DB owner rewriting an entire
chain are outside this local integrity check; hashes are not authentication.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from adaptive_agent_harness.contracts.persistence import PersistentHarnessState

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.campaign import AdaptationCampaignState
    from adaptive_agent_harness.contracts.integration import IntegratedPlatformState


def _decode_state(
    payload: str,
) -> PersistentHarnessState | IntegratedPlatformState | AdaptationCampaignState:
    """Explicit payload discriminator; never migrate/relabel a Mock checkpoint."""
    raw = json.loads(payload)
    if not isinstance(raw, dict):
        raise ValueError("STATE_PAYLOAD_INVALID")
    if raw.get("payload_kind") == "HARNESS_ADAPTATION_CAMPAIGN_V1":
        from adaptive_agent_harness.contracts.campaign import AdaptationCampaignState

        return AdaptationCampaignState.model_validate(raw)
    if raw.get("payload_kind") == "PROJECT_CHAT_V1":
        from adaptive_agent_harness.contracts.tui import ProjectChatState

        return ProjectChatState.model_validate(raw)
    if raw.get("payload_kind") == "TUI_TASKS_V1":
        from adaptive_agent_harness.contracts.tui import UITaskState

        return UITaskState.model_validate(raw)
    if raw.get("payload_kind") == "USER_INCUBATION_V1":
        from adaptive_agent_harness.contracts.user_incubation import IncubationProject

        return IncubationProject.model_validate(raw)
    if raw.get("payload_kind") == "SIMULATION_INCUBATION_V1":
        from adaptive_agent_harness.contracts.simulation_incubation import SimulationIncubationState

        return SimulationIncubationState.model_validate(raw)
    if raw.get("payload_kind") == "DEV_BUILD_SESSION_V1":
        from adaptive_agent_harness.contracts.build_session import DevBuildSessionLedger

        return DevBuildSessionLedger.model_validate(raw)
    if raw.get("payload_kind") == "PERSONAL_ABBA_V1":
        from adaptive_agent_harness.contracts.paired_benchmark import PairedBenchmarkState

        return PairedBenchmarkState.model_validate(raw)
    if raw.get("payload_kind") == "PERSONAL_BENCHMARK_V1":
        from adaptive_agent_harness.contracts.personal_benchmark import PersonalBenchmarkState

        return PersonalBenchmarkState.model_validate(raw)
    if raw.get("payload_kind") == "ROS2_TOPIC_SESSION_V1":
        from adaptive_agent_harness.contracts.ros2 import ROS2SessionState

        return ROS2SessionState.model_validate(raw)
    if raw.get("payload_kind") == "PX4_TELEMETRY_V1":
        from adaptive_agent_harness.contracts.px4 import PX4TelemetryState

        return PX4TelemetryState.model_validate(raw)
    if raw.get("payload_kind") == "DEV_DOCKER_LEDGER_V1":
        from adaptive_agent_harness.contracts.dev_test import DevDockerLedger

        return DevDockerLedger.model_validate(raw)
    if raw.get("payload_kind") == "DEV_TEST_LEDGER_V1":
        from adaptive_agent_harness.contracts.dev_test import DevTestLedger

        return DevTestLedger.model_validate(raw)
    if raw.get("payload_kind") == "LAYA_WORKER_V1":
        from adaptive_agent_harness.contracts.laya_worker import WorkerState

        return WorkerState.model_validate(raw)
    if raw.get("payload_kind") == "LLM_BUDGET_V1":
        from adaptive_agent_harness.contracts.llm import LLMRequestLedger

        return LLMRequestLedger.model_validate(raw)
    if raw.get("payload_kind") == "LLM_SESSION_V1":
        from adaptive_agent_harness.contracts.llm import InteractiveSessionState

        return InteractiveSessionState.model_validate(raw)
    if raw.get("payload_kind") == "REAL_PLATFORM_V1":
        from adaptive_agent_harness.contracts.integration import IntegratedPlatformState

        return IntegratedPlatformState.model_validate(raw)
    return PersistentHarnessState.model_validate(raw)


MAX_STATE_BYTES = 16 * 2**20
MAX_DB_BYTES = 256 * 2**20
ZERO_HASH = "0" * 64
APPLICATION_ID = 0x41414849


class HarnessStateError(RuntimeError):
    """Fixed safe codes only; never include a serialized report/credential in errors."""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _chain(previous: str, *fields) -> str:
    return _sha(json.dumps([previous, *fields], separators=(",", ":")))


class SQLiteHarnessStateStore:
    """One owning process/connection per private DB; serialized threads, no HA claim.

    The parent must already exist, be owned by this UID and have mode 0700.
    Directory descriptors, no-follow opens, inode checks and a lifetime flock
    prevent accidental aliasing and concurrent supported writers. Do not share
    the private directory with untrusted processes running as the same UID.
    """

    def __init__(self, path: str | Path, *, read_only: bool = False):
        if type(read_only) is not bool:
            raise HarnessStateError("STATE_DB_MODE_INVALID")
        self.read_only = read_only
        self.path = Path(path)
        self._lock = RLock()
        self._closed = False
        self._generation = 0
        self._session_owner = None
        self._connection = None
        self._fd = self._dirfd = None
        try:
            self._open_path()
            self._check_path()
            anchored = f"/proc/self/fd/{self._dirfd}/{self.path.name}"
            self._connection = sqlite3.connect(
                Path(anchored).as_uri() + "?mode=ro" if read_only else anchored,
                uri=read_only,
                timeout=0,
                isolation_level=None,
                check_same_thread=False,
            )
            self._check_path()
            self._connection.execute("PRAGMA trusted_schema=OFF")
            if read_only:
                self._connection.execute("PRAGMA query_only=ON")
                if self._connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                    raise HarnessStateError("STATE_DB_READ_JOURNAL_UNSUPPORTED")
                self.load()
            else:
                self._connection.execute("PRAGMA synchronous=FULL")
                self._connection.execute("PRAGMA foreign_keys=ON")
                self._connection.execute("PRAGMA max_page_count=65536")
                if self._new:
                    self._initialize()
                self._verify()
                self._connection.execute("PRAGMA journal_mode=DELETE")
        except HarnessStateError:
            self.close()
            raise
        except (OSError, sqlite3.Error, ValueError):
            self.close()
            raise HarnessStateError("STATE_DB_OPEN_FAILED") from None

    def _open_path(self):
        if not self.path.is_absolute() or ".." in self.path.parts or self.path.name in ("", "."):
            raise HarnessStateError("STATE_DB_PATH_INVALID")
        current = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in self.path.parent.parts[1:]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                os.close(current)
                current = child
            info = os.fstat(current)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise HarnessStateError("STATE_DB_PRIVATE_DIRECTORY_REQUIRED")
            self._dirfd, current = current, None
            self._dir_identity = (info.st_dev, info.st_ino)
            try:
                if self.read_only:
                    self._fd = os.open(
                        self.path.name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=self._dirfd,
                    )
                    self._new = False
                else:
                    self._fd = os.open(
                        self.path.name,
                        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=self._dirfd,
                    )
                    self._new = True
            except FileNotFoundError:
                raise HarnessStateError("STATE_DB_NOT_FOUND") from None
            except FileExistsError:
                self._fd = os.open(self.path.name, os.O_RDWR | os.O_NOFOLLOW, dir_fd=self._dirfd)
                self._new = False
            info = os.fstat(self._fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size > MAX_DB_BYTES
            ):
                raise HarnessStateError("STATE_DB_FILE_UNSAFE")
            self._identity = (info.st_dev, info.st_ino)
            try:
                fcntl.flock(
                    self._fd,
                    (fcntl.LOCK_SH if self.read_only else fcntl.LOCK_EX) | fcntl.LOCK_NB,
                )
            except BlockingIOError:
                raise HarnessStateError(
                    "STATE_DB_BUSY" if self.read_only else "STATE_DB_ALREADY_OWNED"
                ) from None
            if self.read_only:
                # SQLite mode=ro may still create WAL/SHM files in a writable
                # directory. Reject non-rollback header formats before connecting.
                header = os.pread(self._fd, 20, 0)
                if header[:16] == b"SQLite format 3\0" and header[18:20] != b"\x01\x01":
                    raise HarnessStateError("STATE_DB_READ_JOURNAL_UNSUPPORTED")
        finally:
            if current is not None:
                os.close(current)

    def _check_path(self):
        if self._closed:
            raise HarnessStateError("STATE_DB_CLOSED")
        try:
            # Re-walk every component to detect renamed/replaced/symlinked parents.
            current = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
            try:
                for part in self.path.parent.parts[1:]:
                    child = os.open(
                        part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current
                    )
                    os.close(current)
                    current = child
                directory = os.fstat(current)
                if (directory.st_dev, directory.st_ino) != self._dir_identity:
                    raise HarnessStateError("STATE_DB_DIRECTORY_REPLACED")
                if directory.st_uid != os.getuid() or stat.S_IMODE(directory.st_mode) != 0o700:
                    raise HarnessStateError("STATE_DB_DIRECTORY_PERMISSIONS_CHANGED")
            finally:
                os.close(current)
            info = os.stat(self.path.name, dir_fd=self._dirfd, follow_symlinks=False)
            if (
                (info.st_dev, info.st_ino) != self._identity
                or info.st_nlink != 1
                or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid()
                or info.st_size > MAX_DB_BYTES
            ):
                raise HarnessStateError("STATE_DB_PATH_CHANGED")
            for suffix in ("-journal", "-wal", "-shm"):
                try:
                    side = os.stat(
                        self.path.name + suffix, dir_fd=self._dirfd, follow_symlinks=False
                    )
                except FileNotFoundError:
                    continue
                if (
                    not stat.S_ISREG(side.st_mode)
                    or side.st_nlink != 1
                    or side.st_uid != os.getuid()
                    or stat.S_IMODE(side.st_mode) & 0o077
                ):
                    raise HarnessStateError("STATE_DB_JOURNAL_UNSAFE")
                if self.read_only:
                    # Never trigger SQLite hot-journal/WAL recovery or create sidecars.
                    raise HarnessStateError("STATE_DB_RECOVERY_REQUIRED")
        except OSError:
            raise HarnessStateError("STATE_DB_PATH_CHANGED") from None

    def _initialize(self):
        db = self._connection
        db.executescript(
            "BEGIN IMMEDIATE;"
            f"PRAGMA application_id={APPLICATION_ID}; PRAGMA user_version=1;"
            "CREATE TABLE snapshot (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);"
            "CREATE TABLE commits (generation INTEGER PRIMARY KEY, operation TEXT NOT NULL,"
            " at TEXT NOT NULL, payload_sha TEXT NOT NULL, audit_head TEXT NOT NULL,"
            " previous TEXT NOT NULL, digest TEXT NOT NULL);"
            "CREATE TABLE audit (sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL,"
            " previous TEXT NOT NULL, digest TEXT NOT NULL); COMMIT;"
        )

    def _verify(
        self,
    ) -> PersistentHarnessState | IntegratedPlatformState | AdaptationCampaignState | None:
        self._check_path()
        db = self._connection
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise HarnessStateError("STATE_SCHEMA_VERSION_UNSUPPORTED")
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise HarnessStateError("STATE_DB_IDENTITY_INVALID")
        if db.execute("PRAGMA page_size").fetchone()[0] != 4096:
            raise HarnessStateError("STATE_DB_PAGE_SIZE_UNSUPPORTED")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise HarnessStateError("STATE_DB_CORRUPT")
        audit_head, audit_payloads = ZERO_HASH, []
        for seq, payload, previous, digest in db.execute("SELECT * FROM audit ORDER BY sequence"):
            if (
                seq != len(audit_payloads) + 1
                or previous != audit_head
                or digest != _chain(previous, seq, payload)
            ):
                raise HarnessStateError("STATE_AUDIT_TAMPERED")
            audit_payloads.append(payload)
            audit_head = digest
            if len(audit_payloads) > 16384:
                raise HarnessStateError("STATE_AUDIT_CAPACITY")
        head, generation, last_payload, last_audit = ZERO_HASH, 0, None, ZERO_HASH
        for gen, operation, at, payload_sha, audit_sha, previous, digest in db.execute(
            "SELECT * FROM commits ORDER BY generation"
        ):
            if (
                gen != generation + 1
                or previous != head
                or digest != _chain(previous, gen, operation, at, payload_sha, audit_sha)
                or gen > 10000
            ):
                raise HarnessStateError("STATE_COMMIT_CHAIN_TAMPERED")
            generation, head, last_payload, last_audit = gen, digest, payload_sha, audit_sha
        row = db.execute("SELECT payload FROM snapshot WHERE id=1").fetchone()
        if row is None:
            if generation or audit_payloads:
                raise HarnessStateError("STATE_SNAPSHOT_MISSING")
            self._generation = 0
            return None
        payload = row[0]
        if (
            len(payload.encode()) > MAX_STATE_BYTES
            or _sha(payload) != last_payload
            or audit_head != last_audit
        ):
            raise HarnessStateError("STATE_SNAPSHOT_TAMPERED")
        try:
            state = _decode_state(payload)
        except ValueError:
            raise HarnessStateError("STATE_SNAPSHOT_INVALID") from None
        if [e.model_dump_json() for e in state.reports.audit] != audit_payloads:
            raise HarnessStateError("STATE_AUDIT_SNAPSHOT_MISMATCH")
        self._generation = generation
        return state

    def load(
        self,
    ) -> PersistentHarnessState | IntegratedPlatformState | AdaptationCampaignState | None:
        with self._lock:
            try:
                if self.read_only:
                    self._check_path()
                    self._connection.execute("BEGIN")
                    try:
                        state = self._verify()
                        self._check_path()
                        return state
                    finally:
                        self._connection.execute("ROLLBACK")
                return self._verify()
            except (sqlite3.Error, TypeError, AttributeError, ValueError):
                raise HarnessStateError("STATE_DB_CORRUPT") from None

    def save(
        self,
        state: PersistentHarnessState | IntegratedPlatformState | AdaptationCampaignState,
        *,
        operation: str,
    ) -> int:
        """Snapshot, newly appended audit events and chain head commit together."""
        if self.read_only:
            raise HarnessStateError("STATE_DB_READ_ONLY")
        state = _decode_state(state.model_dump_json())
        if operation not in (
            "CHECKPOINT",
            "BEFORE_START",
            "BEFORE_STOP",
            "OUTBOX",
            "BEFORE_ACK",
            "RECOVERY",
            "RECONCILE",
        ):
            raise HarnessStateError("STATE_OPERATION_INVALID")
        payload = state.model_dump_json()
        if len(payload.encode()) > MAX_STATE_BYTES:
            raise HarnessStateError("STATE_SNAPSHOT_SIZE_LIMIT")
        with self._lock:
            self._check_path()
            db = self._connection
            try:
                db.execute("BEGIN IMMEDIATE")
                expected_generation = self._generation
                previous_state = self._verify()  # Never extend pre-existing tampering.
                if previous_state is not None and type(previous_state) is not type(state):
                    raise HarnessStateError("STATE_PAYLOAD_KIND_CHANGE_DENIED")
                if previous_state is not None and hasattr(previous_state, "runs"):
                    new_runs = {r.execution.context.run_id: r for r in state.runs}
                    for old_run in previous_state.runs:
                        old_recovery = old_run.recovery
                        if old_recovery is None:
                            continue
                        new_run = new_runs.get(old_run.execution.context.run_id)
                        if (
                            new_run is None
                            or new_run.recovery is None
                            or new_run.recovery.identity != old_recovery.identity
                            or new_run.recovery.journal[: len(old_recovery.journal)]
                            != old_recovery.journal
                        ):
                            raise HarnessStateError("EXECUTION_JOURNAL_REWRITE_DENIED")
                if self._generation != expected_generation:
                    raise HarnessStateError("STATE_CONCURRENT_UPDATE")
                old = db.execute(
                    "SELECT generation,digest FROM commits ORDER BY generation DESC LIMIT 1"
                ).fetchone()
                generation, head = old if old else (0, ZERO_HASH)
                if generation != self._generation:
                    raise HarnessStateError("STATE_CONCURRENT_UPDATE")
                if generation >= 10000:
                    raise HarnessStateError("STATE_COMMIT_CAPACITY")
                rows = db.execute(
                    "SELECT sequence,payload,digest FROM audit ORDER BY sequence"
                ).fetchall()
                events = state.reports.audit
                if len(rows) > len(events) or any(
                    seq != i + 1 or data != events[i].model_dump_json()
                    for i, (seq, data, _) in enumerate(rows)
                ):
                    raise HarnessStateError("STATE_AUDIT_REWRITE_DENIED")
                audit_head = rows[-1][2] if rows else ZERO_HASH
                for event in events[len(rows) :]:
                    data = event.model_dump_json()
                    digest = _chain(audit_head, event.sequence, data)
                    db.execute(
                        "INSERT INTO audit VALUES(?,?,?,?)",
                        (event.sequence, data, audit_head, digest),
                    )
                    audit_head = digest
                gen, at, payload_sha = generation + 1, datetime.now(UTC).isoformat(), _sha(payload)
                digest = _chain(head, gen, operation, at, payload_sha, audit_head)
                db.execute(
                    "INSERT INTO commits VALUES(?,?,?,?,?,?,?)",
                    (gen, operation, at, payload_sha, audit_head, head, digest),
                )
                db.execute(
                    "INSERT INTO snapshot VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                    (payload,),
                )
                self._check_path()
                if db.execute("PRAGMA page_count").fetchone()[0] * 4096 > MAX_DB_BYTES:
                    raise HarnessStateError("STATE_DB_SIZE_LIMIT")
                # Verify the complete new publication while it is still rollback-able.
                self._verify()
                self._generation = generation
                db.execute("COMMIT")
                self._generation = gen
                return gen
            except BaseException as error:
                if db.in_transaction:
                    try:
                        db.execute("ROLLBACK")
                    except sqlite3.Error:
                        raise HarnessStateError("STATE_ROLLBACK_UNCONFIRMED") from None
                if isinstance(error, sqlite3.Error):
                    raise HarnessStateError("STATE_COMMIT_FAILED") from None
                raise

    @property
    def generation(self) -> int:
        return self._generation

    def _claim_session(self, owner: object) -> None:
        with self._lock:
            if self.read_only:
                raise HarnessStateError("STATE_DB_READ_ONLY")
            self._check_path()
            if self._session_owner is not None:
                raise HarnessStateError("STATE_SESSION_ALREADY_BOUND")
            self._session_owner = owner

    def _release_session(self, owner: object) -> None:
        with self._lock:
            if self._session_owner is owner:
                self._session_owner = None

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            for name in ("_fd", "_dirfd"):
                descriptor = getattr(self, name, None)
                if descriptor is not None:
                    os.close(descriptor)
                    setattr(self, name, None)
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
