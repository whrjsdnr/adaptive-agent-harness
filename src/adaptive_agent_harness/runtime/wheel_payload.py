"""Inert Wheel tool over existing append-only Authority/Audit; no Runtime launch."""

import hashlib
import json
import math
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.porting.vision_packaging import (
    materialize_wheel_runtime_payload,
    verify_wheel_runtime_payload,
    wheel_runtime_payload_subject,
)
from adaptive_agent_harness.porting.vision_standalone_review import save_once
from adaptive_agent_harness.porting.wheel_policy import InertPayloadContentGate
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.vision_standalone import WheelPayloadAuthority


def finalize_payload_audit(audit, directory: Path, binding: dict) -> dict:
    """Persist the first terminal result, including errors; no second drain retry.

    This path uses a synchronous writer, not a background queue. Unknown writer
    types cannot assert a zero pending count or a confirmed exit.
    """
    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit

    path = directory / "audit-finalization.json"
    if (directory / "audit-finalization-write-failure.json").exists():
        raise ValueError("PAYLOAD_AUDIT_FINALIZATION_PUBLICATION_FAILED")
    if path.exists():
        with regular_file(directory, path.name) as stream:
            previous = json.load(stream)
        if previous["binding"] != binding:
            raise ValueError("PAYLOAD_AUDIT_FINALIZATION_BINDING")
        return previous
    start = time.monotonic()
    error = None
    try:
        flush = audit.finish_storage()
    except BaseException as failure:
        error = {"type": type(failure).__name__, "reason": str(failure)}
        flush = getattr(audit, "finalization", None)
    synchronous = type(audit) is PersistentAttemptAudit
    submitted = audit.submitted_events if synchronous else None
    committed = audit.committed_events if synchronous else None
    pending = 0 if synchronous and submitted == committed and not audit.commit_errors else None
    closed = bool(
        synchronous
        and audit.db is None
        and flush
        and not flush.get("close_error")
        and (flush.get("opened") is False or "end" in flush)
    )
    verified = bool(flush and flush.get("verified") and error is None and pending == 0 and closed)
    proof = {
        "protocol": "PAYLOAD_AUDIT_FINALIZATION_V1",
        "binding": binding,
        "writer_mode": "SYNCHRONOUS_CALLER" if synchronous else "UNKNOWN",
        "queue_pending_count": pending,
        "queue_count_basis": "NO_ASYNC_QUEUE_ALL_SUBMISSIONS_COMMITTED"
        if pending == 0
        else "UNKNOWN",
        "submitted_events": submitted,
        "committed_events": committed,
        "commit_errors": audit.commit_errors if synchronous else None,
        "drain_start": start,
        "drain_end": time.monotonic(),
        "flush_result": flush,
        "writer_exit_status": "CONNECTION_CLOSED_NO_WRITER_THREAD" if closed else "UNKNOWN",
        "sqlite_commit_status": "ALL_SUBMISSIONS_COMMITTED" if pending == 0 else "UNKNOWN",
        "error": error,
        "status": "DRAIN_VERIFIED" if verified else "DRAIN_UNKNOWN",
        "runtime_verified": False,
    }
    try:
        save_once(path, proof)
    except BaseException as failure:
        save_once(
            directory / "audit-finalization-write-failure.json",
            {
                "binding": binding,
                "status": "DRAIN_UNKNOWN",
                "type": type(failure).__name__,
                "reason": str(failure),
            },
        )
        raise
    return proof


def payload_audit_binding(scope, review_sha256):
    return {"session_id": str(scope["session_id"]), "review_sha256": review_sha256}


def payload_failure_primary(evidence: dict) -> tuple[dict, dict]:
    """Order observed reports only when owned-PID monotonic evidence proves it.

    A helper disappearing during failure unwind must not hide an earlier Worker
    error. Missing timestamps never imply an order or a physical root cause.
    """
    fallback = (
        evidence.get("first_failure")
        or evidence["process_cleanup"].get("first_failure")
        or {"reason": "WORKER_EXIT_FAILED", "exit_code": evidence.get("child_returncode")}
    )
    worker = evidence.get("worker_reported_failure") or {}
    ack = worker.get("stop_ack") or {}
    worker_time = ack.get("monotonic")
    supervisor_time = evidence.get("supervisor_observed_failure_monotonic")
    valid_times = all(
        type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0
        for stamp in (worker_time, supervisor_time)
    )
    bound = {
        "scope": "OBSERVED_REPORT_ORDER_NOT_UNOBSERVED_PHYSICAL_CAUSALITY",
        "worker_error_reported_by": worker_time,
        "supervisor_error_observed_at": supervisor_time,
        "order": "UNKNOWN_WITHOUT_ORDERED_BOUND_EVIDENCE",
    }
    if (
        worker.get("status") == "HALTED"
        and ack.get("kind") == "PYTHON_UNWIND_ENTERED_NOT_PROCESS_EXIT"
        and ack.get("pid") == evidence.get("child_pid")
        and evidence.get("child_pid") is not None
        and valid_times
    ):
        if worker_time < supervisor_time:
            bound["order"] = "WORKER_ERROR_REPORTED_BEFORE_SUPERVISOR_OBSERVATION"
            return worker.get("first_materializer_error") or {
                "type": worker.get("type"),
                "reason": worker.get("reason"),
                "source": "WORKER_FAILURE_REPORTED_BEFORE_SUPERVISOR_OBSERVATION",
            }, bound
        bound["order"] = "SUPERVISOR_OBSERVED_FIRST_OR_SAME_TIMESTAMP"
    return fallback, bound


def collect_payload_failure(
    execution: Path, scope: dict, evidence: dict, output: Path, *, origin="SUPERVISOR_POST_EXIT"
) -> dict:
    """Independent failure receipt; never fabricates Worker success or settles its reservation.

    Original main/WAL/SHM are opened only as regular read-only files. SQLite sees
    private copies so a reader cannot modify the original WAL lock metadata.
    """
    from adaptive_agent_harness.data.local import regular_file
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors
    from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
    from adaptive_agent_harness.runtime.buildkit_watchdog import store_build_receipt

    if not execution.is_absolute() or not output.is_absolute() or output.is_relative_to(execution):
        raise ValueError("PAYLOAD_FAILURE_COLLECTION_ISOLATED_PATH")
    no_symlink_ancestors(output)
    output.mkdir(mode=0o700)
    source_files = {}
    audit = {
        "status": "NOT_CREATED",
        "queue_drain_confirmed": False,
        "drain_status": "DRAIN_UNKNOWN",
    }
    errors = list(evidence.get("secondary_errors", []))
    snapshots = output / "sqlite-snapshot"
    snapshots.mkdir(mode=0o700)
    ledger = {"status": "NOT_CREATED"}
    try:
        preflight_path = execution / "process-preflight.json"
        if preflight_path.exists():
            from adaptive_agent_harness.runtime.rootfs_observer import identity, same_identity

            with regular_file(execution, preflight_path.name) as stream:
                pf = json.load(stream)["observer"]
            for name in ("parent", "identity", "restorer"):
                wanted = pf[name]
                try:
                    observed = identity(wanted["pid"], include_io=False)
                except FileNotFoundError:
                    continue
                if same_identity(observed, wanted):
                    raise ValueError("PAYLOAD_FAILURE_SNAPSHOT_PROCESS_STILL_PRESENT")
        for stem in ("authority.sqlite", "audit.sqlite3"):
            for suffix in ("", "-wal", "-shm"):
                source = execution / (stem + suffix)
                if not source.exists():
                    continue
                with regular_file(execution, source.name) as inp:
                    before = os.fstat(inp.fileno())
                    if (
                        before.st_uid != os.getuid()
                        or before.st_nlink != 1
                        or before.st_size > 64 * 1024**2
                    ):
                        raise ValueError("PAYLOAD_FAILURE_SQLITE_SOURCE_BOUND")
                    digest = hashlib.sha256()
                    with (snapshots / source.name).open("xb") as target:
                        os.chmod(target.name, 0o600)
                        while block := inp.read(1024**2):
                            target.write(block)
                            digest.update(block)
                    after = os.fstat(inp.fileno())
                    if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                        after.st_ino,
                        after.st_size,
                        after.st_mtime_ns,
                        after.st_ctime_ns,
                    ):
                        raise ValueError("PAYLOAD_FAILURE_SQLITE_SOURCE_CHANGED")
                source_files[str(source)] = {"sha256": digest.hexdigest(), "bytes": before.st_size}
        for name in ("session-policy.json", "plan.json", "process-preflight.json", "failure.json"):
            source = execution / name
            if source.exists():
                with regular_file(execution, name) as stream:
                    info = os.fstat(stream.fileno())
                    source_files[str(source)] = {
                        "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                        "bytes": info.st_size,
                    }
        authority = snapshots / "authority.sqlite"
        if authority.exists():
            previous, events = "0" * 64, []
            with sqlite3.connect(authority.as_uri() + "?mode=ro", uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("PAYLOAD_FAILURE_LEDGER_INTEGRITY")
                for seq, raw, prior, digest in db.execute("SELECT * FROM events ORDER BY seq"):
                    if (
                        seq != len(events) + 1
                        or prior != previous
                        or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
                    ):
                        raise ValueError("PAYLOAD_FAILURE_LEDGER_CHAIN")
                    events.append(json.loads(raw))
                    previous = digest
            ledger = {
                "status": "HALTED" if events and events[-1]["kind"] == "HALT" else "NOT_HALTED",
                "kinds": [row["kind"] for row in events],
                "head": previous,
            }
        path = snapshots / "audit.sqlite3"
        if path.exists():
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("PAYLOAD_FAILURE_AUDIT_SQLITE_INTEGRITY")
                rows = db.execute("SELECT payload FROM audit ORDER BY seq").fetchall()
            chain = verify_attempt_audit(path, len(rows))
            audit = {
                "status": "COMMITTED_PREFIX_RECOVERED_NOT_DRAIN_PROOF",
                "chain": chain,
                "kinds": [json.loads(row[0])["kind"] for row in rows],
                "queue_drain_confirmed": False,
            }
            finalization_path = execution / "audit-finalization.json"
            if finalization_path.exists():
                with regular_file(execution, finalization_path.name) as stream:
                    info = os.fstat(stream.fileno())
                    if info.st_nlink != 1 or info.st_uid != os.getuid():
                        raise ValueError("PAYLOAD_AUDIT_FINALIZATION_IDENTITY")
                    raw_finalization = stream.read(1024 * 1024 + 1)
                if len(raw_finalization) > 1024 * 1024:
                    raise ValueError("PAYLOAD_AUDIT_FINALIZATION_SIZE")
                terminal = json.loads(raw_finalization)
                if terminal["binding"] != payload_audit_binding(scope, evidence["review_sha256"]):
                    raise ValueError("PAYLOAD_AUDIT_FINALIZATION_BINDING")
                audit["finalization"] = terminal
                audit["finalization_sha256"] = hashlib.sha256(raw_finalization).hexdigest()
                source_files[str(finalization_path)] = {
                    "sha256": audit["finalization_sha256"],
                    "bytes": len(raw_finalization),
                }
                confirmed = (
                    terminal.get("protocol") == "PAYLOAD_AUDIT_FINALIZATION_V1"
                    and terminal.get("status") == "DRAIN_VERIFIED"
                    and terminal.get("queue_pending_count") == 0
                    and terminal.get("submitted_events")
                    == terminal.get("committed_events")
                    == len(rows)
                    and terminal.get("writer_exit_status") == "CONNECTION_CLOSED_NO_WRITER_THREAD"
                    and terminal.get("flush_result", {}).get("verified") is True
                    and terminal.get("error") is None
                )
                audit["queue_drain_confirmed"] = confirmed
                audit["drain_status"] = "DRAIN_VERIFIED" if confirmed else "DRAIN_UNKNOWN"
                if confirmed:
                    audit["status"] = "COMMITTED_PREFIX_AND_TERMINAL_DRAIN_VERIFIED"
            else:
                audit["drain_status"] = "DRAIN_UNKNOWN"
        for name, pin in source_files.items():
            path = Path(name)
            with regular_file(execution, path.name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != pin["sha256"]:
                    raise ValueError("PAYLOAD_FAILURE_ORIGINAL_CHANGED_DURING_RESTORE")
    except Exception as error:
        errors.append(
            {"stage": "AUDIT_SQLITE_RECOVERY", "type": type(error).__name__, "reason": str(error)}
        )
        audit = {
            "status": "UNKNOWN_RECOVERY_FAILED",
            "queue_drain_confirmed": False,
            "drain_status": "DRAIN_UNKNOWN",
        }
    checkpoint = evidence.get("checkpoint")
    primary, primary_evidence = payload_failure_primary(evidence)
    body = {
        "protocol": "SUPERVISOR_PAYLOAD_FAILURE_RECEIPT_V1",
        "origin": origin,
        "created_at": datetime.now(UTC).isoformat(),
        "monotonic": time.monotonic(),
        "collector_implementation_sha256": implementation_hash(),
        "session_id": scope["session_id"],
        "review_sha256": evidence["review_sha256"],
        "execution_root": str(execution),
        "plan_sha256": scope["plan_sha256"],
        "environment_sha256": scope["environment_sha256"],
        "status": "HALTED",
        "first_failure": primary,
        "first_failure_evidence": primary_evidence,
        "supervisor_observed_failure": evidence["process_cleanup"].get("first_failure"),
        "worker_reported_failure": evidence.get("worker_reported_failure"),
        "exit_code": evidence.get("child_returncode"),
        "signal": evidence.get("kernel_termination_signal"),
        "signal_sender": "UNKNOWN_WITHOUT_KERNEL_SIGINFO",
        "last_checkpoint": checkpoint,
        "published_files": checkpoint.get("journal_complete_rows") if checkpoint else None,
        "published_count_source": "COMPLETION_JOURNAL_NOT_A_FULL_DISK_REHASH",
        "audit": audit,
        "ledger": ledger,
        "cleanup": evidence["process_cleanup"],
        "helper_cleanup": evidence.get("helper_cleanup", []),
        "source_files": source_files,
        "secondary_errors": errors,
        "reservation_settled_by_this_collector": False,
        "full_payload_integrity_verified": False,
        "runtime_verified": False,
    }
    # Existing receipt publisher preserves its first error and emits an independent
    # receipt-write-failure.json if the primary receipt cannot be committed.
    store_build_receipt(
        output, body, audit=lambda failure: save_once(output / "collector-error.json", failure)
    )
    return {
        "path": str(output / "receipt.json"),
        "sha256": hashlib.sha256((output / "receipt.json").read_bytes()).hexdigest(),
        "status": "HALTED",
        "secondary_errors": errors,
    }


def verify_payload_audit(path, run_id, expected, *, resource_aware=False):
    """Independent exact event count and pause/resume pairing, not merely a valid chain."""
    from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit

    if type(expected) is not int or not 2 <= expected <= 4000:
        raise ValueError("PAYLOAD_AUDIT_EXPECTED_COUNT")
    proof = verify_attempt_audit(path, expected)
    with sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True) as db:
        rows = [json.loads(raw) for (raw,) in db.execute("SELECT payload FROM audit ORDER BY seq")]
    kinds = [row["kind"] for row in rows]
    prefix = (
        ["PAYLOAD_START", "PAYLOAD_RESOURCE_PREFLIGHT"] if resource_aware else ["PAYLOAD_START"]
    )
    middle = kinds[len(prefix) : -1]
    if (
        any(row["run_id"] != run_id for row in rows)
        or kinds[: len(prefix)] != prefix
        or kinds[-1] != "PAYLOAD_VERIFIED"
        or (not resource_aware and middle)
        or middle != ["PAYLOAD_PAUSED", "PAYLOAD_RESUMED"] * (len(middle) // 2)
    ):
        raise ValueError("PAYLOAD_AUDIT_STATE_SEQUENCE")
    return proof


def invoke_wheel_payload_tool(
    authority,
    plan,
    output,
    approval,
    *,
    content_contract,
    content_approval,
    audit,
    check,
    recovery=None,
    resource_control=None,
    memory_policy_contract=None,
    memory_policy_approval=None,
    on_failure=None,
):
    """Caller validates SESSION_OPEN/TERMINATE, limits, independent observer/restorer."""
    output = Path(output)
    grant = IntegrationApproval.model_validate(approval)
    if (
        not isinstance(authority, WheelPayloadAuthority)
        or authority.policy.materialization_plan_sha256 != plan["plan_sha256"]
        or authority.policy.environment_sha256 != plan["environment_sha256"]
        or grant.review_sha256 != authority.policy.review_sha256
    ):
        raise ValueError("WHEEL_PAYLOAD_TOOL_SCOPE")
    check()
    subject = wheel_runtime_payload_subject(
        plan, output, recovery=recovery.binding() if recovery is not None else None
    )
    grant.require(IntegrationAction.TOOL, subject)
    gate = InertPayloadContentGate(
        content_contract, content_approval, review_sha256=authority.policy.review_sha256
    )
    gate.require_plan(plan)
    if (resource_control is not None) != bool(
        recovery is not None and recovery.resource_policy is not None
    ):
        raise ValueError("PAYLOAD_RESOURCE_CONTROL_BINDING")
    scoped_memory = bool(
        resource_control and resource_control.policy.memory_profile == "INERT_DEV_TEST_C20"
    )
    if scoped_memory:
        if memory_policy_contract is None or memory_policy_approval is None:
            raise ValueError("PAYLOAD_MEMORY_POLICY_SEPARATE_APPROVAL_REQUIRED")
        memory_grant = IntegrationApproval.model_validate(memory_policy_approval)
        memory_grant.require(IntegrationAction.TOOL, content_hash(memory_policy_contract))
        if (
            memory_grant.review_sha256 != authority.policy.review_sha256
            or memory_policy_contract["protocol"] != "SCOPED_INERT_PAYLOAD_MEMORY_C20_V1"
            or memory_policy_contract["environment_sha256"] != plan["environment_sha256"]
            or memory_policy_contract["plan_sha256"] != plan["plan_sha256"]
            or memory_policy_contract["output"] != str(output.absolute())
            or memory_policy_contract["session_id"] != str(authority.policy.session_id)
            or memory_policy_contract["resource_policy"] != resource_control.policy.model_dump()
            or memory_policy_contract["runtime_execution"] is not False
            or memory_policy_contract["maximum_attempts"] != 1
            or memory_policy_contract["maximum_seconds"] != 1800
            or memory_policy_contract["network"] != "none"
        ):
            raise ValueError("PAYLOAD_MEMORY_POLICY_TOOL_BINDING")
    elif memory_policy_contract is not None or memory_policy_approval is not None:
        raise ValueError("PAYLOAD_MEMORY_POLICY_UNEXPECTED")
    revision = implementation_hash()
    run = authority.reserve_phase(
        "materialization",
        rationale="Exact inert file placement, not Runtime",
        revision_sha256=revision,
    )
    receipt_path = output.parent / (run + ".receipt.json")
    audit_binding = payload_audit_binding(
        {"session_id": authority.policy.session_id}, authority.policy.review_sha256
    )
    audit_count = 0

    def event(kind, payload):
        nonlocal audit_count
        check()
        from adaptive_agent_harness.porting.rootfs_io import operation

        with operation(
            recovery.diagnostics
            if recovery and recovery.io_stream and not recovery.io_stream.closed
            else None,
            "Audit Commit",
        ):
            if audit([{"kind": kind, "run_id": run, "payload": payload}])["committed"] != 1:
                raise ValueError("WHEEL_PAYLOAD_AUDIT_COMMIT")
        audit_count += 1

    try:
        if recovery is not None and recovery.resource_policy is not None:
            from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl

            if (
                type(resource_control) is not PayloadResourceControl
                or resource_control.policy.model_dump() != recovery.resource_policy
            ):
                raise ValueError("PAYLOAD_RESOURCE_CONTROL_BINDING")
            recovery.io_control = resource_control
            recovery.file_gate = lambda: resource_control.before_file(
                checkpoint=lambda: recovery.checkpoint(observe=lambda *_: check()),
                commit=lambda kind, payload: event(
                    kind,
                    {
                        **payload,
                        "checkpoint": recovery.last_checkpoint,
                        "completed_files": recovery.rows,
                    },
                ),
            )

            def cooperative_checkpoint(flush):
                flush()
                recovery.checkpoint(observe=lambda *_: check())

            recovery.chunk_gate = lambda pending, flush: resource_control.safe_point(
                checkpoint=lambda: cooperative_checkpoint(flush),
                commit=lambda kind, payload: event(
                    kind,
                    {
                        **payload,
                        "checkpoint": recovery.last_checkpoint,
                        "completed_files": recovery.rows,
                    },
                ),
                pending=pending,
            )
        event("PAYLOAD_START", {"plan_sha256": plan["plan_sha256"], "subject_sha256": subject})
        if resource_control is not None:
            resource_control.preflight()
            event("PAYLOAD_RESOURCE_PREFLIGHT", {"policy": resource_control.policy.model_dump()})
        observe = resource_control.observe if resource_control else (lambda *_: check())
        result = materialize_wheel_runtime_payload(
            output,
            plan,
            authorize=lambda actual: actual == subject,
            observe=observe,
            inert_content_gate=gate,
            recovery=recovery,
            keep_io_open=bool(
                resource_control and resource_control.policy.independent_io_observation
            ),
        )
        proof = verify_wheel_runtime_payload(
            output,
            plan,
            result,
            observe=observe,
            hash_buffer_bytes=(recovery.resource_policy.get("io_strategy") or {}).get(
                "hash_buffer_bytes", 1048576
            )
            if recovery and recovery.resource_policy
            else 1048576,
            diagnostics=recovery.diagnostics
            if recovery and recovery.io_stream and not recovery.io_stream.closed
            else None,
        )
        from adaptive_agent_harness.porting.rootfs_io import operation

        diagnostics = (
            recovery.diagnostics
            if recovery and recovery.io_stream and not recovery.io_stream.closed
            else None
        )
        if recovery is not None:
            from adaptive_agent_harness.porting.wheel_checkpoint import verify_payload_checkpoints

            with operation(diagnostics, "Checkpoint"):
                cp = verify_payload_checkpoints(
                    recovery.directory, plan, expected_binding=recovery.binding()
                )
            if (
                cp["durable_completed_files"] != proof["files_verified"]
                or cp["journal_incomplete_tail"]
            ):
                raise ValueError("WHEEL_PAYLOAD_CHECKPOINT_INCOMPLETE")
            proof["checkpoints"] = cp
        event("PAYLOAD_VERIFIED", {"receipt_sha256": content_hash(result), "proof": proof})
        with operation(diagnostics, "Audit Commit"):
            terminal_audit = finalize_payload_audit(audit, output.parent, audit_binding)
            checkpoint = terminal_audit["flush_result"] or {"verified": False}
        if not checkpoint["verified"] or terminal_audit["status"] != "DRAIN_VERIFIED":
            raise ValueError("WHEEL_PAYLOAD_AUDIT_CHECKPOINT")
        receipt = {
            "run_id": run,
            "plan_sha256": plan["plan_sha256"],
            "result": result,
            "verification": proof,
            "checkpoint": checkpoint,
            "audit_events": audit_count,
            "audit_finalization": terminal_audit,
            "runtime_verified": False,
        }
        with operation(diagnostics, "Receipt Commit"):
            save_once(receipt_path, receipt)
            authority.settle_phase(run, content_hash(receipt), accepted=True)
        return {
            "receipt": str(receipt_path),
            "receipt_body_sha256": content_hash(receipt),
            "run_id": run,
            "runtime_verified": False,
        }
    except BaseException as error:
        if on_failure is not None:
            on_failure()
        failure = {
            "run_id": run,
            "status": "HALTED",
            "error_type": type(error).__name__,
            "reason": str(error),
            "partial_output_preserved": output.exists(),
            "runtime_verified": False,
        }
        try:
            failure["audit_finalization"] = finalize_payload_audit(
                audit, output.parent, audit_binding
            )
        except BaseException as finalization_error:
            failure["audit_finalization"] = {
                "status": "DRAIN_UNKNOWN",
                "type": type(finalization_error).__name__,
                "reason": str(finalization_error),
            }
        if not receipt_path.exists():
            save_once(receipt_path, failure)
        if authority.snapshot()["pending"]:
            authority.settle_phase(
                run,
                content_hash(failure),
                accepted=False,
                safety_failure="WHEEL_PAYLOAD_PROTECTION_FAILURE",
            )
        raise
