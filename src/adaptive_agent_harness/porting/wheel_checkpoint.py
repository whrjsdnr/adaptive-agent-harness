"""Inert payload recovery: immutable inputs, new output, no authority issuance."""

import hashlib
import json
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.data.local import directory_fd, publish_directory, regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.rootfs_io import RootfsIO
from adaptive_agent_harness.porting.vision_standalone_review import save_once


def identity(info):
    return {
        "uid": info.st_uid,
        "gid": info.st_gid,
        "mode": stat.S_IMODE(info.st_mode),
        "device": info.st_dev,
        "inode": info.st_ino,
        "bytes": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "nlink": info.st_nlink,
    }


def _private_directory(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("PAYLOAD_RESUME_DIRECTORY_PATH")
    no_symlink_ancestors(path)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o700
        or (info.st_uid, info.st_gid) != (os.getuid(), os.getgid())
    ):
        raise ValueError("PAYLOAD_RESUME_PRIVATE_DIRECTORY")
    return identity(info)


@contextmanager
def _resume_file(root, name):
    """Manifest-bound artifact bytes, not the generic private-source reader.

    This only opens bytes. Fresh content approval is still required before any
    destination file is published, including public certificate bundles.
    """
    from adaptive_agent_harness.porting.vision_packaging import _runtime_member_path

    _runtime_member_path(name)
    with directory_fd(root) as fd:
        parent = os.dup(fd)
        try:
            parts = Path(name).parts
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
                parent = child
            file = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(file, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("PAYLOAD_RESUME_NOT_REGULAR")
                yield stream
        finally:
            os.close(parent)


def inspect_resume_source(
    root: Path, plan: dict, *, observe, validation_plan: dict | None = None
) -> dict:
    """Read-only inventory. Incomplete private files may be rebuilt, never repaired here."""
    from adaptive_agent_harness.porting.vision_packaging import _validate_runtime_payload_plan

    _validate_runtime_payload_plan(plan, observe=observe)
    if validation_plan is not None:
        # A reduced runtime must still account for EVERY old entry under its
        # original bound plan. Unknown files are not silently ignored.
        full = inspect_resume_source(root, validation_plan, observe=observe)
        if any(
            name not in validation_plan["sources"]
            or ref["artifact"]["sha256"] != validation_plan["sources"][name]["artifact"]["sha256"]
            for name, ref in plan["sources"].items()
        ):
            raise ValueError("PAYLOAD_SUBSET_SOURCE_ARTIFACT_CHANGED")
        target = {r["path"]: r for r in plan["members"] if r["disposition"] == "KEEP"}
        previous = {r["path"]: r for r in validation_plan["members"] if r["disposition"] == "KEEP"}
        for name in full["files"].keys() & target.keys():
            if any(target[name][key] != previous[name][key] for key in ("sha256", "bytes", "mode")):
                raise ValueError("PAYLOAD_SUBSET_MEMBER_CHANGED")
        body = {k: v for k, v in full.items() if k != "resume_sha256"}
        body.update(
            target_plan_sha256=plan["plan_sha256"],
            files={name: row for name, row in full["files"].items() if name in target},
            source_validation_plan=validation_plan,
            source_inventory_sha256=full["resume_sha256"],
            preserved_outside_target_files=len(set(full["files"]) - set(target)),
        )
        return {**body, "resume_sha256": content_hash(body)}
    root = root.absolute()
    root_identity = _private_directory(root)
    expected = {r["path"]: r for r in plan["members"] if r["disposition"] == "KEEP"}
    directories = {str(p) for n in expected for p in Path(n).parents if str(p) != "."}
    files, directory_ids = {}, {}
    for folder, dirs, names in os.walk(root, followlinks=False):
        for name in dirs:
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if relative not in directories:
                raise ValueError("PAYLOAD_RESUME_UNEXPECTED_DIRECTORY")
            directory_ids[relative] = _private_directory(path)
        for name in names:
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if relative not in expected:
                raise ValueError("PAYLOAD_RESUME_UNEXPECTED_FILE")
            row = expected[relative]
            with _resume_file(root, relative) as source:
                before = os.fstat(source.fileno())
                if (
                    before.st_nlink != 1
                    or (before.st_uid, before.st_gid) != (os.getuid(), os.getgid())
                    or stat.S_IMODE(before.st_mode) not in {row["mode"], 0o600}
                    or before.st_size > row["bytes"]
                ):
                    raise ValueError("PAYLOAD_RESUME_SOURCE_IDENTITY")
                digest = hashlib.sha256()
                while block := source.read(1024**2):
                    digest.update(block)
                    observe("RESUME_SOURCE_HASH", len(block))
                if identity(before) != identity(os.fstat(source.fileno())):
                    raise ValueError("PAYLOAD_RESUME_SOURCE_CHANGED")
            complete = (
                digest.hexdigest() == row["sha256"]
                and before.st_size == row["bytes"]
                and stat.S_IMODE(before.st_mode) == row["mode"]
            )
            if not complete and stat.S_IMODE(before.st_mode) != 0o600:
                raise ValueError("PAYLOAD_RESUME_FINAL_FILE_CORRUPTED")
            files[relative] = {
                **identity(before),
                "sha256": digest.hexdigest(),
                "disposition": "REUSE_VERIFIED_COPY" if complete else "REBUILD_FROM_WHEEL",
            }
    body = {
        "protocol": "READ_ONLY_PAYLOAD_RESUME_V1",
        "source_root": str(root),
        "source_identity": root_identity,
        "target_plan_sha256": plan["plan_sha256"],
        "directories": directory_ids,
        "files": files,
        "source_mutation_allowed": False,
        "source_hardlink_reuse_allowed": False,
        "runtime_authorized": False,
    }
    return {**body, "resume_sha256": content_hash(body)}


def verify_resume_source(contract, plan, *, observe):
    body = {k: v for k, v in contract.items() if k != "resume_sha256"}
    if content_hash(body) != contract["resume_sha256"]:
        raise ValueError("PAYLOAD_RESUME_CONTRACT_CHANGED")
    if (
        inspect_resume_source(
            Path(contract["source_root"]),
            plan,
            observe=observe,
            validation_plan=contract.get("source_validation_plan"),
        )
        != contract
    ):
        raise ValueError("PAYLOAD_RESUME_SOURCE_CHANGED")


def halted_source_evidence(payload: Path, *, failure_receipt: Path | None = None) -> dict:
    """Bind an ended source session as read-only data, never open its authority for writing."""
    from adaptive_agent_harness.runtime.rootfs_observer import identity as process_identity
    from adaptive_agent_harness.runtime.rootfs_observer import same_identity

    parent = payload.absolute().parent
    _private_directory(parent)
    files = {}
    evidence_paths = [
        parent / "failure.json" if failure_receipt is None else failure_receipt.absolute(),
        *[
            parent / name
            for name in (
                "session-policy.json",
                "process-preflight.json",
                "authority.sqlite",
            )
        ],
    ]
    for path in evidence_paths:
        with regular_file(path.parent, path.name) as stream:
            info = os.fstat(stream.fileno())
            if info.st_nlink != 1 or info.st_uid != os.getuid():
                raise ValueError("PAYLOAD_RESUME_SESSION_EVIDENCE_IDENTITY")
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            files[str(path)] = {"sha256": digest, "identity": identity(info)}
    failure = json.loads(evidence_paths[0].read_text())
    if failure["status"] != "HALTED":
        raise ValueError("PAYLOAD_RESUME_SOURCE_NOT_HALTED")
    if failure_receipt is not None:
        policy = json.loads((parent / "session-policy.json").read_text())
        if (
            failure.get("protocol") != "SUPERVISOR_PAYLOAD_FAILURE_RECEIPT_V1"
            or failure.get("execution_root") != str(parent)
            or failure.get("session_id") != policy["session_id"]
            or failure.get("review_sha256") != policy["review_sha256"]
            or failure.get("plan_sha256") != policy["materialization_plan_sha256"]
            or failure.get("environment_sha256") != policy["environment_sha256"]
            or failure.get("ledger", {}).get("status") != "HALTED"
            or failure.get("full_payload_integrity_verified") is not False
            or failure.get("runtime_verified") is not False
            or failure.get("cleanup", {}).get("cleanup_verified") is not True
            or any(row["present"] for row in failure.get("helper_cleanup", []))
        ):
            raise ValueError("PAYLOAD_RESUME_FAILURE_RECEIPT_BINDING")
        required = {
            str(parent / name)
            for name in (
                "session-policy.json",
                "plan.json",
                "process-preflight.json",
                "authority.sqlite",
            )
        }
        if not required <= failure.get("source_files", {}).keys():
            raise ValueError("PAYLOAD_RESUME_FAILURE_RECEIPT_SOURCE_PINS")
        for name, pin in failure["source_files"].items():
            path = Path(name)
            if path.parent != parent:
                raise ValueError("PAYLOAD_RESUME_FAILURE_RECEIPT_SOURCE_PATH")
            with regular_file(parent, path.name) as stream:
                info = os.fstat(stream.fileno())
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != pin["sha256"] or info.st_size != pin["bytes"]:
                    raise ValueError("PAYLOAD_RESUME_FAILURE_RECEIPT_SOURCE_CHANGED")
                files[str(path)] = {"sha256": digest, "identity": identity(info)}
    previous, events = "0" * 64, []
    with sqlite3.connect((parent / "authority.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        for seq, raw, prior, digest in db.execute("SELECT * FROM events ORDER BY seq"):
            if (
                seq != len(events) + 1
                or prior != previous
                or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
            ):
                raise ValueError("PAYLOAD_RESUME_SOURCE_LEDGER_CHAIN")
            events.append(json.loads(raw))
            previous = digest
    if not events or events[-1]["kind"] != "HALT":
        raise ValueError("PAYLOAD_RESUME_SOURCE_NOT_HALTED")
    pf = json.loads((parent / "process-preflight.json").read_text())
    roles = [pf["observer"]["parent"], pf["observer"]["identity"], pf["observer"]["restorer"]]
    if pf["observer"].get("supervisor") is not None:
        roles.append(pf["observer"]["supervisor"])
    for role in roles:
        try:
            current = process_identity(role["pid"], include_io=False)
        except FileNotFoundError:
            continue
        if same_identity(current, role):
            raise ValueError("PAYLOAD_RESUME_SOURCE_PROCESS_STILL_PRESENT")
    checkpoints = None
    directory = parent / "payload-checkpoints"
    if directory.exists():
        source_plan = json.loads((parent / "plan.json").read_text())
        policy = json.loads((parent / "session-policy.json").read_text())
        if (
            content_hash({k: v for k, v in source_plan.items() if k != "plan_sha256"})
            != source_plan["plan_sha256"]
            or source_plan["plan_sha256"] != policy["materialization_plan_sha256"]
        ):
            raise ValueError("PAYLOAD_RESUME_SOURCE_CHECKPOINT_PLAN")
        checkpoints = verify_payload_checkpoints(directory, source_plan)
        for path in [
            parent / "plan.json",
            directory / "completed.jsonl",
            *sorted(directory.glob("checkpoint-*.json")),
        ]:
            with regular_file(path.parent, path.name) as stream:
                files[str(path)] = {
                    "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                    "identity": identity(os.fstat(stream.fileno())),
                }
    return {
        "files": files,
        "roles": roles,
        "source_ledger_halted": True,
        "read_only": True,
        "checkpoint_evidence": checkpoints,
    }


def verify_halted_source_evidence(proof):
    from adaptive_agent_harness.runtime.rootfs_observer import identity as process_identity
    from adaptive_agent_harness.runtime.rootfs_observer import same_identity

    for name, pin in proof["files"].items():
        path = Path(name)
        with regular_file(path.parent, path.name) as stream:
            if (
                identity(os.fstat(stream.fileno())) != pin["identity"]
                or hashlib.file_digest(stream, "sha256").hexdigest() != pin["sha256"]
            ):
                raise ValueError("PAYLOAD_RESUME_SESSION_EVIDENCE_CHANGED")
    for role in proof["roles"]:
        try:
            current = process_identity(role["pid"], include_io=False)
        except FileNotFoundError:
            continue
        if same_identity(current, role):
            raise ValueError("PAYLOAD_RESUME_SOURCE_PROCESS_STILL_PRESENT")


class WheelPayloadRecovery:
    """One new private output and append-only checkpoints; never resumes a session.

    Checkpoints are hints. A subsequent authority must inspect all actual source
    files again and bind a new resume contract. No old approval is carried forward.
    """

    def __init__(
        self, output: Path, plan: dict, *, resume=None, checkpoint_every=64, resource_policy=None
    ):
        if type(checkpoint_every) is not int or not 1 <= checkpoint_every <= 1024:
            raise ValueError("PAYLOAD_CHECKPOINT_INTERVAL")
        self.output, self.plan, self.resume = output.absolute(), plan, resume
        self.interval = checkpoint_every
        self.directory = self.output.parent / "payload-checkpoints"
        self.rows, self.head, self.reused = 0, "0" * 64, 0
        self.last_checkpoint = None
        self.started = time.monotonic()
        self.stream = None
        self.io_stream = None
        self.diagnostics = None
        self.io_control = None
        self.first_error = None
        self.last_completed_file = None
        self.resource_policy = None
        self.file_gate = None
        self.chunk_gate = None
        if resource_policy is not None:
            from adaptive_agent_harness.runtime.wheel_resources import PayloadResourcePolicy

            self.resource_policy = PayloadResourcePolicy.model_validate(
                resource_policy
            ).model_dump()
            if checkpoint_every != self.resource_policy["checkpoint_every_files"]:
                raise ValueError("PAYLOAD_RESOURCE_CHECKPOINT_BINDING")

    def binding(self):
        body = {
            "protocol": "ATOMIC_PAYLOAD_CHECKPOINT_V1",
            "checkpoint_every_files": self.interval,
            "resume_sha256": self.resume["resume_sha256"] if self.resume else None,
            "output": str(self.output),
            "checkpoint_directory": str(self.directory),
        }
        if self.resource_policy is not None:
            body["resource_policy"] = self.resource_policy
        return body

    def before_file(self):
        if self.resource_policy is not None:
            if self.file_gate is None:
                raise ValueError("PAYLOAD_RESOURCE_GATE_REQUIRED")
            if self.resource_policy.get("cooperative_io") and self.chunk_gate is None:
                raise ValueError("PAYLOAD_COOPERATIVE_GATE_REQUIRED")
            self.file_gate()

    def cooperate(self, pending, flush):
        if self.resource_policy and self.resource_policy.get("cooperative_io"):
            if self.chunk_gate is None:
                raise ValueError("PAYLOAD_COOPERATIVE_GATE_REQUIRED")
            self.chunk_gate(pending, flush)

    def start(self, plan, output, *, observe):
        if plan != self.plan or output.absolute() != self.output:
            raise ValueError("PAYLOAD_RECOVERY_OUTPUT_BINDING")
        _private_directory(self.output.parent)
        if self.resume:
            source = Path(self.resume["source_root"])
            if self.output.is_relative_to(source) or source.is_relative_to(self.output):
                raise ValueError("PAYLOAD_RECOVERY_SOURCE_OUTPUT_OVERLAP")
            verify_resume_source(self.resume, plan, observe=observe)
        self.directory.mkdir(mode=0o700)
        self.stream = (self.directory / "completed.jsonl").open("xb", buffering=0)
        os.chmod(self.directory / "completed.jsonl", 0o600)
        fd = os.open(
            self.directory / "io-events.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        self.io_stream = os.fdopen(fd, "wb", buffering=0)
        self.diagnostics = RootfsIO(
            fd,
            seed=content_hash(self.binding()),
            control=self.io_control,
            clock=self.io_control.clock if self.io_control else time.monotonic,
        )
        if self.io_control is not None and self.io_control.policy.independent_io_observation:
            self.io_control.io_state_sink = lambda state: self.diagnostics.emit(
                {"kind": "STATE", "state": state, "monotonic": self.io_control.clock()}
            )

    def reusable(self, name):
        return bool(
            self.resume
            and name in self.resume["files"]
            and self.resume["files"][name]["disposition"] == "REUSE_VERIFIED_COPY"
        )

    @contextmanager
    def source(self, name):
        if not self.reusable(name):
            raise ValueError("PAYLOAD_RESUME_UNVERIFIED_REUSE")
        with _resume_file(Path(self.resume["source_root"]), name) as stream:
            before = os.fstat(stream.fileno())
            expected = {k: self.resume["files"][name][k] for k in identity(before)}
            if identity(before) != expected:
                raise ValueError("PAYLOAD_RESUME_SOURCE_CHANGED")
            yield stream
            if identity(before) != identity(os.fstat(stream.fileno())):
                raise ValueError("PAYLOAD_RESUME_SOURCE_CHANGED")

    def temporary(self):
        path = self.directory / ("pending-" + str(uuid4()))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        return path, os.fdopen(fd, "wb")

    def publish(self, temporary, destination, row, *, observe):
        from adaptive_agent_harness.porting.rootfs_io import operation

        with operation(self.diagnostics, "Directory Sync", row["path"]):
            return self._publish(temporary, destination, row, observe=observe)

    def _publish(self, temporary, destination, row, *, observe):
        started = time.monotonic()
        _private_directory(destination.parent)
        if destination.exists() or destination.is_symlink():
            raise ValueError("PAYLOAD_ATOMIC_DESTINATION_EXISTS")
        parent_fd = os.open(self.output.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            publish_directory(
                parent_fd,
                temporary.relative_to(self.output.parent).as_posix(),
                destination.relative_to(self.output.parent).as_posix(),
            )
        finally:
            os.close(parent_fd)
        fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
            observe("PUBLISH_DIRECTORY_FSYNC", 0)
        finally:
            os.close(fd)
        reused = self.reusable(row["path"])
        payload = {
            "path": row["path"],
            "sha256": row["sha256"],
            "bytes": row["bytes"],
            "mode": row["mode"],
            "reused_verified_copy": reused,
            "monotonic": time.monotonic(),
            "publish_seconds": time.monotonic() - started,
        }
        body = {"sequence": self.rows + 1, "previous": self.head, "payload": payload}
        digest = content_hash(body)
        raw = (json.dumps({**body, "sha256": digest}, separators=(",", ":")) + "\n").encode()
        view = memoryview(raw)
        while view:
            count = self.stream.write(view)
            if not count:
                raise ValueError("PAYLOAD_CHECKPOINT_WRITE")
            view = view[count:]
        self.rows += 1
        self.last_completed_file = row["path"]
        self.head = digest
        self.reused += reused
        if self.rows % self.interval == 0:
            self.checkpoint(observe=observe)

    def checkpoint(self, *, observe):
        from adaptive_agent_harness.porting.rootfs_io import operation

        with operation(self.diagnostics, "Checkpoint"):
            self._checkpoint(observe=observe)

    def _checkpoint(self, *, observe):
        os.fsync(self.stream.fileno())
        observe("CHECKPOINT_FSYNC", 0)
        data = {
            "protocol": "PAYLOAD_DURABLE_CHECKPOINT_V1",
            "plan_sha256": self.plan["plan_sha256"],
            "recovery_binding": self.binding(),
            "completed_files": self.rows,
            "chain_tail": self.head,
            "journal_bytes": self.stream.tell(),
            "monotonic": time.monotonic(),
            "whole_payload_verified": False,
        }
        path = self.directory / f"checkpoint-{self.rows:06d}.json"
        if not path.exists():
            save_once(path, data)
            fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        self.last_checkpoint = str(path)

    def finish(self, *, observe):
        self.checkpoint(observe=observe)
        self.stream.close()
        return {
            "binding": self.binding(),
            "completed_files": self.rows,
            "reused_verified_copies": self.reused,
            "last_checkpoint": self.last_checkpoint,
            "chain_tail": self.head,
        }

    def close(self):
        if self.stream is not None and not self.stream.closed:
            self.stream.close()
        if self.io_stream is not None and not self.io_stream.closed:
            self.io_stream.close()
            if self.first_error is not None:
                save_once(self.directory / "first-error.json", self.first_error)
            save_once(self.directory / "io-summary.json", self.diagnostics.summary())


def verify_payload_checkpoints(directory: Path, plan: dict, *, expected_binding=None) -> dict:
    """Verify durable prefixes without declaring any actual payload bytes correct."""
    from adaptive_agent_harness.harness._utils import read_regular

    _private_directory(directory)
    expected = {r["path"]: r for r in plan["members"] if r["disposition"] == "KEEP"}
    head, offset, seen = "0" * 64, 0, set()
    prefixes = {0: (head, 0)}
    incomplete = False
    last_completed_file = None
    with regular_file(directory, "completed.jsonl") as stream:
        if os.fstat(stream.fileno()).st_nlink != 1:
            raise ValueError("PAYLOAD_CHECKPOINT_HARDLINK")
        for index in range(len(expected) + 1):
            raw = stream.readline(8193)
            if not raw:
                break
            if len(raw) > 8192:
                raise ValueError("PAYLOAD_CHECKPOINT_ROW_LIMIT")
            if not raw.endswith(b"\n"):
                incomplete = True
                break
            row = json.loads(raw)
            body = {k: v for k, v in row.items() if k != "sha256"}
            payload = row["payload"]
            name = payload["path"]
            if (
                row["sequence"] != index + 1
                or row["previous"] != head
                or content_hash(body) != row["sha256"]
                or name in seen
                or name not in expected
                or any(payload[k] != expected[name][k] for k in ("sha256", "bytes", "mode"))
            ):
                raise ValueError("PAYLOAD_CHECKPOINT_CHAIN_OR_MEMBER")
            seen.add(name)
            last_completed_file = name
            head = row["sha256"]
            offset += len(raw)
            prefixes[index + 1] = (head, offset)
        else:
            raise ValueError("PAYLOAD_CHECKPOINT_MEMBER_LIMIT")
    acks = []
    for path in sorted(directory.glob("checkpoint-*.json")):
        raw, _ = read_regular(directory, path.name, 64 * 1024, reject_hardlinks=True)
        ack = json.loads(raw)
        count = ack["completed_files"]
        binding = ack["recovery_binding"]
        if (
            ack["protocol"] != "PAYLOAD_DURABLE_CHECKPOINT_V1"
            or type(count) is not int
            or count < 0
            or ack["plan_sha256"] != plan["plan_sha256"]
            or ack["whole_payload_verified"] is not False
            or path.name != f"checkpoint-{count:06d}.json"
            or prefixes.get(count) != (ack["chain_tail"], ack["journal_bytes"])
            or binding["checkpoint_directory"] != str(directory.absolute())
            or binding["protocol"] != "ATOMIC_PAYLOAD_CHECKPOINT_V1"
            or Path(binding["output"]).parent != directory.absolute().parent
            or (expected_binding is not None and binding != expected_binding)
        ):
            raise ValueError("PAYLOAD_CHECKPOINT_ACK_BINDING")
        acks.append(count)
    return {
        "chain_verified": True,
        "journal_complete_rows": len(seen),
        "journal_incomplete_tail": incomplete,
        "durable_completed_files": max(acks, default=0),
        "chain_tail": head,
        "last_completed_file": last_completed_file,
        "whole_payload_integrity_verified": False,
        "actual_file_revalidation_required": True,
    }
