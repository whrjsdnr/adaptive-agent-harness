"""Owned finite Docker trials, existing Managed adapter and local DEV_TEST authority."""

import hashlib
import json
import time
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.runtime.docker import RuntimeFailure


def validate_guest(report: dict, workers: int) -> None:
    """Fail closed on guest policy, fixed work, per-worker schema and CPU evidence."""
    from types import SimpleNamespace

    from adaptive_agent_harness.benchmark.personal import validate_parallel_observations

    required = {
        "nonroot",
        "no_capabilities",
        "no_new_privileges",
        "cpu_affinity",
        "cpu_quota",
        "memory_max",
        "swap_max",
        "pids_max",
        "readonly_root",
        "readonly_agent",
        "network_interfaces",
        "network_denied",
        "work_writable",
        "work_tmpfs",
        "work_size",
    }
    if set(report.get("probe", {})) != required or any(
        v is not True for v in report["probe"].values()
    ):
        raise ValueError("GUEST_POLICY_MISMATCH")
    if report.get("workers") != workers or report.get("agent_exit_code") != 0:
        raise ValueError("GUEST_AGENT_FAILED")
    expected = {
        "completed_hashes": 32000,
        "digest": "d8b2af1c85cdb4588e978aed5875e12cbfd20f68009823cf914b40cf41d8e4ce",
    }
    if report.get("stdout") != expected:
        raise ValueError("GUEST_RESULT_MISMATCH")
    rows = report["observations"]
    # Validate the canonical structural content; original byte hash is retained separately.
    plan = SimpleNamespace(parallelism=SimpleNamespace(workers=workers), cpu_affinity=(0, 1, 2, 3))
    validate_parallel_observations(json.dumps(rows).encode(), plan)
    for key in ("agent_wall_seconds", "cpu_seconds", "sampled_tree_peak_rss_swap_bytes"):
        import math

        if (
            type(report.get(key)) not in (int, float)
            or not math.isfinite(report[key])
            or report[key] <= 0
        ):
            raise ValueError("GUEST_METRIC_INVALID")


def write_new(path: Path, value: dict) -> None:
    import os

    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    no_symlink_ancestors(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def run_container(
    authority,
    adapter,
    review: dict,
    cleanup_review: dict,
    spec: ContainerHarnessSpecification,
    image: str,
    workers: int,
) -> dict:
    if review["mode"] not in ("run", "crash", "timeout", "oom", "oom-init", "ros2"):
        raise ValueError("DOCKER_TRIAL_MODE_UNSUPPORTED")
    environment = {"TMPDIR": "/work", "PYTHONDONTWRITEBYTECODE": "1"}
    if review["mode"] == "ros2":
        from adaptive_agent_harness.contracts.ros2 import ROS2RuntimeProfile
        from adaptive_agent_harness.porting.ros2 import (
            ros2_environment,
            validate_ros2_specification,
        )

        profile = ROS2RuntimeProfile.model_validate(review["ros2_profile"])
        validate_ros2_specification(spec, profile, review)
        if review.get("evidence_scope") not in ("MOCK", "LIVE"):
            raise ValueError("ROS2_EVIDENCE_SCOPE_REQUIRED")
        environment = ros2_environment(profile)
    if review["specification_sha256"] != content_hash(spec.model_dump(mode="json")):
        raise ValueError("DOCKER_TRIAL_SPECIFICATION_CHANGED")
    grant = authority.grant(review, IntegrationAction.EXECUTE)
    cleanup = authority.grant(cleanup_review, IntegrationAction.TERMINATE)
    grant.require(IntegrationAction.EXECUTE, content_hash(review))
    cleanup.require(IntegrationAction.TERMINATE, content_hash(cleanup_review))
    directory = authority.path(Path(review["output"]))
    directory.mkdir(mode=0o700)
    write_new(
        directory / "execution.marker",
        {"approval_id": str(grant.approval_id), "subject": grant.subject_sha256},
    )
    name = review["container_name"]
    if name != "aah-" + review["run_id"] or cleanup_review["container_name"] != name:
        raise ValueError("DOCKER_TRIAL_IDENTITY_INVALID")
    result = {
        "run_id": review["run_id"],
        "specification_sha256": review["specification_sha256"],
        "approval_id": str(grant.approval_id),
        "mode": review["mode"],
        "workers": workers,
        "status": "FAILED",
        "created": False,
        "started": False,
        "timeout": False,
        "cleanup_verified": False,
        "error": None,
        "guest": None,
    }
    started = None
    cleanup_deadline = None
    try:
        adapter.preflight()
        data = json.loads(adapter.command(["image", "inspect", image], cwd=directory).stdout)[0]
        if (
            data["Id"] != image
            or data.get("Config", {}).get("Volumes")
            or data.get("Config", {}).get("OnBuild")
        ):
            raise ValueError("DOCKER_TRIAL_IMAGE_CHANGED")
        result["container_id"] = adapter.create(name, image, spec, environment)
        result["created"] = True
        adapter.verify_policy(name, spec)
        started = time.monotonic()
        adapter.operation_deadline = started + 30
        adapter.start(name, 30, 65536)
        result["started"] = True
        try:
            adapter.wait(name, 30)
        except RuntimeFailure as exc:
            if exc.code != "COMMAND_TIMEOUT":
                raise
            result["timeout"] = True
            cleanup_deadline = time.monotonic() + 5
            adapter.operation_deadline = cleanup_deadline
            adapter.stop(name)
        terminal = adapter.inspect(name)
        state = terminal["State"]
        result["termination_confirmed"] = not state["Running"] and state["Status"] in (
            "exited",
            "dead",
        )
        if not result["termination_confirmed"]:
            raise ValueError("DOCKER_TRIAL_TERMINATION_UNKNOWN")
        result.update(
            exit_code=state["ExitCode"],
            oom_killed=state["OOMKilled"],
            container_started_at=state.get("StartedAt"),
            container_finished_at=state.get("FinishedAt"),
            start_to_terminal_seconds=time.monotonic() - started,
        )
        drain_deadline = cleanup_deadline or min(adapter.operation_deadline, time.monotonic() + 5)
        logs = adapter.finish_logs(name, 65536, drain_deadline)
        result["attach_eof_verified"] = True
        result["stdout_sha256"] = hashlib.sha256(logs.stdout).hexdigest()
        if logs.truncated:
            raise ValueError("DOCKER_TRIAL_OUTPUT_LIMIT")
        if review["mode"] == "ros2":
            from adaptive_agent_harness.benchmark.ros2 import validate_topic_report
            from adaptive_agent_harness.contracts.base import EvidenceKind

            if result["exit_code"] != 0 or result["timeout"] or result["oom_killed"]:
                raise ValueError("ROS2_RUNTIME_FAILED")
            metrics = validate_topic_report(
                logs.stdout,
                profile,
                evidence=EvidenceKind.MEASURED
                if review["evidence_scope"] == "LIVE"
                else EvidenceKind.SIMULATED,
            )
            result["ros2_metrics"] = metrics.model_dump(mode="json")
            if not metrics.topic_pass:
                raise ValueError("ROS2_TOPIC_BENCHMARK_FAILED")
        elif review["mode"] in ("run", "oom"):
            guest = json.loads(logs.stdout)
            result["guest"] = guest
            if review["mode"] == "run":
                if result["exit_code"] != 0 or result["timeout"] or result["oom_killed"]:
                    raise ValueError("DOCKER_TRIAL_EXIT_FAILED")
                validate_guest(guest, workers)
            else:
                validate_oom_guest(guest, result)
        elif review["mode"] == "oom-init":
            result["guest"] = json.loads(logs.stdout)
            if (
                result["exit_code"] != 137
                or result["oom_killed"] is not True
                or result["timeout"]
                or result["guest"].get("probe", {}).get("memory_max") is not True
                or result["guest"].get("probe", {}).get("swap_max") is not True
            ):
                raise ValueError("DOCKER_TRIAL_INIT_OOM_UNVERIFIED")
        elif review["mode"] == "crash" and result["exit_code"] != 7:
            raise ValueError("DOCKER_TRIAL_CRASH_UNVERIFIED")
        elif review["mode"] == "timeout" and not result["timeout"]:
            raise ValueError("DOCKER_TRIAL_TIMEOUT_UNVERIFIED")
        result["status"] = "PASS"
    except (OSError, ValueError, RuntimeFailure, KeyError, TypeError) as exc:
        result["error"] = exc.code if isinstance(exc, RuntimeFailure) else type(exc).__name__
    finally:
        adapter.operation_deadline = cleanup_deadline or time.monotonic() + 5
        # Never signal or delete a resource without exact owned name and label.
        try:
            found = adapter.command(
                ["ps", "-aq", "--filter", "name=^/" + name + "$"], cwd=directory
            ).stdout.strip()
            if found:
                data = adapter.inspect(name)
                if data.get("Config", {}).get("Labels", {}).get("org.adaptive-harness.run") != name:
                    raise ValueError("DOCKER_TRIAL_CLEANUP_OWNERSHIP_MISMATCH")
                if data["State"]["Running"]:
                    adapter.stop(name)
                adapter.remove(name)
            result["cleanup_verified"] = True
        except (OSError, ValueError, RuntimeFailure, KeyError):
            result["cleanup_verified"] = False
            result["status"] = "BLOCKED"
            result["error"] = "DOCKER_TRIAL_CLEANUP_FAILED"
    write_new(directory / "receipt.json", result)
    authority.record(grant, result)
    authority.record(
        cleanup, {"cleanup_verified": result["cleanup_verified"], "container_name": name}
    )
    return result


def validate_oom_guest(guest: dict, result: dict) -> None:
    """A killed allocation child and controller events prove bounded kernel OOM.

    Docker OOMKilled describes the container init; it can remain false when only
    a child is killed. Exit 137 alone never establishes an OOM.
    """
    events = guest.get("memory_events", {})
    if (
        result.get("timeout") is not False
        or result.get("exit_code") != 0
        or guest.get("agent_exit_code") != -9
        or type(events.get("oom")) is not int
        or type(events.get("oom_kill")) is not int
        or events["oom"] < 1
        or events["oom_kill"] < 1
        or guest.get("probe", {}).get("memory_max") is not True
        or guest.get("probe", {}).get("swap_max") is not True
    ):
        raise ValueError("DOCKER_TRIAL_OOM_UNVERIFIED")
