"""Exact approved inert Wheel placement. No installer, Docker, model or network calls."""

import argparse
import hashlib
import json
import os
import select
import shutil
import signal
import sqlite3
import stat
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.run_arm64_materialization import (
    PrestartedRestore,
    RootfsGuard,
    apply_limits,
    process_budget,
)

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
)
from adaptive_agent_harness.porting.vision_packaging import (
    verify_wheel_runtime_payload,
    wheel_runtime_payload_subject,
)
from adaptive_agent_harness.porting.vision_standalone_review import save_once
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.rootfs_observer import PrestartedObserver, observer_worker
from adaptive_agent_harness.runtime.vision_standalone import (
    WheelPayloadAuthority,
    WheelPayloadSessionPolicy,
)
from adaptive_agent_harness.runtime.wheel_payload import invoke_wheel_payload_tool

PROTOCOL = "INERT_WHEEL_PAYLOAD_SESSION_V1"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path, expected=None):
    raw, _ = read_regular(path.parent, path.name, 64 * 1024**2, reject_hardlinks=True)
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("WHEEL_SESSION_FILE_SHA_CHANGED")
    return json.loads(raw)


def script_hashes():
    return {str(p.absolute()): sha(p) for p in sorted(Path("scripts").rglob("*.py"))}


def tool_python_identity():
    executable = Path(sys.executable).resolve(strict=True)
    return {
        "path": str(executable),
        "sha256": sha(executable),
        "version": list(sys.version_info[:3]),
    }


def subjects(scope, plan, content):
    result = {
        "SESSION_OPEN": content_hash(scope),
        "PAYLOAD_TOOL": wheel_runtime_payload_subject(
            plan, Path(scope["output"]), recovery=scope.get("recovery")
        ),
        "CONTENT_TOOL": content_hash(content),
        "TERMINATE_AGENT": content_hash(
            {
                "operation": PROTOCOL,
                "cleanup": scope["execution_root"],
                "scope_sha256": content_hash(scope),
            }
        ),
    }
    if scope.get("memory_policy_contract") is not None:
        result["MEMORY_POLICY_TOOL"] = content_hash(scope["memory_policy_contract"])
    return result


def validate(path, expected, authorization=None, *, now=None):
    now = now or datetime.now(UTC)
    review = load(path, expected)
    s = review["scope"]
    if (
        review["status"] != "REQUESTED"
        or review["mode"] != "DEV_TEST"
        or s["protocol"] != PROTOCOL
        or implementation_hash() != s["implementation_sha256"]
        or script_hashes() != s["scripts"]
        or tool_python_identity() != s["tool_python"]
        or not datetime.fromisoformat(s["created_at"])
        <= now
        < datetime.fromisoformat(s["start_before"])
        or datetime.fromisoformat(s["expires_at"]) <= now
        or s["maximum_seconds"] != 1800
        or s["maximum_attempts"] != 1
        or s["network"] != "none"
        or s["downloads"] != 0
        or s["installations"] != 0
        or s["runtime_execution"] is not False
    ):
        raise ValueError("WHEEL_SESSION_REVIEW_NOT_EXECUTABLE")
    root = Path(s["execution_root"])
    no_symlink_ancestors(root)
    if (
        not root.is_absolute()
        or ".." in root.parts
        or root.parent != path.parent
        or Path(s["output"]) != root / "payload"
    ):
        raise ValueError("WHEEL_SESSION_OUTPUT_SCOPE")
    if [os.getuid(), os.getgid()] != s["uid_gid"]:
        raise ValueError("WHEEL_SESSION_OWNER_CHANGED")
    limits = s["resources"]
    if (
        limits["address_space_bytes"] != 3 * 1024**3
        or limits["real_uid_task_limit"] != 128
        or limits["cpu_seconds"] != 1800
        or limits["storage_bytes"] != 8 * 1024**3
        or len(limits["cpu_affinity"]) != 2
        or not set(limits["cpu_affinity"]) <= os.sched_getaffinity(0)
        or s["storage_budget_bytes"] != 8 * 1024**3
    ):
        raise ValueError("WHEEL_SESSION_RESOURCE_SCOPE")
    plan = load(path.parent / "payload-plan.json", s["plan_file_sha256"])
    content = load(path.parent / "content-contract.json", s["content_file_sha256"])
    from adaptive_agent_harness.runtime.payload_pressure_policy import (
        require_memory_policy_contract,
    )

    require_memory_policy_contract(s)
    if s.get("resource_policy") is not None:
        from adaptive_agent_harness.runtime.wheel_resources import PayloadResourcePolicy

        if (
            PayloadResourcePolicy.model_validate(s["resource_policy"]).model_dump()
            != s["resource_policy"]
            or s.get("supervisor") is None
            or s.get("recovery") is None
        ):
            raise ValueError("WHEEL_RESOURCE_REVIEW_BINDING")
    if s.get("recovery") is not None:
        from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

        resume = (
            load(path.parent / "resume-contract.json", s["resume_file_sha256"])
            if s.get("resume_file_sha256")
            else None
        )
        recovery = WheelPayloadRecovery(
            Path(s["output"]),
            plan,
            resume=resume,
            checkpoint_every=s["recovery"]["checkpoint_every_files"],
            resource_policy=s.get("resource_policy"),
        )
        if recovery.binding() != s["recovery"]:
            raise ValueError("WHEEL_SESSION_RECOVERY_BINDING")
        if s.get("resume_session_file_sha256"):
            from adaptive_agent_harness.porting.wheel_checkpoint import (
                verify_halted_source_evidence,
            )

            verify_halted_source_evidence(
                load(path.parent / "resume-source-session.json", s["resume_session_file_sha256"])
            )
    source_preflight = load(
        path.parent / "source-preflight.json", s["source_preflight_file_sha256"]
    )
    if (
        source_preflight["plan_sha256"] != plan["plan_sha256"]
        or source_preflight["source_integrity_verified"] is not True
        or source_preflight["source_members_verified"] != len(plan["members"])
        or source_preflight["materialized"] is not False
        or source_preflight["runtime_verified"] is not False
        or source_preflight["execution_authority"] is not False
        or source_preflight["exceptions_active"] is not False
    ):
        raise ValueError("WHEEL_SESSION_SOURCE_PREFLIGHT_BINDING")
    preflight_files = {
        (r["wheel_sha256"], r["path"], r["sha256"], r["bytes"], r["source_mode"])
        for r in source_preflight["content_blockers"]
    }
    content_files = {
        (r["wheel_sha256"], r["path"], r["sha256"], r["bytes"], r["source_mode"])
        for r in content["files"]
    }
    if preflight_files != content_files:
        raise ValueError("WHEEL_SESSION_SOURCE_PREFLIGHT_CONTENT_SCOPE")
    environment = load(
        path.parent.parent / "manifests/environment.PROPOSED.json", s["environment_file_sha256"]
    )
    if (
        plan["plan_sha256"] != s["plan_sha256"]
        or content["plan_sha256"] != plan["plan_sha256"]
        or plan["environment_sha256"] != s["environment_sha256"]
        or content["environment_sha256"] != s["environment_sha256"]
        or content["runtime_authorized"] is not False
        or content_hash(environment) != s["environment_sha256"]
        or environment.get("resource_policy") != s.get("resource_policy")
    ):
        raise ValueError("WHEEL_SESSION_PLAN_BINDING")
    if s.get("io_adaptation_file_sha256") is not None:
        from adaptive_agent_harness.orchestration.adaptation_campaign import io_runtime_binding
        from adaptive_agent_harness.runtime.resource_reassessment import require_storage_profile

        proposal = load(path.parent / "io-adaptation-proposal.json", s["io_adaptation_file_sha256"])
        bound = io_runtime_binding(proposal)
        if (
            environment.get("io_adaptation") != bound
            or environment.get("io_adaptation_file_sha256") != s["io_adaptation_file_sha256"]
            or s["resource_policy"].get("io_binding") != bound["binding"]
            or s["resource_policy"].get("io_strategy") != bound["strategy"]
            or bound["payload_requirements"]
            != {
                "bytes": plan["payload_bytes"],
                "files": plan["payload_unique_files"],
                "maximum_seconds": s["maximum_seconds"],
            }
        ):
            raise ValueError("WHEEL_IO_ADAPTATION_SCOPE_CHANGED")
        require_storage_profile(bound["profile"], Path(s["output"]))
    elif (
        environment.get("io_adaptation") is not None
        or s.get("resource_policy", {}).get("io_strategy") is not None
    ):
        raise ValueError("WHEEL_IO_ADAPTATION_EXACT_SCOPE_REQUIRED")
    if s["restore_command"] != [
        sys.executable,
        "-m",
        "scripts.run_wheel_payload_materialization",
        "--restore-wait",
        str(path),
    ]:
        raise ValueError("WHEEL_SESSION_RESTORE_COMMAND_CHANGED")
    if s["observer_command"] != [
        sys.executable,
        "-m",
        "scripts.run_wheel_payload_materialization",
        "--observer",
        str(path),
    ]:
        raise ValueError("WHEEL_SESSION_OBSERVER_COMMAND_CHANGED")
    if authorization is None:
        return review, plan, content, {}
    expected_subjects = subjects(s, plan, content)
    grants = {}
    rows = authorization["grants"]
    if len(rows) != len(expected_subjects):
        raise ValueError("WHEEL_SESSION_EXACT_GRANTS_REQUIRED")
    for role, subject in expected_subjects.items():
        action = IntegrationAction.TOOL if role.endswith("TOOL") else IntegrationAction(role)
        matches = [
            IntegrationApproval.model_validate(row)
            for row in rows
            if row["subject_sha256"] == subject
        ]
        if len(matches) != 1:
            raise ValueError("WHEEL_SESSION_GRANT_SCOPE")
        grant = matches[0]
        grant.require(action, subject, now=now)
        if grant.review_sha256 != expected or grant.expires_at != datetime.fromisoformat(
            s["expires_at"]
        ):
            raise ValueError("WHEEL_SESSION_GRANT_REVIEW")
        grants[role] = grant
    return review, plan, content, grants


def no_more_processes_or_network():
    def forbid(event, args):
        if event.startswith("socket.") or event in {
            "subprocess.Popen",
            "os.system",
            "os.fork",
            "os.forkpty",
            "os.posix_spawn",
            "os.posix_spawnp",
            "os.exec",
        }:
            raise RuntimeError("WHEEL_SESSION_NO_NETWORK_OR_POST_LIMIT_FORK")

    sys.addaudithook(forbid)


@contextmanager
def protected_signals(guard):
    interrupted = False

    def stop(signum, frame):
        nonlocal interrupted
        guard.termination_events = [
            *getattr(guard, "termination_events", []),
            {
                "signal": signum,
                "signal_name": signal.Signals(signum).name,
                "monotonic": time.monotonic(),
                "pid": os.getpid(),
                "ppid": os.getppid(),
                "frame_file": frame.f_code.co_filename if frame else None,
                "frame_line": frame.f_lineno if frame else None,
                "sender_pid": None,
                "sender_evidence": "UNKNOWN_PYTHON_SIGNAL_API_HAS_NO_SIGINFO",
            },
        ]
        if (
            interrupted
            or getattr(guard, "payload_failure_finalizing", False)
            or (guard.external is not None and getattr(guard.external, "writer_interrupted", False))
        ):
            return
        interrupted = True
        if guard.external is not None:
            guard.external.writer_interrupted = True
        raise RuntimeError("WHEEL_SESSION_OBSERVER_OR_OPERATOR_TERMINATION")

    old = {n: signal.signal(n, stop) for n in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield
    finally:
        for n, handler in old.items():
            signal.signal(n, handler)


@contextmanager
def preserve_preflight_failure(path, root, guard):
    from uuid import uuid4

    try:
        yield
    except BaseException as error:
        if not root.exists():
            save_once(
                path.parent / ("preflight-failure-" + str(uuid4()) + ".json"),
                {
                    "status": "BLOCKED_BEFORE_SESSION_OPEN",
                    "type": type(error).__name__,
                    "reason": str(error),
                    "actual_samples": guard.records,
                    "placement_attempts": 0,
                    "protection_unchanged": True,
                },
            )
        raise


def mark_payload_failure_finalizing(guard, observer):
    """Only failed placement has stopped. Preserve evidence within supervisor cleanup timeout."""
    guard.payload_failure_finalizing = True
    observer.writer_interrupted = True


def restore(root):
    no_symlink_ancestors(root)
    stage = load(
        root
        / (
            "final-stage-evidence.json"
            if (root / "final-stage-evidence.json").exists()
            else "stage-evidence.json"
        )
    )
    if Path(stage["tool_receipt"]).parent != root:
        raise ValueError("WHEEL_SESSION_RESTORE_RECEIPT_PATH")
    for name, digest in stage["files"].items():
        if Path(name).name != name:
            raise ValueError("WHEEL_SESSION_RESTORE_PATH")
        entry = root / name
        no_symlink_ancestors(entry)
        info = entry.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("WHEEL_SESSION_RESTORE_ENTRY")
        if sha(root / name) != digest:
            raise ValueError("WHEEL_SESSION_RESTORE_FILE_CHANGED")
    plan = load(root / "plan.json")
    receipt = load(Path(stage["tool_receipt"]))
    verify_wheel_runtime_payload(root / "payload", plan, receipt["result"], observe=lambda *_: None)
    if "recovery" in receipt["result"]:
        from adaptive_agent_harness.porting.wheel_checkpoint import verify_payload_checkpoints

        checkpoint = verify_payload_checkpoints(
            root / "payload-checkpoints",
            plan,
            expected_binding=receipt["result"]["recovery"]["binding"],
        )
        if (
            checkpoint["durable_completed_files"] != len(receipt["result"]["files"])
            or checkpoint["journal_incomplete_tail"]
        ):
            raise ValueError("WHEEL_SESSION_RESTORE_CHECKPOINT")
    from adaptive_agent_harness.runtime.wheel_payload import verify_payload_audit

    proof = verify_payload_audit(
        root / "audit.sqlite3",
        receipt["run_id"],
        receipt.get("audit_events", 2),
        resource_aware=bool(
            receipt["result"].get("recovery", {}).get("binding", {}).get("resource_policy")
        ),
    )
    with sqlite3.connect(f"file:{root}/authority.sqlite?mode=ro", uri=True) as db:
        previous = "0" * 64
        events = []
        for seq, raw, prior, digest in db.execute("SELECT * FROM events ORDER BY seq"):
            if (
                seq != len(events) + 1
                or prior != previous
                or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
            ):
                raise ValueError("WHEEL_SESSION_LEDGER_CHAIN")
            events.append(json.loads(raw))
            previous = digest
    results = [e for e in events if e["kind"] == "RESULT"]
    if (
        len(results) != 1
        or not results[0]["accepted"]
        or results[0]["receipt_sha256"] != content_hash(receipt)
        or any(e["kind"] == "HALT" for e in events)
    ):
        raise ValueError("WHEEL_SESSION_LEDGER_RESULT")
    return {
        "verified": True,
        "read_only": True,
        "guest_execution": False,
        "audit": proof,
        "ledger_events": len(events),
        "files_verified": len(receipt["result"]["files"]),
    }


def restore_wait(path, expected):
    review, _, _, _ = validate(path, expected)
    s = review["scope"]
    limits = apply_limits(s["resources"])
    no_more_processes_or_network()
    print(
        json.dumps({"status": "READY_FOR_STAGE", "pid": os.getpid(), "limits": limits}), flush=True
    )
    deadline = time.monotonic() + 1800
    parent = os.getppid()
    while time.monotonic() < deadline and os.getppid() == parent:
        if select.select([sys.stdin], [], [], 0.25)[0]:
            if os.read(sys.stdin.fileno(), 32) != b"RESTORE\n":
                raise ValueError("WHEEL_SESSION_RESTORE_TRIGGER")
            print(json.dumps(restore(Path(s["execution_root"]))), flush=True)
            return
    raise ValueError("WHEEL_SESSION_RESTORE_DEADLINE")


def validate_for_execution(path, expected, authorization):
    """Persist rejected environment checks without opening an execution session.

    Pure validate() stays read-only. Each rejected invocation gets fresh diagnostic
    storage; previous HALTED audit/ledger files are never opened for writing.
    """
    from uuid import uuid4

    from adaptive_agent_harness.porting.runtime_build_session import (
        append_attempt_audit,
        verify_attempt_audit,
    )
    from adaptive_agent_harness.runtime.resource_reassessment import EnvironmentFingerprintMismatch

    try:
        return validate(path, expected, authorization)
    except EnvironmentFingerprintMismatch as error:
        event = {
            **error.evidence,
            "timestamp": datetime.now(UTC).isoformat(),
            "monotonic": time.monotonic(),
            "review_sha256": expected,
            "scope": "PRE_EXECUTION_REJECTION_NO_SESSION_OPENED",
        }
        no_symlink_ancestors(path.parent)
        root = path.parent / ("environment-rejection-" + str(uuid4()))
        root.mkdir(mode=0o700)
        # Receipt exists even if the subsequent Audit write fails.
        save_once(root / "failure.json", event)
        try:
            append_attempt_audit(root / "audit.sqlite3", event)
            proof = verify_attempt_audit(root / "audit.sqlite3", 1)
            save_once(root / "audit-proof.json", proof)
        except BaseException as audit_error:
            save_once(
                root / "audit-failure.json",
                {
                    "first_failure": event,
                    "audit_error": str(audit_error),
                    "status": "DRAIN_UNKNOWN",
                },
            )
            raise audit_error from error
        raise


def execute(path, expected, authorization):
    review, plan, content, grants = validate_for_execution(path, expected, authorization)
    s = review["scope"]
    if s.get("memory_policy_contract") is not None:
        if load(path.parent / "authorization.json") != authorization:
            raise ValueError("PAYLOAD_MEMORY_POLICY_HELPER_AUTHORIZATION_BINDING")
    if s.get("supervisor") is not None:
        from adaptive_agent_harness.runtime.rootfs_observer import identity, same_identity

        owner = path.parent / "supervision/owner.json"
        marker = load(owner)
        if (
            os.environ.get("AAH_PAYLOAD_SUPERVISOR") != str(owner)
            or marker["review_sha256"] != expected
            or not same_identity(identity(os.getppid()), marker["identity"])
        ):
            raise ValueError("PAYLOAD_SUPERVISOR_OWNER_REQUIRED")
    root = Path(s["execution_root"])
    if root.exists():
        raise FileExistsError("WHEEL_SESSION_NO_RESUME")
    guard = RootfsGuard(path.parent, s)
    guard.maximum = min(
        guard.maximum, (datetime.fromisoformat(s["expires_at"]) - datetime.now(UTC)).total_seconds()
    )
    if shutil.disk_usage(path.parent).free < s["storage_budget_bytes"]:
        raise ValueError("WHEEL_SESSION_DISK_RESERVATION_UNAVAILABLE")
    budget = process_budget(workers=3)
    with (
        preserve_preflight_failure(path, root, guard),
        protected_signals(guard),
        PrestartedRestore(path, s, guard.check, expected) as restorer,
    ):
        with PrestartedObserver(
            path,
            s,
            guard.check,
            expected,
            restorer.process.pid,
            preflight_baseline=guard.baseline,
            deadline=guard.started + guard.maximum,
        ) as observer:
            guard.external = observer
            limits = apply_limits(s["resources"])
            no_more_processes_or_network()
            guard.check()
            root.mkdir(mode=0o700)
            now = datetime.now(UTC)
            policy = WheelPayloadSessionPolicy(
                project_root=s["project_root"],
                session_id=s["session_id"],
                created_at=now,
                expires_at=min(
                    now + timedelta(seconds=1800), datetime.fromisoformat(s["expires_at"])
                ),
                review_sha256=expected,
                scope_sha256=content_hash(s),
                materialization_plan_sha256=plan["plan_sha256"],
                environment_sha256=plan["environment_sha256"],
            )
            for name, value in [
                ("session-policy.json", policy.model_dump(mode="json")),
                ("plan.json", plan),
                ("authorization.json", authorization),
                (
                    "process-preflight.json",
                    {
                        "budget": budget,
                        "parent_limits": limits,
                        "observer": observer.ready,
                        "restorer": restorer.ready,
                    },
                ),
            ]:
                save_once(root / name, value)
            authority = WheelPayloadAuthority(root / "authority.sqlite", policy, create=True)
            audit = PersistentAttemptAudit(
                root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy()
            )
            recovery = None
            resources = None
            try:
                if s.get("recovery") is not None:
                    from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

                    recovery = WheelPayloadRecovery(
                        root / "payload",
                        plan,
                        resume=(
                            load(path.parent / "resume-contract.json", s["resume_file_sha256"])
                            if s.get("resume_file_sha256")
                            else None
                        ),
                        checkpoint_every=s["recovery"]["checkpoint_every_files"],
                        resource_policy=s.get("resource_policy"),
                    )
                if s.get("resource_policy") is not None:
                    from adaptive_agent_harness.runtime.wheel_resources import (
                        PayloadResourceControl,
                        require_payload_supervisor,
                        resource_snapshot,
                    )

                    def resource_hard_check():
                        guard.check()
                        require_payload_supervisor(marker["identity"])

                    resources = PayloadResourceControl(
                        s["resource_policy"],
                        sample=lambda: resource_snapshot(guard),
                        hard_check=resource_hard_check,
                        deadline=guard.started + guard.maximum,
                        io_coverage=observer.require_coverage,
                    )
                result = invoke_wheel_payload_tool(
                    authority,
                    plan,
                    root / "payload",
                    grants["PAYLOAD_TOOL"],
                    content_contract=content,
                    content_approval=grants["CONTENT_TOOL"],
                    audit=audit,
                    check=guard.check,
                    recovery=recovery,
                    resource_control=resources,
                    memory_policy_contract=s.get("memory_policy_contract"),
                    memory_policy_approval=grants.get("MEMORY_POLICY_TOOL"),
                    on_failure=lambda: mark_payload_failure_finalizing(guard, observer),
                )
                from adaptive_agent_harness.porting.rootfs_io import operation

                io = (
                    recovery.diagnostics
                    if recovery and recovery.io_stream and not recovery.io_stream.closed
                    else None
                )
                with operation(io, "Storage Accounting"):
                    if (
                        sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
                        > s["storage_budget_bytes"]
                    ):
                        raise ValueError("WHEEL_SESSION_STORAGE_BUDGET")
                with operation(io, "Audit Commit"):
                    audit.finish_storage()
                names = [
                    "session-policy.json",
                    "plan.json",
                    "authorization.json",
                    "authority.sqlite",
                    "audit.sqlite3",
                    Path(result["receipt"]).name,
                ]
                with operation(io, "Checkpoint"):
                    save_once(
                        root / "stage-evidence.json",
                        {
                            "files": {n: sha(root / n) for n in names},
                            "tool_receipt": result["receipt"],
                        },
                    )
                with operation(io, "Independent Restore"):
                    observer.allow_restorer_exit()
                    restored = restorer.finish()
                    save_once(root / "independent-restore.json", restored)
                if resources is not None and resources.policy.independent_io_observation:
                    with operation(io, "Checkpoint"):
                        save_once(
                            root / "observer-shutdown.json",
                            {
                                "kind": "AFTER_INDEPENDENT_RESTORE_BEFORE_OBSERVER_SHUTDOWN",
                                "review_sha256": expected,
                                "restore_sha256": sha(root / "independent-restore.json"),
                                "monotonic": time.monotonic(),
                            },
                        )
                    # A closed Observer cannot attest new samples. The Supervisor
                    # now owns the finite shutdown/metadata handoff.
                    io.control = None
                    resources.io_state_sink = None
                with operation(io, "Observer Shutdown"):
                    observer_final = observer.finish()
                guard.last = observer.last
                guard.external = None
                guard.check(force=True)
                with operation(io, "Checkpoint"):
                    save_once(root / "observer-final.json", observer_final)
                    authority.complete(result["receipt_body_sha256"])
                    save_once(
                        root / "completion.json",
                        {
                            "status": "COMPLETE",
                            "tool_result": result,
                            "independent_restore": restored,
                            "ledger": authority.snapshot(),
                            "runtime_verified": False,
                            "queue_pending": 0,
                        },
                    )
                return load(root / "completion.json")
            except BaseException as error:
                # The first failure has already stopped placement. Preserve the
                # observer's signed journal before its context closes anonymous
                # temporary files; later SIGTERM must not interrupt this unwind.
                observer.writer_interrupted = True
                if not authority.snapshot()["halted"]:
                    authority._append(
                        {"kind": "HALT", "reason": "WHEEL_SESSION_PROTECTION_FAILURE"}
                    )
                if not (root / "failure.json").exists():
                    save_once(
                        root / "failure.json",
                        {
                            "status": "HALTED",
                            "type": type(error).__name__,
                            "reason": str(error),
                            "received_signals": getattr(guard, "termination_events", []),
                            "stop_ack": {
                                "kind": "PYTHON_UNWIND_ENTERED_NOT_PROCESS_EXIT",
                                "pid": os.getpid(),
                                "monotonic": time.monotonic(),
                            },
                            "last_checkpoint": recovery.last_checkpoint if recovery else None,
                            "first_materializer_error": recovery.first_error if recovery else None,
                            "last_completed_file": recovery.last_completed_file
                            if recovery
                            else None,
                            "partial_output_preserved": True,
                        },
                    )
                save_once(root / "failure-observer.json", observer.snapshot())
                save_once(root / "failure-resources.json", guard.snapshot())
                save_once(
                    root / "failure-restorer.json",
                    {
                        "pid": restorer.process.pid,
                        "returncode": restorer.process.poll(),
                        "stdout": os.pread(restorer.out.fileno(), 1024**2, 0).decode(
                            errors="replace"
                        ),
                        "stderr": os.pread(restorer.err.fileno(), 1024**2, 0).decode(
                            errors="replace"
                        ),
                    },
                )
                raise
            finally:
                try:
                    authority.close()
                    from adaptive_agent_harness.runtime.wheel_payload import (
                        finalize_payload_audit,
                        payload_audit_binding,
                    )

                    finalize_payload_audit(audit, root, payload_audit_binding(s, expected))
                    if resources is not None:
                        save_once(root / "resource-control.json", resources.snapshot())
                finally:
                    if recovery is not None:
                        recovery.close()
                if (root / "completion.json").exists():
                    final_names = [
                        "session-policy.json",
                        "plan.json",
                        "authorization.json",
                        "completion.json",
                        "authority.sqlite",
                        "audit.sqlite3",
                        Path(result["receipt"]).name,
                    ]
                    save_once(
                        root / "final-stage-evidence.json",
                        {
                            "files": {name: sha(root / name) for name in final_names},
                            "tool_receipt": result["receipt"],
                            "stage": "CLOSED_COMPLETE_CHECKPOINT",
                        },
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--authorization", type=Path)
    parser.add_argument("--observer", type=Path)
    parser.add_argument("--restore-wait", type=Path)
    parser.add_argument("--restore", type=Path)
    args = parser.parse_args()
    if args.observer:
        expected = os.environ["AAH_ROOTFS_REVIEW_SHA256"]
        review, _, _, _ = validate(args.observer, expected)
        if review["scope"].get("memory_policy_contract") is not None:
            review, _, _, _ = validate(
                args.observer, expected, load(args.observer.parent / "authorization.json")
            )
        no_more_processes_or_network()
        observer_worker(args.observer.parent, review["scope"], expected, apply_limits)
    elif args.restore_wait:
        restore_wait(args.restore_wait, os.environ["AAH_ROOTFS_REVIEW_SHA256"])
    elif args.restore:
        print(json.dumps(restore(args.restore)))
    elif args.review and args.sha256 and args.authorization:
        print(json.dumps(execute(args.review.absolute(), args.sha256, load(args.authorization))))
    else:
        parser.error("Exact review SHA and external authorization are required")
