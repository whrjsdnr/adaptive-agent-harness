"""One approved crash/reattach/natural-exit trial. Never invoked by offline tests.

No retry; the only SIGKILL target is the child Manager created by this invocation.
No fabricated benchmark/Agent quality receipt after losing its original worker.
"""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    IntegrationAction,
    IntegrationApproval,
    OnboardedAgent,
    PlatformConfiguration,
)
from adaptive_agent_harness.contracts.runtime_recovery import execution_identity
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.execution_review import (
    accept_reviewed_request,
    execution_policy_binding,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import (
    JsonResultStore,
    check_output_child,
    create_private_output,
    private_output_root,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temporary, path)  # exclusive publication only after complete write
    temporary.unlink()


def validate(path, digest):
    if sha(path) != digest:
        raise ValueError("APPROVAL_HASH_MISMATCH")
    review = json.loads(Path(path).read_bytes())
    if review["implementation_sha256"] != implementation_hash():
        raise ValueError("IMPLEMENTATION_CHANGED")
    for item, expected in review["files"].items():
        if sha(item) != expected:
            raise ValueError("REVIEW_INPUT_CHANGED")
    record = OnboardedAgent.model_validate(review["registration"])
    ticket = IntegratedExecutionRequest.model_validate(review["ticket"])
    configuration = PlatformConfiguration.model_validate(review["configuration"])
    identity = execution_identity(ticket, record.host.host_id, configuration, record.specification)
    if identity.digest != review["runtime_identity_template_sha256"]:
        raise ValueError("RUNTIME_IDENTITY_CHANGED")
    boundary = review["output_initialization"]
    output = Path(review["output"])
    if (
        Path(boundary["root"]) != Path(path).absolute().parent
        or output != Path(boundary["root"]) / "execution-once"
        or Path(ticket.output_directory) != output / "runtime-results"
        or boundary["destination"] != str(output)
    ):
        raise ValueError("OUTPUT_SCOPE_MISMATCH")
    with private_output_root(Path(boundary["root"])) as (fd, verify):
        value = os.fstat(fd)
        if (value.st_dev, value.st_ino, value.st_uid) != (
            boundary["device"],
            boundary["inode"],
            boundary["uid"],
        ):
            raise ValueError("OUTPUT_ROOT_CHANGED")
        verify()
    if execution_policy_binding(configuration, record, ticket) != review["policy_binding"]:
        raise ValueError("POLICY_CHANGED")
    verify_onboarding(PortingManager(), record)
    ticket = accept_reviewed_request(
        ticket, review_sha256=digest, actor_reference=f"local-uid-{os.getuid()}"
    )
    return review, record, ticket, configuration


def worker(review, record, ticket, configuration, output):
    results = create_private_output(output, Path(ticket.output_directory))
    result_store = JsonResultStore(results)
    result_store.require_private_directory()
    with SQLiteHarnessStateStore(output / "state.sqlite") as store:
        store.load()  # Validate SQLite/schema/audit before any runtime submission.
        write(
            output / "initialization.json",
            {
                "result_directory": str(results),
                "result_directory_mode": "0700",
                "result_directory_uid": results.stat().st_uid,
                "result_store": "PRIVATE_VALIDATED",
                "sqlite_audit": "VALIDATED",
                "runtime_started": False,
            },
        )
        pool = sample_admission_pool(configuration.capacity, {})
        platform = IntegratedHarnessPlatform(store, configuration, availability=pool)
        platform.register(record)
        platform.submit(ticket)
        admitted = platform.dispatch_next(availability=pool, expected_run_id=ticket.context.run_id)
        if admitted is None or admitted.state != "RUNNING":
            raise ValueError("FIXTURE_NOT_RUNNING")
        row = platform.store.load().runs[0]
        write(
            output / "manager-ready.json",
            {
                "pid": os.getpid(),
                "run_id": str(ticket.context.run_id),
                "container_id": row.container_id,
                "image_id": row.image_id,
            },
        )
        # Parent kills only this Popen PID. No Agent restart or polling/cleanup here.
        time.sleep(90)
        raise ValueError("CRASH_HANDSHAKE_TIMEOUT")


def run(args):
    review, record, ticket, configuration = validate(args.review, args.approved_sha256)
    output = Path(review["output"])
    if args.worker:
        attempt = json.loads((output / "attempt.json").read_bytes())
        if attempt["pid"] != os.getppid() or attempt["approval_sha256"] != args.approved_sha256:
            raise ValueError("WORKER_PARENT_MISMATCH")
        write(output / "worker-attempt.json", {"pid": os.getpid()})
        worker(review, record, ticket, configuration, output)
        return
    started = time.monotonic()
    check_output_child(Path(review["output_initialization"]["root"]), output)
    create_private_output(Path(review["output_initialization"]["root"]), output)
    write(output / "attempt.json", {"approval_sha256": args.approved_sha256, "pid": os.getpid()})
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--review",
        str(Path(args.review).resolve()),
        "--approved-sha256",
        args.approved_sha256,
        "--worker",
    ]
    child = None
    outcome = {"verdict": "FAILED", "agent_quality": "UNKNOWN", "automatic_restart": False}
    try:
        with (
            (output / "manager-stdout.txt").open("xb") as stdout,
            (output / "manager-stderr.txt").open("xb") as stderr,
        ):
            child = subprocess.Popen(
                command,
                cwd=Path(__file__).resolve().parents[1],
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
            )
            deadline = started + 50
            while not (output / "manager-ready.json").exists():
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise ValueError("MANAGER_START_UNCONFIRMED")
                time.sleep(0.1)
            ready = json.loads((output / "manager-ready.json").read_bytes())
            if ready["pid"] != child.pid or ready["run_id"] != str(ticket.context.run_id):
                raise ValueError("MANAGER_IDENTITY_MISMATCH")
            child.send_signal(signal.SIGKILL)
            child.wait(timeout=5)
            if child.returncode != -signal.SIGKILL:
                raise ValueError("MANAGER_CRASH_UNCONFIRMED")
        with SQLiteHarnessStateStore(output / "state.sqlite") as store:
            platform = IntegratedHarnessPlatform.resume(store)
            grant = IntegrationApproval(
                action=IntegrationAction.RECONCILE,
                status="APPROVED",
                subject_sha256=ticket.subject_sha256,
                approved_by=f"local-uid-{os.getuid()}",
                expires_at=ticket.runtime_approval.expires_at,
                review_sha256=args.approved_sha256,
            )
            result = platform.recover_runtime(ticket.context.run_id, dry_run=False, approval=grant)
            write(output / "reattach.json", result.model_dump(mode="json"))
            if (
                result.decision != "REATTACHABLE"
                or platform.host.resource_snapshot().reserved_cpu_cores != 1
            ):
                raise ValueError("REATTACH_NOT_CONFIRMED")
            # Simulate another clean Manager disconnect while the SAME Agent continues.
            platform.close()
            platform = IntegratedHarnessPlatform.resume(store)
            for _ in range(20):
                if time.monotonic() - started > 100:
                    raise ValueError("TRIAL_TIME_BUDGET")
                result = platform.recover_runtime(ticket.context.run_id, dry_run=True)
                if result.decision == "TERMINATED_CONFIRMED":
                    break
                if result.decision != "REATTACHABLE":
                    raise ValueError("OBSERVATION_UNEXPECTED")
                time.sleep(2)
            if result.decision != "TERMINATED_CONFIRMED":
                raise ValueError("NATURAL_EXIT_UNCONFIRMED")
            result = platform.recover_runtime(ticket.context.run_id, dry_run=False, approval=grant)
            write(output / "termination.json", result.model_dump(mode="json"))
            if result.decision != "TERMINATED_CONFIRMED" or result.exit_code != 0:
                raise ValueError("TERMINATION_CHANGED")
            termination = next(
                a for a in ticket.approvals if a.action == IntegrationAction.TERMINATE
            )
            cleaned = platform.cleanup_recovered_runtime(
                ticket.context.run_id, approval=termination
            )
            state = store.load()
            if not cleaned or state.host.reservations:
                raise ValueError("CLEANUP_UNCONFIRMED")
            outcome.update(
                verdict="CONTAINER_VERIFIED",
                cleanup_confirmed=True,
                reservation_count=len(state.host.reservations),
                journal=[e.model_dump(mode="json") for e in state.runs[0].recovery.journal],
                audit_count=len(state.reports.audit),
            )
            platform.close()
        validate(args.review, args.approved_sha256)
    except Exception as error:
        outcome["error_type"] = type(error).__name__
        outcome["cleanup"] = "UNKNOWN_REQUIRES_EXPLICIT_RECONCILIATION"
        # No blind stop/rm on failure. Finite Agent exits naturally; preserve its
        # container and reservation for identity-verified operator reconciliation.
        raise
    finally:
        if child is not None and child.poll() is None:
            # Only this explicitly authorized Manager child, never unrelated processes.
            child.send_signal(signal.SIGKILL)
            child.wait(timeout=5)
        outcome["elapsed_seconds"] = time.monotonic() - started
        write(output / "outcome.json", outcome)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--review", required=True)
    parser.add_argument("--approved-sha256", required=True)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    run(parser.parse_args())
