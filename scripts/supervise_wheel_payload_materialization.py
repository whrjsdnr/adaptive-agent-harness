"""One exact approved child. No retry, approval minting, package import or network."""

import argparse
import json
import math
import os
import signal
import time
from pathlib import Path

from scripts.run_arm64_materialization import RootfsGuard, apply_limits, process_budget
from scripts.run_wheel_payload_materialization import (
    load,
    no_more_processes_or_network,
    protected_signals,
    sha,
    validate_for_execution,
)

from adaptive_agent_harness.porting.vision_standalone_review import save_once
from adaptive_agent_harness.runtime.buildx_session import observe_owned_process
from adaptive_agent_harness.runtime.child_measurement import MeasuredChild
from adaptive_agent_harness.runtime.rootfs_observer import (
    SupervisorObserverView,
    identity,
    process_diagnostics,
    same_identity,
    storage_diagnostics,
)
from adaptive_agent_harness.runtime.vision_standalone import (
    WheelPayloadAuthority,
    WheelPayloadSessionPolicy,
)

SUPERVISOR_CONTRACT = {
    "protocol": "ONE_APPROVED_PAYLOAD_CHILD_V1",
    "maximum_children": 1,
    "maximum_process_roles": 4,
    "automatic_retries": False,
    "unknown_termination_retry": False,
    "cleanup_seconds": 5,
    "measurement": "WAIT4_CHILD_LIFETIME_NOT_AGGREGATE_TREE",
    "sampled_tree_rss_limit_bytes": 3 * 1024**3,
    "aggregate_cgroup_hard_limit": False,
    "observer_evidence": "PERSISTENT_CHAIN_INDEPENDENT_SUPERVISOR_READER_V1",
    "kernel_wait": "EXISTING_IO_DEADLINE_REQUIRES_CONTINUOUS_OBSERVER_COVERAGE",
    "failure_receipt": "SUPERVISOR_POST_EXIT_NO_RESERVATION_SETTLEMENT",
}


def require_observer_liveness(root, preflight, expected_review, now, maximum_final_seconds):
    """No Worker I/O lease can conceal Observer loss; final handoff is finite."""
    shutdown = root / "observer-shutdown.json"
    if shutdown.exists():
        marker = load(shutdown)
        stamp = marker["monotonic"]
        restored = load(root / "independent-restore.json")
        if (
            marker["review_sha256"] != expected_review
            or marker["kind"] != "AFTER_INDEPENDENT_RESTORE_BEFORE_OBSERVER_SHUTDOWN"
            or not math.isfinite(stamp)
            or not 0 <= now - stamp <= maximum_final_seconds
            or marker["restore_sha256"] != sha(root / "independent-restore.json")
            or restored.get("separate_process") is not True
            or restored.get("result", {}).get("verified") is not True
            or restored.get("cleanup", {}).get("cleanup_verified") is not True
        ):
            raise ValueError("PAYLOAD_OBSERVER_SHUTDOWN_BINDING_OR_DEADLINE")
        return True
    expected = preflight["observer"]["identity"]
    try:
        observed = identity(expected["pid"], include_io=False)
    except (FileNotFoundError, ProcessLookupError) as error:
        raise ValueError("ROOTFS_OBSERVER_EXIT") from error
    if not same_identity(observed, expected) or observed["state"] in {"Z", "T", "t", "X", "x"}:
        raise ValueError("ROOTFS_OBSERVER_EXIT_OR_IDENTITY")
    return False


def cleanup_owned_helpers(roles):
    cleanup = []
    # Helpers are in their own groups. Signal only attested, still matching
    # identities via pidfd; never a global UID/process-name sweep.
    for target in roles:
        try:
            current = identity(target["pid"], include_io=False)
        except FileNotFoundError:
            cleanup.append({"pid": target["pid"], "present": False})
            continue
        if not same_identity(current, target):
            cleanup.append({"pid": target["pid"], "present": False, "pid_reused": True})
            continue
        try:
            fd = os.pidfd_open(target["pid"])
        except ProcessLookupError:
            cleanup.append({"pid": target["pid"], "present": False, "exit_race": True})
            continue
        try:
            try:
                current = identity(target["pid"], include_io=False)
            except FileNotFoundError:
                cleanup.append({"pid": target["pid"], "present": False, "exit_race": True})
                continue
            if not same_identity(current, target):
                cleanup.append({"pid": target["pid"], "present": False, "pid_reused": True})
                continue
            try:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            except ProcessLookupError:
                cleanup.append({"pid": target["pid"], "present": False, "exit_race": True})
                continue
            deadline = time.monotonic() + 5
            term_deadline = deadline - 2.5
            while Path(f"/proc/{target['pid']}").exists() and time.monotonic() < term_deadline:
                time.sleep(0.05)
            present = Path(f"/proc/{target['pid']}").exists()
            if present:
                try:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                except ProcessLookupError:
                    present = False
                while Path(f"/proc/{target['pid']}").exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                present = Path(f"/proc/{target['pid']}").exists()
            cleanup.append({"pid": target["pid"], "present": present})
        finally:
            os.close(fd)
    return cleanup


def supervise(path, expected, authorization):
    path = path.absolute()
    review, plan, _, _ = validate_for_execution(path, expected, authorization)
    scope = review["scope"]
    if scope.get("supervisor") != SUPERVISOR_CONTRACT:
        raise ValueError("PAYLOAD_SUPERVISOR_EXACT_REVIEW_REQUIRED")
    root = path.parent / "supervision"
    if Path(scope["execution_root"]).exists() or root.exists():
        raise FileExistsError("PAYLOAD_SUPERVISOR_NO_RESUME")
    # The supervisor is already included in UID/cgroup current usage. Bootstrap
    # reserves the three additional worker/restorer/observer roles.
    bootstrap_budget = process_budget(workers=3)
    guard = RootfsGuard(path.parent, scope)
    root.mkdir(mode=0o700)
    me = identity(os.getpid())
    marker = {"review_sha256": expected, "identity": me, "monotonic": time.monotonic()}
    save_once(root / "owner.json", marker)
    save_once(root / "storage-preflight.json", storage_diagnostics(path.parent))
    argv = [
        review["scope"]["tool_python"]["path"],
        "-m",
        "scripts.run_wheel_payload_materialization",
        "--review",
        str(path),
        "--sha256",
        expected,
        "--authorization",
        str(path.parent / "authorization.json"),
    ]
    # sys.executable and its resolved identity differ for a venv; use the exact
    # interpreter spelling already pinned in the child/restorer command.
    argv[0] = scope["restore_command"][0]
    stdout = (root / "worker.stdout").open("xb")
    stderr = (root / "worker.stderr").open("xb")
    child = None
    roles = []
    memory_samples = []
    last_memory_sample = 0.0
    io_watch = None
    observer_view = None
    lifecycle = []
    diagnostics = []
    lifecycle_file = (root / "supervisor-events.jsonl").open("xb", buffering=0)
    from adaptive_agent_harness.porting.rootfs_io import RootfsIO

    lifecycle_writer = RootfsIO(lifecycle_file.fileno(), seed=expected)
    failure_recorded = False
    supervisor_error = None
    first_observation_error = None

    def transition(state, **details):
        if not lifecycle or lifecycle[-1]["state"] != state:
            lifecycle.append({"state": state, "monotonic": time.monotonic(), **details})
            lifecycle_writer.emit({"kind": "STATE", **lifecycle[-1]})

    transition("RUNNING")
    if scope.get("resource_policy", {}).get("independent_io_observation"):
        from adaptive_agent_harness.contracts.base import content_hash
        from adaptive_agent_harness.porting.rootfs_io import PayloadIOWatch

        io_watch = PayloadIOWatch(
            Path(scope["execution_root"]) / "payload-checkpoints/io-events.jsonl",
            content_hash(scope["recovery"]),
            maximum_io_seconds=scope["resource_policy"]["maximum_io_seconds"],
            maximum_pause_seconds=scope["resource_policy"]["maximum_pause_seconds"],
        )
    protection = protected_signals(guard)
    protection.__enter__()
    try:
        if scope.get("resource_policy") is not None:
            from adaptive_agent_harness.runtime.wheel_resources import (
                PayloadResourceControl,
                resource_snapshot,
            )

            readiness = PayloadResourceControl(
                scope["resource_policy"],
                sample=lambda: resource_snapshot(guard),
                hard_check=lambda: guard.check(force=True),
                deadline=guard.started + guard.maximum,
            )
            try:
                readiness.preflight()
            finally:
                save_once(root / "resource-preflight.json", readiness.snapshot())
        child = MeasuredChild(
            argv,
            cwd=scope["project_root"],
            env={**os.environ, "AAH_PAYLOAD_SUPERVISOR": str(root / "owner.json")},
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        save_once(root / "child.json", {"pid": child.pid, "argv": argv, "owner": me})
        limits = apply_limits(scope["resources"])
        no_more_processes_or_network()

        def observe():
            nonlocal last_memory_sample, observer_view
            try:
                guard.check()
            except BaseException as error:
                transition("TERMINATING", reason=str(error))
                raise
            finalizing = False
            try:
                children = Path(f"/proc/{child.pid}/task/{child.pid}/children").read_text().split()
            except FileNotFoundError:
                children = []
            for pid in children:
                try:
                    target = identity(int(pid), include_io=False)
                except FileNotFoundError:
                    continue
                if target["ppid"] == child.pid and target["uid"] == os.getuid():
                    if not any(same_identity(target, old) for old in roles):
                        roles.append(target)
            preflight = Path(scope["execution_root"]) / "process-preflight.json"
            if preflight.exists():
                p = load(preflight)
                if io_watch is not None:
                    finalizing = require_observer_liveness(
                        Path(scope["execution_root"]),
                        p,
                        expected,
                        time.monotonic(),
                        scope["resource_policy"]["maximum_io_seconds"],
                    )
                    if observer_view is None:
                        observer_view = SupervisorObserverView(root, expected, p["observer"])
                    if finalizing:
                        observer_view.closing = True
                    else:
                        try:
                            observer_view.check()
                        except BaseException as error:
                            transition("OBSERVATION_DELAY", reason=str(error))
                            transition("TERMINATING", reason=str(error))
                            raise
                for target in [p["observer"]["identity"], p["observer"]["restorer"]]:
                    if not any(same_identity(target, old) for old in roles):
                        roles.append(target)
            if io_watch is not None:
                try:
                    io_watch.check(
                        time.monotonic(),
                        identity(child.pid, include_io=False),
                        finalizing=finalizing,
                        coverage=observer_view.require_coverage
                        if observer_view and not finalizing
                        else None,
                    )
                except BaseException as error:
                    transition(io_watch.state, reason=str(error))
                    transition("TERMINATING", reason=str(error))
                    raise
                transition({"IO_IN_PROGRESS": "RUNNING"}.get(io_watch.state, io_watch.state))
            now = time.monotonic()
            if now - last_memory_sample >= 0.5:
                total = 0
                measured = []
                for target in [me, {"pid": child.pid}, *roles]:
                    try:
                        data = identity(target["pid"], include_io=False)
                    except FileNotFoundError:
                        continue
                    if "starttime" in target and not same_identity(data, target):
                        continue
                    total += int(data["rss"].split()[0]) * 1024 if data["rss"] else 0
                    measured.append(data)
                memory_samples.append(
                    {"monotonic": now, "known_role_rss_bytes": total, "roles": measured}
                )
                row = {"monotonic": now, "roles": []}
                for target in measured:
                    try:
                        row["roles"].append(process_diagnostics(target))
                    except (OSError, ValueError) as error:
                        row["roles"].append({"pid": target["pid"], "error": str(error)})
                try:
                    row["host_io_psi"] = Path("/proc/pressure/io").read_text()
                except OSError as error:
                    row["host_io_psi"] = None
                    row["host_io_psi_error"] = type(error).__name__
                diagnostics.append(row)
                if len(memory_samples) > 4000 or total > 3 * 1024**3:
                    raise ValueError("PAYLOAD_PROCESS_TREE_RSS_LIMIT")
                last_memory_sample = now

        def observed_check():
            nonlocal first_observation_error
            try:
                observe()
            except BaseException as error:
                if first_observation_error is None:
                    first_observation_error = {
                        "type": type(error).__name__,
                        "reason": str(error),
                        "monotonic": time.monotonic(),
                    }
                raise

        result = observe_owned_process(
            child,
            deadline=guard.started + guard.maximum,
            cleanup_seconds=5,
            observe=observed_check,
        )
        cleanup = cleanup_owned_helpers(roles)
        success = (
            child.returncode == 0
            and result["first_failure"] is None
            and result["cleanup_verified"]
            and not any(x["present"] for x in cleanup)
            and (Path(scope["execution_root"]) / "completion.json").exists()
        )
        if success:
            completion = load(Path(scope["execution_root"]) / "completion.json")
            success = (
                completion["status"] == "COMPLETE"
                and completion["queue_pending"] == 0
                and completion["runtime_verified"] is False
                and completion["independent_restore"]["result"]["verified"] is True
            )
            if observer_view is not None:
                observer_view.closing = require_observer_liveness(
                    Path(scope["execution_root"]),
                    load(Path(scope["execution_root"]) / "process-preflight.json"),
                    expected,
                    time.monotonic(),
                    scope["resource_policy"]["maximum_io_seconds"],
                )
                observer_view.consume()
                success = success and observer_view.final_seen and not observer_view.buffer
        checkpoint_evidence = None
        checkpoint_error = None
        checkpoint_dir = Path(scope["execution_root"]) / "payload-checkpoints"
        if checkpoint_dir.exists():
            from adaptive_agent_harness.porting.wheel_checkpoint import verify_payload_checkpoints

            try:
                checkpoint_evidence = verify_payload_checkpoints(
                    checkpoint_dir, plan, expected_binding=scope.get("recovery")
                )
            except Exception as error:
                checkpoint_error = str(error)
                success = False
        worker_failure_path = Path(scope["execution_root"]) / "failure.json"
        worker_failure = load(worker_failure_path) if worker_failure_path.exists() else None
        primary_failure = result.get("first_failure")
        if (
            worker_failure
            and primary_failure
            and primary_failure.get("reason") == "OWNED_PROCESS_EXIT_FAILED"
        ):
            # A generic nonzero-exit observation must not hide the Worker error
            # recorded before that exit. Preserve both sources separately.
            primary_failure = worker_failure.get("first_materializer_error") or {
                "type": worker_failure.get("type"),
                "reason": worker_failure.get("reason"),
                "source": "WORKER_FAILURE_REPORTED_BEFORE_NONZERO_EXIT",
            }
        evidence = {
            "supervisor_observed_failure_monotonic": first_observation_error["monotonic"]
            if first_observation_error
            else None,
            "supervisor_observed_error": first_observation_error,
            "independent_observer": observer_view.snapshot() if observer_view else None,
            "io_observation": io_watch.snapshot() if io_watch else None,
            "review_sha256": expected,
            "child_pid": child.pid,
            "child_returncode": child.returncode,
            "kernel_termination_signal": (
                -child.returncode if child.returncode is not None and child.returncode < 0 else None
            ),
            "signal_sender": "UNKNOWN_WITHOUT_KERNEL_SIGINFO",
            "measurement": child.measurement,
            "supervisor_limits": limits,
            "bootstrap_budget": bootstrap_budget,
            "supervisor_observations": guard.snapshot(),
            "process_cleanup": result,
            "helper_cleanup": cleanup,
            "completed": success,
            "automatic_retry": False,
            "received_supervisor_signals": getattr(guard, "termination_events", []),
            "helper_inventory_observed": bool(roles),
            "checkpoint": checkpoint_evidence,
            "checkpoint_error": checkpoint_error,
            "worker_reported_failure": worker_failure,
            "first_failure": primary_failure
            or worker_failure
            or (
                {"reason": "CHECKPOINT_VALIDATION_FAILED", "detail": checkpoint_error}
                if checkpoint_error
                else None
            )
            or (
                {"reason": "HELPER_CLEANUP_FAILED"}
                if any(row["present"] for row in cleanup)
                else None
            ),
            "worker_stop_ack": worker_failure.get("stop_ack") if worker_failure else None,
            "worker_received_signals": worker_failure.get("received_signals")
            if worker_failure
            else None,
            "sampled_tree_memory": memory_samples,
            "process_diagnostics": diagnostics,
        }
        execution = Path(scope["execution_root"])
        if not success and (execution / "authority.sqlite").exists():
            policy = WheelPayloadSessionPolicy.model_validate(
                load(execution / "session-policy.json")
            )
            authority = WheelPayloadAuthority(execution / "authority.sqlite", policy, create=False)
            try:
                state = authority.snapshot()
                if not state["halted"]:
                    authority._append({"kind": "HALT", "reason": "SUPERVISOR_UNSUCCESSFUL_CHILD"})
            finally:
                authority.close()
        if not success:
            transition("TERMINATING", reason=result.get("first_failure"))
            transition("HALTED")
            from adaptive_agent_harness.runtime.wheel_payload import collect_payload_failure

            try:
                evidence["failure_receipt"] = collect_payload_failure(
                    execution, scope, evidence, root / "failure-collection"
                )
            except Exception as error:
                evidence["failure_receipt_error"] = {
                    "type": type(error).__name__,
                    "reason": str(error),
                }
        evidence["supervisor_lifecycle"] = lifecycle
        save_once(root / "exit-evidence.json", evidence)
        failure_recorded = not success
        return evidence
    except BaseException as error:
        supervisor_error = {"type": type(error).__name__, "reason": str(error)}
        save_once(
            root / "supervisor-failure.json",
            {
                "type": type(error).__name__,
                "reason": str(error),
                "received_signals": getattr(guard, "termination_events", []),
                "automatic_retry": False,
                "child_returncode": child.poll() if child is not None else None,
            },
        )
        raise
    finally:
        guard.payload_failure_finalizing = True
        fallback_cleanup = None
        if child is not None and child.poll() is None:
            fallback_cleanup = observe_owned_process(
                child, deadline=time.monotonic(), cleanup_seconds=5, observe=lambda: None
            )
        if observer_view is not None:
            observer_view.close()
        if supervisor_error is not None and not failure_recorded:
            transition("HALTED", reason=supervisor_error)
            from adaptive_agent_harness.runtime.wheel_payload import collect_payload_failure

            cleanup_errors = []
            try:
                helpers = cleanup_owned_helpers(roles)
            except Exception as error:
                helpers = [
                    {"pid": role["pid"], "present": True, "error": str(error)} for role in roles
                ]
                cleanup_errors.append({"stage": "HELPER_CLEANUP", "reason": str(error)})
            fallback = {
                "review_sha256": expected,
                "child_returncode": child.returncode if child is not None else None,
                "kernel_termination_signal": -child.returncode
                if child is not None and child.returncode is not None and child.returncode < 0
                else None,
                "process_cleanup": {
                    **(fallback_cleanup or {}),
                    "first_failure": supervisor_error,
                    "cleanup_verified": (
                        fallback_cleanup["cleanup_verified"]
                        if fallback_cleanup
                        else child is None or child.poll() is not None
                    )
                    and not any(row["present"] for row in helpers),
                },
                "helper_cleanup": helpers,
                "checkpoint": None,
            }
            execution = Path(scope["execution_root"])
            if (execution / "authority.sqlite").exists():
                try:
                    authority = WheelPayloadAuthority(
                        execution / "authority.sqlite",
                        WheelPayloadSessionPolicy.model_validate(
                            load(execution / "session-policy.json")
                        ),
                        create=False,
                    )
                    try:
                        if not authority.snapshot()["halted"]:
                            authority._append({"kind": "HALT", "reason": "SUPERVISOR_EXCEPTION"})
                    finally:
                        authority.close()
                except Exception as error:
                    cleanup_errors.append({"stage": "LEDGER_HALT", "reason": str(error)})
            directory = execution / "payload-checkpoints"
            if directory.exists():
                try:
                    from adaptive_agent_harness.porting.wheel_checkpoint import (
                        verify_payload_checkpoints,
                    )

                    fallback["checkpoint"] = verify_payload_checkpoints(
                        directory, plan, expected_binding=scope.get("recovery")
                    )
                except Exception as error:
                    cleanup_errors.append({"stage": "CHECKPOINT", "reason": str(error)})
            fallback["secondary_errors"] = cleanup_errors
            try:
                collect_payload_failure(
                    Path(scope["execution_root"]), scope, fallback, root / "failure-collection"
                )
                save_once(root / "fallback-exit-evidence.json", fallback)
            except Exception as error:
                if not (root / "receipt-collection-failure.json").exists():
                    save_once(
                        root / "receipt-collection-failure.json",
                        {"first_failure": supervisor_error, "receipt_error": str(error)},
                    )
        lifecycle_file.close()
        stdout.close()
        stderr.close()
        protection.__exit__(None, None, None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--authorization", required=True, type=Path)
    args = parser.parse_args()
    result = supervise(args.review, args.sha256, load(args.authorization))
    print(json.dumps(result))
    raise SystemExit(0 if result["completed"] else 1)
