"""Exact-approved local RootFS construction over existing Authority/Audit/materializer.

No Docker, network transport, package installer, emulator or guest entrypoint.
Resource limits apply only to this helper and its archive-reader children.
"""

import argparse
import json
import os
import resource
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.prepare_arm64_final_lock import bind_file
from scripts.prepare_arm64_runtime import load_json
from scripts.vision_dependency_metadata import sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.wheel_policy import CredentialContentApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_materialization import (
    guest_layer_subject,
    validate_materialization_plan,
    verify_guest_layer,
    verify_materialized_tree,
)
from adaptive_agent_harness.porting.rootfs_io import RootfsIO, TimedAudit, operation
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.porting.vision_standalone_review import save_once
from adaptive_agent_harness.runtime.arm64_archive_sources import Arm64ArchiveSources
from adaptive_agent_harness.runtime.arm64_rootfs_tool import invoke_rootfs_tool
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.buildx_session import (
    observe_owned_process,
    process_group_members,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.rootfs_observer import (
    OBSERVER_CONTRACT,
    PrestartedObserver,
    observer_worker,
)
from adaptive_agent_harness.runtime.vision_standalone import (
    Arm64MaterializationAuthority,
    Arm64MaterializationSessionPolicy,
)

PROTOCOL = "ARM64_LOCAL_ROOTFS_MATERIALIZATION_V1"


def script_inventory():
    """Pin helper imports outside the src implementation fingerprint as well."""
    return {str(p.absolute()): sha(p) for p in sorted(Path("scripts").rglob("*.py"))}


def grant_subjects(scope, plan, *, check=lambda: None):
    return [
        ("SESSION_OPEN", observed_preflight(check, content_hash, scope)),
        ("INVOKE_TOOL", observed_preflight(check, content_hash, plan)),
        (
            "INVOKE_TOOL",
            observed_preflight(
                check,
                guest_layer_subject,
                plan,
                Path(plan["destination"]).parent / "rootfs-layer.tar",
            ),
        ),
        ("INVOKE_TOOL", observed_preflight(check, content_hash, scope["static_trust"])),
        ("TERMINATE_AGENT", observed_preflight(check, content_hash, scope)),
    ]


def observed_preflight(check, function, *args, **kwargs):
    """Observe real elapsed time around preflight work; never reset its clock."""
    check()
    result = function(*args, **kwargs)
    check()
    return result


def validate(path: Path, expected_sha: str, authorization: dict, *, check=lambda: None):
    path = path.absolute()
    no_symlink_ancestors(path)
    review = observed_preflight(check, load_json, path, expected_sha)
    s = review["scope"]
    independent = "independent_observer" in s
    if independent and (
        s["independent_observer"] != OBSERVER_CONTRACT
        or s.get("observer_command")
        != [
            str(Path(sys.executable).absolute()),
            "-m",
            "scripts.run_arm64_materialization",
            s["execution_root"],
            "--observe-host",
            "--review",
            str(path),
        ]
        or content_hash(s["observer_command"]) != s.get("observer_command_sha256")
    ):
        raise ValueError("ROOTFS_OBSERVER_REVIEW_SCOPE")
    if (
        review["status"] != "REQUESTED"
        or observed_preflight(check, content_hash, s) != review["scope_sha256"]
        or Path(s["project_root"]) != Path.cwd()
        or not path.is_relative_to(Path.cwd() / "artifacts")
        or s["protocol"] != PROTOCOL
        or s["implementation_sha256"] != observed_preflight(check, implementation_hash)
        or s["script_inventory_sha256"]
        != observed_preflight(check, content_hash, observed_preflight(check, script_inventory))
        or datetime.now(UTC) + timedelta(seconds=1800) > datetime.fromisoformat(s["expires_at"])
        or s["maximum_attempts"] != 1
        or s["maximum_seconds"] != 1800
        or s["archive_backend"] != "IN_PROCESS_DEB_XZ_GZIP_TAR"
        or s["restore_strategy"] != "PRESTART_LIMIT_ACK_THEN_WAIT_FOR_STAGE"
        or s["maximum_owned_worker_processes"] != (3 if independent else 2)
        or s["post_limit_child_creation"] is not False
        or any(
            s[k] != 0
            for k in [
                "downloads",
                "network_requests",
                "Docker_runs",
                "QEMU_runs",
                "Agent_runs",
                "package_installations",
                "image_imports",
            ]
        )
        or s["network"] != "none"
        or s["execution_root"] != str(path.parent / "execution")
        or s["command"]
        != [
            str(Path(sys.executable).absolute()),
            "-m",
            "scripts.run_arm64_materialization",
            str(path),
            "--authorization",
            str(path.parent / "authorization.json"),
        ]
        or content_hash(s["command"]) != s["command_sha256"]
        or s["restore_command"]
        != [
            str(Path(sys.executable).absolute()),
            "-m",
            "scripts.run_arm64_materialization",
            s["execution_root"],
            "--await-stage",
            "--review",
            str(path),
        ]
        or content_hash(s["restore_command"]) != s["restore_command_sha256"]
    ):
        raise ValueError("ROOTFS_REVIEW_SCOPE")
    plan = observed_preflight(check, load_json, path.parent / "materialization-plan.json")
    validate_materialization_plan(plan, check=check)
    if (
        observed_preflight(check, content_hash, plan) != s["plan_sha256"]
        or plan["implementation_sha256"] != s["implementation_sha256"]
        or Path(plan["destination"]) != Path(s["execution_root"]) / "rootfs"
        or observed_preflight(check, content_hash, plan["entries"]) != s["staging_manifest_sha256"]
        or observed_preflight(check, content_hash, plan["guest_entries"])
        != s["guest_manifest_sha256"]
        or len(plan["entries"]) != s["expected_entries"]
        or (plan["host_uid"], plan["host_gid"]) != (os.getuid(), os.getgid())
        or s["resources"]
        != {
            "cpu_affinity": s["resources"]["cpu_affinity"],
            "address_space_bytes": 3 * 1024**3,
            "real_uid_task_limit": 128,
            "storage_bytes": 2 * 1024**3,
            "cpu_seconds": 1800,
        }
        or len(s["resources"]["cpu_affinity"]) != 2
        or len(set(s["resources"]["cpu_affinity"])) != 2
        or not set(s["resources"]["cpu_affinity"]).issubset(os.sched_getaffinity(0))
    ):
        raise ValueError("ROOTFS_PLAN_RESOURCE_SCOPE")
    grants = [IntegrationApproval.model_validate(g) for g in authorization["grants"]]
    subjects = grant_subjects(s, plan, check=check)
    if len(grants) != len(subjects) or len({g.approval_id for g in grants}) != len(grants):
        raise ValueError("ROOTFS_EXACT_GRANTS_REQUIRED")
    selected = {}
    for action, subject in subjects:
        matches = [g for g in grants if g.action.value == action and g.subject_sha256 == subject]
        if (
            len(matches) != 1
            or matches[0].review_sha256 != expected_sha
            or matches[0].expires_at > datetime.fromisoformat(s["expires_at"])
        ):
            raise ValueError("ROOTFS_GRANT_BINDING")
        matches[0].require(IntegrationAction(action), subject)
        selected[(action, subject)] = matches[0]
    credential = CredentialContentApproval.model_validate(authorization["credential_approval"])
    if credential.environment_sha256 != s[
        "environment_sha256"
    ] or credential.expires_at > datetime.fromisoformat(s["expires_at"]):
        raise ValueError("ROOTFS_CREDENTIAL_ENVIRONMENT")
    if (
        s["static_trust"]["purpose"] != "LOCAL_INERT_PLACEMENT_ONLY_NO_LOADING"
        or s["static_trust"]["freshness"] != "UNKNOWN"
    ):
        raise ValueError("ROOTFS_STATIC_TRUST_SCOPE")
    pins = {}
    for name, digest in s["input_sha256"].items():
        check()
        bind_file(Path(name), digest, pins)
    for name, digest in review["component_sha256"].items():
        check()
        bind_file(path.parent / name, digest, pins)
    for name, digest in s["execution_file_sha256"].items():
        check()
        if sha(Path(name)) != digest:
            raise ValueError("ROOTFS_EXECUTION_FILE_CHANGED")
    pending = load_json(path.parent / "pydantic-content-review.pending.json")
    from adaptive_agent_harness.runtime.arm64_rootfs_tool import PydanticRootfsContentGate

    gate = PydanticRootfsContentGate(
        plan,
        s["environment_sha256"],
        pending,
        approval=credential,
        check=check,
        read_archive=Arm64ArchiveSources(
            plan["archive_pins"], check=check, deb_backend="in_process"
        ),
    )
    gate(gate.target, plan["sources"][gate.target])
    return review, plan, selected, credential


def apply_limits(config):
    """Own process only; explicitly not aggregate cgroup RAM/PID/CPU quota."""
    os.sched_setaffinity(0, config["cpu_affinity"])
    for key, value in [
        (resource.RLIMIT_AS, config["address_space_bytes"]),
        (resource.RLIMIT_NPROC, config["real_uid_task_limit"]),
        (resource.RLIMIT_CPU, config["cpu_seconds"]),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, config["storage_bytes"]),
    ]:
        resource.setrlimit(key, (value, value))
        if resource.getrlimit(key) != (value, value):
            raise ValueError("ROOTFS_LOCAL_LIMIT_UNVERIFIED")
    if os.sched_getaffinity(0) != set(config["cpu_affinity"]):
        raise ValueError("ROOTFS_LOCAL_AFFINITY_UNVERIFIED")
    if os.getpgrp() != os.getpid():
        os.setpgid(0, 0)
    return {
        "mode": "HELPER_AFFINITY_RLIMIT_NOT_CGROUP_QUOTAS",
        "observed": config,
        "group": os.getpgrp(),
    }


class RootfsGuard:
    def __init__(self, root: Path, scope: dict):
        self.sampler = LinuxBuildHostSampler((root,), observe_oom=True)
        # Literal policy fields validate every fixed threshold. Contract.created_at
        # belongs to the reviewed record and must not equal a newly generated time.
        self.policy = BridgeDirectABIWatchdogPolicy.model_validate(scope["host_policy"])
        self.guard = BuildPressureGuard(self.policy)
        if scope.get("resource_policy") is not None:
            from adaptive_agent_harness.runtime.payload_pressure_policy import (
                pressure_guard_for_scope,
            )

            self.guard = pressure_guard_for_scope(self.policy, scope)
        self.baseline = self.sampler.sample()
        self.started = self.last = time.monotonic()
        self.samples = 0
        self.records = []
        self.maximum = scope["maximum_seconds"]
        self.external = None
        self.check(force=True)

    def check(self, force=False):
        now = time.monotonic()
        if now - self.started >= self.maximum:
            raise TimeoutError("ROOTFS_TIME_BUDGET")
        if self.external is not None:
            try:
                self.external.check()
            except BaseException:
                # The failure is already unwinding. A subsequent observer
                # SIGTERM/SIGCHLD must not interrupt its durable failure Audit.
                self.external.writer_interrupted = True
                raise
            return
        if not force and now - self.last < 0.5:
            return
        if now - self.last > self.policy.maximum_sample_gap_seconds:
            raise ValueError("ROOTFS_OBSERVATION_GAP")
        current = self.sampler.sample()
        status = dict(
            line.split(":", 1)
            for line in Path("/proc/self/status").read_text().splitlines()
            if ":" in line
        )
        usage = resource.getrusage(resource.RUSAGE_SELF)
        self.records.append(
            {
                "host": current.model_dump(mode="json"),
                "helper_lifetime": {
                    "user_cpu_seconds": usage.ru_utime,
                    "system_cpu_seconds": usage.ru_stime,
                    "maximum_rss_kib": usage.ru_maxrss,
                },
                "status": {
                    k: status.get(k, "").strip()
                    for k in ["VmRSS", "VmHWM", "VmSwap", "Threads", "Cpus_allowed_list"]
                },
                "nproc_limit": resource.getrlimit(resource.RLIMIT_NPROC),
                "as_limit": resource.getrlimit(resource.RLIMIT_AS),
            }
        )
        if len(self.records) > 4000:
            raise ValueError("ROOTFS_RESOURCE_OBSERVATION_LIMIT")
        reason = self.guard.evaluate(current, self.baseline, current.monotonic_seconds)
        if reason or current.available_bytes < 3 * 1024**3:
            raise ValueError(reason or "ROOTFS_HOST_AVAILABLE_MEMORY")
        self.last = now
        self.samples += 1

    def snapshot(self):
        return {
            "scope": "HOST_GLOBAL_AND_HELPER_LIFETIME_NOT_CGROUP_OR_AGGREGATE_PEAK",
            "samples": self.records,
            "elapsed_seconds": time.monotonic() - self.started,
            "independent_observer": self.external.snapshot() if self.external is not None else None,
        }


def restore(root: Path, *, stage=False):
    """Independent read-only restoration; never opens an Authority in resume mode."""
    root = root.absolute()
    completion = load_json(root / ("stage-evidence.json" if stage else "completion.json"))
    no_symlink_ancestors(root.absolute())
    required = {
        "session-policy.json",
        "plan.json",
        "session.sqlite",
        "authorization.json",
        "review-binding.json",
        "audit.sqlite",
        "actual-staging-manifest.json",
        "actual-guest-layer-manifest.json",
        "cleanup.json",
    }
    if not required.issubset(completion["files"]) or any(
        Path(n).name != n for n in completion["files"]
    ):
        raise ValueError("ROOTFS_COMPLETION_INVENTORY")
    for name, digest in completion["files"].items():
        if sha(root / name) != digest:
            raise ValueError("ROOTFS_COMPLETION_FILE_CHANGED")
    policy = Arm64MaterializationSessionPolicy.model_validate_json(
        (root / "session-policy.json").read_bytes()
    )
    db = sqlite3.connect("file:" + str(root / "session.sqlite") + "?mode=ro", uri=True)
    authority = Arm64MaterializationAuthority.__new__(Arm64MaterializationAuthority)
    authority.db, authority.policy = db, policy
    try:
        state = authority.snapshot()
    finally:
        db.close()
    if (
        state["completed"] != (not stage)
        or state["halted"]
        or state["pending"]
        or state["used"] != 1
    ):
        raise ValueError("ROOTFS_COMPLETION_STATE")
    receipt = load_json(root / completion["tool_receipt"])
    settled = [e for e in state["events"] if e["kind"] == "RESULT"]
    if (
        len(settled) != 1
        or settled[0]["receipt_sha256"] != sha(root / completion["tool_receipt"])
        or receipt["plan_sha256"] != policy.materialization_plan_sha256
        or receipt["run_id"] != settled[0]["run_id"]
    ):
        raise ValueError("ROOTFS_LEDGER_RECEIPT_BINDING")
    if (
        not receipt["accepted"]
        or not receipt["checkpoint"]["verified"]
        or receipt["guest_execution"]
        or not receipt["result"]["guest_layer"]["verification"]["verified"]
    ):
        raise ValueError("ROOTFS_TOOL_RECEIPT")
    layer = receipt["result"]["guest_layer"]
    if (
        Path(layer["path"]) != root / "rootfs-layer.tar"
        or sha(Path(layer["path"])) != layer["sha256"]
    ):
        raise ValueError("ROOTFS_GUEST_LAYER_CHANGED")
    plan = load_json(root / "plan.json")
    staged = verify_materialized_tree(root / "rootfs", plan)
    guest = verify_guest_layer(Path(layer["path"]), plan, check=lambda: None)
    if staged["actual_manifest_sha256"] != content_hash(plan["entries"]) or guest[
        "actual_manifest_sha256"
    ] != content_hash(plan["guest_entries"]):
        raise ValueError("ROOTFS_RESTORED_MANIFEST")
    return {
        "verified": True,
        "read_only": True,
        "used": 1,
        "audit": verify_attempt_audit(root / "audit.sqlite", 2),
        "guest_execution": False,
        "mounted_guest_ownership_verified": False,
    }


def process_budget(
    proc: Path = Path("/proc"), cgroup_root: Path = Path("/sys/fs/cgroup"), *, workers=2
) -> dict:
    """Read real-UID tasks before the fixed bootstrap children are forked."""
    processes = tasks = 0
    for path in proc.iterdir():
        if not path.name.isdecimal():
            continue
        try:
            fields = dict(
                line.split(":", 1)
                for line in (path / "status").read_text().splitlines()
                if ":" in line
            )
        except FileNotFoundError:
            continue
        if int(fields["Uid"].split()[0]) == os.getuid():
            processes += 1
            tasks += int(fields["Threads"])
    soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
    if workers not in {2, 3}:
        raise ValueError("ROOTFS_WORKER_BUDGET")
    if soft != resource.RLIM_INFINITY and tasks + workers >= soft:
        raise ValueError("ROOTFS_BOOTSTRAP_UID_TASK_BUDGET")
    group = cgroup_root
    memberships = (proc / "self/cgroup").read_text().splitlines()
    unified = next((row[3:] for row in memberships if row.startswith("0::")), None)
    current = group / unified.lstrip("/") if unified is not None else None
    observed = {}
    if current is not None:
        for name in ["pids.max", "pids.current", "memory.max", "cpu.max"]:
            file = current / name
            observed[name] = file.read_text().strip() if file.exists() else None
        if observed.get("pids.max") not in {None, "max"} and int(
            observed["pids.current"]
        ) + workers >= int(observed["pids.max"]):
            raise ValueError("ROOTFS_BOOTSTRAP_CGROUP_PID_BUDGET")
    return {
        "uid": os.getuid(),
        "uid_processes": processes,
        "uid_tasks": tasks,
        "inherited_nproc_soft": soft,
        "inherited_nproc_hard": hard,
        "cgroup_path": str(current),
        "cgroup_writable": current is not None and os.access(current, os.W_OK),
        "cgroup_observed": observed,
        "worker_nproc": 128,
        "maximum_owned_processes": workers,
        "strategy": (
            "OBSERVER_AND_RESTORER_BEFORE_LIMITS_NO_POST_LIMIT_FORKS"
            if workers == 3
            else "ONE_RESTORER_BEFORE_WORKER_LIMITS_NO_POST_LIMIT_FORKS"
        ),
    }


class PrestartedRestore:
    """One fixed read-only child; both workers acknowledge limits before placement."""

    def __init__(self, path: Path, scope: dict, check, expected_sha: str):
        self.scope, self.check = scope, check
        self.out = tempfile.TemporaryFile(dir=path.parent)
        self.err = tempfile.TemporaryFile(dir=path.parent)
        self.process = None
        try:
            self.process = subprocess.Popen(
                scope["restore_command"],
                cwd=Path(scope["project_root"]),
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": str(Path(scope["project_root"]) / "src"),
                    "AAH_ROOTFS_REVIEW_SHA256": expected_sha,
                },
                stdin=subprocess.PIPE,
                stdout=self.out,
                stderr=self.err,
                start_new_session=True,
            )
            deadline = time.monotonic() + 30
            while True:
                self.observe()
                self.out.seek(0)
                first = self.out.readline(1024**2)
                if first.endswith(b"\n"):
                    self.ready = json.loads(first)
                    if (
                        self.ready.get("status") != "READY_FOR_STAGE"
                        or self.ready.get("pid") != self.process.pid
                        or self.ready.get("limits", {}).get("observed") != scope["resources"]
                    ):
                        raise ValueError("ROOTFS_RESTORER_LIMIT_ACK")
                    break
                if self.process.poll() is not None or time.monotonic() >= deadline:
                    raise ValueError("ROOTFS_RESTORER_BOOTSTRAP_FAILED")
                time.sleep(0.05)
        except BaseException:
            self.close()
            raise

    def observe(self):
        self.check()
        if max(os.fstat(self.out.fileno()).st_size, os.fstat(self.err.fileno()).st_size) > 1024**2:
            raise ValueError("ROOTFS_RESTORE_OUTPUT_LIMIT")

    def finish(self):
        self.process.stdin.write(b"RESTORE\n")
        self.process.stdin.close()
        observation = observe_owned_process(
            self.process, deadline=time.monotonic() + 120, cleanup_seconds=10, observe=self.observe
        )
        if (
            observation["first_failure"]
            or not observation["cleanup_verified"]
            or observation["returncode"] != 0
        ):
            raise ValueError("ROOTFS_INDEPENDENT_RESTORE_FAILED")
        self.out.seek(0)
        lines = self.out.read(1024**2).splitlines()
        if len(lines) != 2:
            raise ValueError("ROOTFS_RESTORER_OUTPUT_PROTOCOL")
        result = json.loads(lines[1])
        if not result["verified"] or not result["read_only"] or result["guest_execution"]:
            raise ValueError("ROOTFS_INDEPENDENT_RESTORE_RESULT")
        return {
            "separate_process": True,
            "result": result,
            "cleanup": observation,
            "bootstrap": self.ready,
        }

    def close(self):
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                observation = observe_owned_process(
                    self.process,
                    deadline=time.monotonic() + 5,
                    cleanup_seconds=5,
                    observe=lambda: None,
                )
                if not observation["cleanup_verified"]:
                    raise ValueError("ROOTFS_RESTORER_CLEANUP_FAILED")
        finally:
            if self.process is not None and self.process.stdin and not self.process.stdin.closed:
                self.process.stdin.close()
            self.out.close()
            self.err.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def await_stage(root: Path, path: Path):
    """Bootstrap is the only child spawn; no fork or guest execution after limits."""
    path, root = path.absolute(), root.absolute()
    s = load_json(path, os.environ["AAH_ROOTFS_REVIEW_SHA256"])["scope"]
    if (
        root != Path(s["execution_root"])
        or implementation_hash() != s["implementation_sha256"]
        or content_hash(script_inventory()) != s["script_inventory_sha256"]
    ):
        raise ValueError("ROOTFS_RESTORER_SCOPE")
    parent = os.getppid()
    limits = apply_limits(s["resources"])
    print(
        json.dumps({"status": "READY_FOR_STAGE", "pid": os.getpid(), "limits": limits}), flush=True
    )
    deadline = min(
        time.monotonic() + 1800,
        time.monotonic()
        + (datetime.fromisoformat(s["expires_at"]) - datetime.now(UTC)).total_seconds(),
    )
    while time.monotonic() < deadline and os.getppid() == parent:
        if select.select([sys.stdin], [], [], 0.25)[0]:
            if os.read(sys.stdin.fileno(), 32) != b"RESTORE\n":
                raise ValueError("ROOTFS_RESTORER_TRIGGER")
            result = restore(root, stage=True)
            usage = resource.getrusage(resource.RUSAGE_SELF)
            result["restorer_lifetime"] = {
                "user_cpu_seconds": usage.ru_utime,
                "system_cpu_seconds": usage.ru_stime,
                "maximum_rss_kib": usage.ru_maxrss,
            }
            print(json.dumps(result), flush=True)
            return
    raise ValueError("ROOTFS_RESTORER_PARENT_OR_TIMEOUT")


def execute(path: Path, expected_sha: str, authorization: dict):
    path = path.absolute()
    preview = load_json(path, expected_sha)
    guard = RootfsGuard(path.parent, preview["scope"])
    review, plan, grants, credential = validate(
        path, expected_sha, authorization, check=guard.check
    )
    s = review["scope"]
    root = Path(s["execution_root"])
    no_symlink_ancestors(root)
    if root.exists():
        raise FileExistsError("ROOTFS_FRESH_SESSION_REQUIRED")
    budget = process_budget(workers=3) if "independent_observer" in s else process_budget()
    with PrestartedRestore(path, s, guard.check, expected_sha) as restorer:
        if "independent_observer" in s:

            def terminated(signum, frame):
                raise RuntimeError("ROOTFS_OBSERVER_OR_OPERATOR_TERMINATED")

            previous = signal.signal(signal.SIGTERM, terminated)
            try:
                with PrestartedObserver(
                    path,
                    s,
                    guard.check,
                    expected_sha,
                    restorer.process.pid,
                    preflight_baseline=guard.baseline,
                    deadline=guard.started + s["maximum_seconds"],
                ) as observer:
                    guard.external = observer

                    def child_exited(signum, frame):
                        if (
                            not observer.closing
                            and not getattr(observer, "writer_interrupted", False)
                            and observer.process.poll() is not None
                        ):
                            observer.writer_interrupted = True
                            raise ValueError("ROOTFS_OBSERVER_EXIT")

                    previous_child = signal.signal(signal.SIGCHLD, child_exited)
                    try:
                        return execute_after_bootstrap(
                            path,
                            expected_sha,
                            authorization,
                            review,
                            plan,
                            grants,
                            credential,
                            guard,
                            restorer,
                            budget,
                            observer=observer,
                        )
                    finally:
                        # __exit__ may terminate the observer after a writer error.
                        observer.closing = True
                        signal.signal(signal.SIGCHLD, previous_child)
            finally:
                signal.signal(signal.SIGTERM, previous)
        return execute_after_bootstrap(
            path,
            expected_sha,
            authorization,
            review,
            plan,
            grants,
            credential,
            guard,
            restorer,
            budget,
        )


def execute_after_bootstrap(
    path,
    expected_sha,
    authorization,
    review,
    plan,
    grants,
    credential,
    guard,
    restorer,
    budget,
    observer=None,
):
    s = review["scope"]
    root = Path(s["execution_root"])
    # Read-only protection check precedes any Session/claim/output creation.
    limits = apply_limits(s["resources"])
    guard.check(force=True)

    def interrupted(signum, frame):
        if observer:
            if getattr(observer, "writer_interrupted", False):
                return
            observer.writer_interrupted = True
        raise RuntimeError("ROOTFS_TERMINATED")

    old = {n: signal.signal(n, interrupted) for n in (signal.SIGTERM, signal.SIGINT)}
    root.mkdir(mode=0o700)
    trace_file = (root / "io-events.jsonl").open("xb", buffering=0) if observer else None
    diagnostics = RootfsIO(trace_file.fileno(), seed=expected_sha) if trace_file else None
    now = datetime.now(UTC)
    policy = Arm64MaterializationSessionPolicy(
        project_root=s["project_root"],
        session_id=s["session_id"],
        created_at=now,
        expires_at=min(now + timedelta(seconds=1800), datetime.fromisoformat(s["expires_at"])),
        review_sha256=expected_sha,
        scope_sha256=content_hash(s),
        rootfs_manifest_sha256=s["staging_manifest_sha256"],
        materialization_plan_sha256=s["plan_sha256"],
        environment_sha256=s["environment_sha256"],
    )
    save_once(root / "session-policy.json", policy.model_dump(mode="json"))
    guard.check(force=True)
    with operation(diagnostics, "Manifest Update", "plan.json"):
        save_once(root / "plan.json", plan)
    guard.check(force=True)
    save_once(root / "authorization.json", authorization)
    save_once(
        root / "process-preflight.json",
        {
            "process_budget": budget,
            "limits": limits,
            "restorer": restorer.ready,
            "observer": observer.ready if observer else None,
        },
    )
    save_once(
        root / "review-binding.json",
        {"review_sha256": expected_sha, "scope_sha256": content_hash(s)},
    )
    authority = Arm64MaterializationAuthority(root / "session.sqlite", policy, create=True)
    sink = PersistentAttemptAudit(
        root / "audit.sqlite", durability_policy=DevTestAuditDurabilityPolicy()
    )
    if diagnostics:
        sink = TimedAudit(sink, diagnostics)
    try:
        guard.check(force=True)
        pending = load_json(path.parent / "pydantic-content-review.pending.json")
        result = invoke_rootfs_tool(
            authority,
            plan,
            grants[("INVOKE_TOOL", content_hash(plan))],
            read_archive=Arm64ArchiveSources(
                plan["archive_pins"],
                check=guard.check,
                deb_backend="in_process",
                diagnostics=diagnostics,
            ),
            check=guard.check,
            inspect_content=None,
            audit=sink,
            pending_content_review=pending,
            environment_sha256=s["environment_sha256"],
            credential_approval=credential,
            guest_layer_approval=grants[
                ("INVOKE_TOOL", guest_layer_subject(plan, root / "rootfs-layer.tar"))
            ],
            diagnostics=diagnostics,
        )
        if not result["accepted"]:
            raise ValueError("ROOTFS_INTEGRITY_NOT_ACCEPTED")
        descendants = [p for p in process_group_members(os.getpid()) if p != os.getpid()]
        if descendants:
            raise ValueError("ROOTFS_DESCENDANTS_REMAIN")
        guard.check(force=True)
        # No symlink traversal when accounting preserved output artifacts.
        import stat

        size = sum(p.lstat().st_size for p in root.rglob("*") if stat.S_ISREG(p.lstat().st_mode))
        if size > s["resources"]["storage_bytes"]:
            raise ValueError("ROOTFS_STORAGE_LIMIT")
        receipt = Path(result["receipt"])
        with operation(diagnostics, "Manifest Update", "actual-staging-manifest.json"):
            save_once(root / "actual-staging-manifest.json", result["result"]["actual_manifest"])
        with operation(diagnostics, "Manifest Update", "actual-guest-layer-manifest.json"):
            save_once(
                root / "actual-guest-layer-manifest.json",
                result["result"]["guest_layer"]["verification"]["actual_manifest"],
            )
        save_once(
            root / "cleanup.json",
            {
                "descendants": descendants,
                "limits": limits,
                "owned_bytes": size,
                "input_artifacts_removed": False,
                "rootfs_preserved": True,
            },
        )
        names = [
            "session-policy.json",
            "plan.json",
            "session.sqlite",
            "authorization.json",
            "review-binding.json",
            receipt.name,
            "audit.sqlite",
            "actual-staging-manifest.json",
            "actual-guest-layer-manifest.json",
            "cleanup.json",
            "process-preflight.json",
        ]
        save_once(
            root / "stage-evidence.json",
            {
                "tool_receipt": receipt.name,
                "files": {n: sha(root / n) for n in names},
                "runtime_verified": False,
            },
        )
        if observer:
            observer.allow_restorer_exit()
        restored = restorer.finish()
        save_once(root / "independent-restore.json", restored)
        guard.check(force=True)
        save_once(root / "resource-observations.json", guard.snapshot())
        if observer:
            with operation(diagnostics, "Checkpoint", "io-events.jsonl"):
                os.fsync(trace_file.fileno())
            save_once(root / "io-summary.json", diagnostics.summary())
            diagnostics.frozen = True
            trace_file.close()
            prefix = observer.snapshot()
            prefix_count = len(prefix["records"])
            save_once(root / "observer-samples.json", prefix)
            guard.check(force=True)
            final_observer = observer.finish()
            final_observer["records_after_snapshot"] = final_observer.pop("records")[prefix_count:]
            final_observer["snapshot_sha256"] = sha(root / "observer-samples.json")
            save_once(root / "observer-final.json", final_observer)
            # Resume the local guard from the last real external sample, never
            # reset the clock to hide time since that sample.
            guard.last = observer.last
            guard.external = None
            guard.check(force=True)
            names += [
                "observer-final.json",
                "observer-samples.json",
                "io-summary.json",
                "io-events.jsonl",
            ]
        if (
            implementation_hash() != s["implementation_sha256"]
            or content_hash(script_inventory()) != s["script_inventory_sha256"]
            or any(sha(Path(n)) != d for n, d in s["execution_file_sha256"].items())
        ):
            raise ValueError("ROOTFS_IMPLEMENTATION_CHANGED_DURING_EXECUTION")
        authority.complete(sha(receipt))
        names += ["stage-evidence.json", "independent-restore.json", "resource-observations.json"]
        save_once(
            root / "completion.json",
            {
                "status": "COMPLETE_MATERIALIZATION_ONLY",
                "tool_receipt": receipt.name,
                "files": {n: sha(root / n) for n in names},
                "runtime_verified": False,
                "environment_sha256": s["environment_sha256"],
            },
        )
        return {
            "verified": True,
            "status": "COMPLETE_MATERIALIZATION_ONLY",
            "independent_restore": restored,
            "guest_execution": False,
        }
    except BaseException as error:
        if diagnostics:
            try:
                save_once(root / "failure-io-summary.json", diagnostics.summary())
                if observer:
                    save_once(root / "failure-observer.json", observer.snapshot())
            except Exception as secondary:
                error.add_note("Diagnostic evidence storage failed: " + type(secondary).__name__)
        try:
            save_once(root / "failure-resource-observations.json", guard.snapshot())
        except Exception as observation_error:
            error.add_note("Resource evidence storage failed: " + type(observation_error).__name__)
        try:
            if not authority.snapshot()["halted"]:
                authority.db.execute("BEGIN IMMEDIATE")
                authority._append({"kind": "HALT", "reason": type(error).__name__})
                authority.db.execute("COMMIT")
        except Exception as secondary:
            error.add_note("Ledger failure: " + type(secondary).__name__)
        raise
    finally:
        try:
            sink.finish_storage()
        finally:
            try:
                if trace_file and not trace_file.closed:
                    try:
                        save_once(root / "final-io-summary.json", diagnostics.summary())
                    finally:
                        trace_file.close()
            finally:
                authority.close()
                for n, handler in old.items():
                    signal.signal(n, handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--authorization", type=Path)
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--restore-stage", action="store_true")
    parser.add_argument("--await-stage", action="store_true")
    parser.add_argument("--observe-host", action="store_true")
    parser.add_argument("--review", type=Path)
    args = parser.parse_args()
    if args.observe_host:
        if args.review is None:
            raise ValueError("ROOTFS_OBSERVER_REVIEW_REQUIRED")
        p = args.review.absolute()
        s = load_json(p, os.environ["AAH_ROOTFS_REVIEW_SHA256"])["scope"]
        if (
            s.get("independent_observer") != OBSERVER_CONTRACT
            or args.path.absolute() != Path(s["execution_root"])
            or implementation_hash() != s["implementation_sha256"]
            or content_hash(script_inventory()) != s["script_inventory_sha256"]
        ):
            raise ValueError("ROOTFS_OBSERVER_SCOPE")
        observer_worker(p.parent, s, os.environ["AAH_ROOTFS_REVIEW_SHA256"], apply_limits)
    elif args.await_stage:
        if args.review is None:
            raise ValueError("ROOTFS_RESTORER_REVIEW_REQUIRED")
        await_stage(args.path, args.review)
    elif args.restore or args.restore_stage:
        print(json.dumps(restore(args.path, stage=args.restore_stage)))
    else:
        if args.authorization != args.path.absolute().parent / "authorization.json":
            raise ValueError("ROOTFS_AUTHORIZATION_PATH")
        print(
            json.dumps(
                execute(
                    args.path, os.environ["AAH_ROOTFS_REVIEW_SHA256"], load_json(args.authorization)
                )
            )
        )
