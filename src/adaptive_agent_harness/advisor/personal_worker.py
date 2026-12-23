"""Personal uv subprocess backend over existing Worker/Host/SQLite orchestration.

This is dependency separation on a trusted user's PC, not a security sandbox.
No process starts without an exact fresh TOOL approval on PersonalLayaRequest.
"""

import hashlib
import json
import os
import signal
import stat
import subprocess
import time
import tomllib
from contextlib import nullcontext
from email.parser import BytesParser
from pathlib import Path

from packaging.utils import canonicalize_name

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.laya_worker import InitializationOutput, WorkerOutput
from adaptive_agent_harness.contracts.personal_laya import (
    PersonalLayaChoiceRequest,
    PersonalLayaInitializationRequest,
    PersonalLayaRequest,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

from .personal_memory import PersonalMemoryCgroup
from .personal_watchdog import RssMemoryWatchdog
from .worker import LayaWorkerExecutor
from .worker_diagnostics import StageObserver, read_events


def wait_personal_process(process, guard, timeout: float) -> dict[str, int | bool]:
    """Runner owns exit/deadline ordering; the observer never approves results."""
    guard.process = process
    host_remaining, _ = signal.getitimer(signal.ITIMER_REAL)
    deadline = time.monotonic() + min(timeout, host_remaining or timeout)
    while True:
        reason = guard.data.get("termination_reason")
        if reason == "RSS_THRESHOLD_EXCEEDED":
            guard.set_state("MEMORY_EXCEEDED")
            return {"memory_threshold_exceeded": True}
        if reason:
            return {"container_exit_code": 70}
        try:
            if time.monotonic() >= deadline:
                guard.data["termination_reason"] = "TIMEOUT"
                guard.set_state("TIMEOUT")
                return {"timeout": True}
            if process.poll() is not None:
                return guard.finish(process)
            guard.sample()
        except (OSError, ValueError, KeyError, IndexError) as error:
            # Resolve a disappearing *owned root* only with actual waitpid exit.
            # No grace wait, observation retry or exception forgiveness while live.
            disappearing = isinstance(error, (FileNotFoundError, ProcessLookupError)) or str(
                error
            ) in ("PERSONAL_LIVE_MEMORY_UNREADABLE",)
            if disappearing and guard.sampling_pid == guard.root_pid:
                if process.poll() is not None:
                    try:
                        result = guard.finish(process)
                        guard.data["exit_race_confirmed"] = True
                        return result
                    except (OSError, ValueError) as exit_error:
                        guard.record_failure(exit_error)
                        raise
            guard.record_failure(error)
            raise
        if not guard.data.get("termination_reason"):
            time.sleep(min(guard.plan.memory_poll_seconds, max(0, deadline - time.monotonic())))


def signal_personal_members(guard, signum: int, *, include_root: bool = True) -> int:
    """Signal identity-checked pidfds, descendants first; never a bare PID/group."""
    from .personal_watchdog import process_table

    if signum not in (signal.SIGTERM, signal.SIGKILL):
        raise ValueError("PERSONAL_CLEANUP_SIGNAL_DENIED")
    count = 0
    nodes = guard.members()
    for pid in sorted(nodes, key=lambda p: p == guard.root_pid):
        node = nodes[pid]
        expected_start = guard.identities[pid]
        if node["start"] != expected_start:
            raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
        if pid == guard.root_pid and not include_root:
            continue
        if pid == guard.root_pid and guard.owned_child_reaped:
            continue
        if node["zombie"] and guard.exited_identity(pid, node["start"]):
            continue
        try:
            fd = os.pidfd_open(pid)
            try:
                current = process_table().get(pid)
                if current is None:
                    continue
                if current["start"] != expected_start:
                    raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
                signal.pidfd_send_signal(fd, signum)
                count += 1
            finally:
                os.close(fd)
        except ProcessLookupError:
            continue
    return count


def cleanup_personal_process(process, guard, deadline: float) -> bool:
    """Idempotent Personal cleanup owner, bounded by the existing five seconds.

    Normal live work is never stopped because its leader is Zombie. This is
    called only after normal completion, a failed run, or explicit termination.
    No subreaper, global signal handler or Managed runtime behavior is changed.
    """
    from .personal_watchdog import process_table

    started = time.monotonic()
    evidence = guard.data.setdefault(
        "cleanup",
        {
            "status": "RUNNING",
            "term_signals": 0,
            "kill_signals": 0,
            "wait_called": False,
            "owned_child_reaped": False,
            "remaining_descendants": None,
            "grace_seconds": 1.0,
            "elapsed_ms": 0.0,
            "failure_code": None,
        },
    )
    if evidence["status"] in ("COMPLETED", "FAILED"):
        return evidence["status"] == "COMPLETED"
    evidence["status"] = "RUNNING"

    def remaining():
        nodes = guard.members()
        if guard.owned_child_reaped:
            nodes.pop(guard.root_pid, None)
        return nodes  # Even dead descendants must disappear, not just lose mm.

    def reap(timeout):
        if process is not None:
            evidence["wait_called"] = True
            code = process.wait(timeout=max(0.001, timeout))
            if not isinstance(code, int) or code != process.returncode:
                raise ValueError("PERSONAL_WAIT_UNVERIFIED")
            guard.owned_child_reaped = True
            evidence["owned_child_reaped"] = True

    try:
        if time.monotonic() >= deadline:
            raise TimeoutError
        if process is not None and guard.root_pid is not None and process.pid != guard.root_pid:
            raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
        if process is not None and guard.root_pid is None:
            # Failed attachment: the unreaped Popen child is still owned. Bind a
            # same-UID identity before any pidfd signal, without sampling again.
            if process.returncode is None and process.poll() is None:
                node = process_table().get(process.pid)
                if node is None or node["group"] != process.pid:
                    raise ValueError("PERSONAL_PROCESS_IDENTITY_UNVERIFIED")
                guard.root_pid = process.pid
                guard.identities[process.pid] = node["start"]
        if process is not None and process.returncode is not None:
            reap(deadline - time.monotonic())
        nodes = remaining()
        if process is not None and not guard.owned_child_reaped:
            # poll() is waitpid(WNOHANG); wait() still explicitly confirms reaping.
            if process.poll() is not None:
                reap(deadline - time.monotonic())
                nodes = remaining()
        if nodes:
            if time.monotonic() >= deadline:
                raise TimeoutError
            evidence["term_signals"] += signal_personal_members(guard, signal.SIGTERM)
            grace_end = min(deadline, time.monotonic() + 1.0)
            while remaining() and time.monotonic() < grace_end:
                if process is not None and not guard.owned_child_reaped:
                    if process.returncode is not None or process.poll() is not None:
                        reap(grace_end - time.monotonic())
                time.sleep(min(0.01, max(0, grace_end - time.monotonic())))
            if remaining():
                if time.monotonic() >= deadline:
                    raise TimeoutError
                # Let the root reap killed children before escalating the root
                # itself; SIGKILL of every generation at once can orphan zombies.
                evidence["kill_signals"] += signal_personal_members(
                    guard, signal.SIGKILL, include_root=False
                )
                reap_end = min(deadline, time.monotonic() + 0.1)
                while (
                    process is not None
                    and not guard.owned_child_reaped
                    and time.monotonic() < reap_end
                ):
                    if process.returncode is not None or process.poll() is not None:
                        reap(reap_end - time.monotonic())
                        break
                    time.sleep(min(0.01, max(0, reap_end - time.monotonic())))
                evidence["kill_signals"] += signal_personal_members(guard, signal.SIGKILL)
        if process is not None and not guard.owned_child_reaped:
            reap(deadline - time.monotonic())
        clean = guard.cleanup(deadline=deadline)
        evidence["remaining_descendants"] = len(remaining())
        if not clean or evidence["remaining_descendants"] or time.monotonic() > deadline:
            raise ValueError("PERSONAL_DESCENDANTS_REMAIN")
        evidence["status"] = "COMPLETED"
        evidence["failure_code"] = None
        return True
    except (OSError, ValueError, subprocess.TimeoutExpired, TimeoutError) as error:
        evidence["status"] = "FAILED"
        evidence["failure_code"] = (
            "WAIT_FAILED"
            if isinstance(error, ChildProcessError)
            else "CLEANUP_DEADLINE"
            if isinstance(error, (TimeoutError, subprocess.TimeoutExpired))
            else "IDENTITY_CHANGED"
            if str(error) == "PERSONAL_PROCESS_IDENTITY_CHANGED"
            else "DESCENDANTS_REMAIN"
            if str(error) == "PERSONAL_DESCENDANTS_REMAIN"
            else "CLEANUP_UNVERIFIED"
        )
        guard.trace("CLEANUP_FAILED", pid=guard.root_pid)
        # A failed wait remains failed. Best-effort termination of identities
        # already owned does not retry wait or signal an unverified replacement.
        if str(error) != "PERSONAL_PROCESS_IDENTITY_CHANGED" and time.monotonic() < deadline:
            try:
                evidence["kill_signals"] += signal_personal_members(guard, signal.SIGKILL)
            except (OSError, ValueError):
                pass
        return False
    finally:
        evidence["elapsed_ms"] = max(0, (time.monotonic() - started) * 1000)


def personal_lock_packages(path: Path) -> dict[str, str]:
    raw, _ = read_regular(path.parent, path.name, 4 * 1024**2)
    lock = tomllib.loads(raw.decode())
    if lock.get("requires-python") != "==3.12.*":
        raise ValueError("PERSONAL_LAYA_PYTHON_LOCK_MISMATCH")
    packages = {}
    for p in lock["package"]:
        if "virtual" in p["source"]:
            continue
        n = canonicalize_name(p["name"])
        index = p["source"].get("registry")
        expected = (
            "https://download.pytorch.org/whl/cpu" if n == "torch" else "https://pypi.org/simple"
        )
        if index != expected or n in packages or n.startswith("nvidia"):
            raise ValueError("PERSONAL_LAYA_CPU_REGISTRY_REQUIRED")
        packages[n] = p["version"]
    if packages.get("torch") != "2.14.1+cpu" or packages.get("laya") != "0.4.12":
        raise ValueError("PERSONAL_LAYA_LOCK_ROOT_MISMATCH")
    return packages


def environment_fingerprint(root: Path) -> str:
    """Read bytes/links without importing installed packages or running .pth files."""
    root = root.absolute()
    no_symlink_ancestors(root)
    root_info = root.stat()
    if root_info.st_uid != os.getuid() or root_info.st_mode & 0o022:
        raise ValueError("PERSONAL_LAYA_ENVIRONMENT_OWNER_OR_MODE")
    result = {}
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in sorted([*dirs, *files]):
            p = Path(base) / name
            info = p.lstat()
            key = str(p.relative_to(root))
            if key == ".lock":
                # uv's root advisory lock is an empty, non-code coordination file
                # and can legitimately have mode 0666. Never chmod or hash it as
                # runtime code. A link, foreign owner or content is not accepted.
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                    or info.st_size != 0
                ):
                    raise ValueError("PERSONAL_LAYA_UV_LOCK_FILE_INVALID")
                continue
            if info.st_uid != os.getuid() or (not p.is_symlink() and info.st_mode & 0o022):
                raise ValueError("PERSONAL_LAYA_ENVIRONMENT_OWNER_OR_MODE")
            if p.is_symlink():
                target = p.resolve(strict=True)
                if not target.is_relative_to(root) and key not in {
                    "bin/python",
                    "bin/python3",
                    "bin/python3.12",
                }:
                    raise ValueError("PERSONAL_LAYA_EXTERNAL_ENVIRONMENT_LINK")
                result[key] = {"link": os.readlink(p)}
            elif stat.S_ISREG(info.st_mode):
                with p.open("rb") as f:
                    before = os.fstat(f.fileno())
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
                    after = os.fstat(f.fileno())
                if (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ) or before.st_ino != info.st_ino:
                    raise ValueError("PERSONAL_LAYA_ENVIRONMENT_CHANGED")
                result[key] = digest
            elif not stat.S_ISDIR(info.st_mode):
                raise ValueError("PERSONAL_LAYA_ENVIRONMENT_SPECIAL_FILE")
    return content_hash(result)


def validate_personal_runtime(request: PersonalLayaRequest) -> None:
    p = request.plan
    root = Path(p.environment_root)
    lock = Path(p.lockfile)
    raw, _ = read_regular(lock.parent, lock.name, 4 * 1024**2)
    if hashlib.sha256(raw).hexdigest() != p.lockfile_sha256:
        raise ValueError("PERSONAL_LAYA_LOCK_CHANGED")
    expected = personal_lock_packages(lock)
    if environment_fingerprint(root) != p.environment_sha256:
        raise ValueError("PERSONAL_LAYA_ENVIRONMENT_CHANGED")
    python = root / "bin/python"
    target = python.resolve(strict=True)
    raw, _ = read_regular(target.parent, target.name, 64 * 1024**2)
    if hashlib.sha256(raw).hexdigest() != p.python_sha256:
        raise ValueError("PERSONAL_LAYA_PYTHON_CHANGED")
    config, _ = read_regular(root, "pyvenv.cfg", 16384)
    lines = dict(line.split("=", 1) for line in config.decode().splitlines() if "=" in line)
    cfg = {k.strip(): v.strip() for k, v in lines.items()}
    if cfg.get("include-system-site-packages") != "false" or not cfg.get(
        "version_info", ""
    ).startswith("3.12"):
        raise ValueError("PERSONAL_LAYA_VENV_CONFIGURATION")
    observed = {}
    for path in root.glob("lib/python3.12/site-packages/*.dist-info/METADATA"):
        raw, _ = read_regular(path.parent, path.name, 16 * 1024**2)
        message = BytesParser().parsebytes(raw)
        name = canonicalize_name(message["Name"])
        if name in observed:
            raise ValueError("PERSONAL_LAYA_DUPLICATE_DISTRIBUTION")
        observed[name] = message["Version"]
    if observed != expected:
        raise ValueError("PERSONAL_LAYA_INSTALLED_LOCK_MISMATCH")


class LocalLayaProcessBackend:
    evidence_kind = "UNVERIFIED"

    @staticmethod
    def arguments(request, stage):
        return [
            str(Path(request.plan.environment_root) / "bin/python"),
            "-I",
            "-B",
            "-S",
            str(stage / "engine/adaptive_agent_harness/advisor/personal_entry.py"),
        ]

    @staticmethod
    def environment(stage):
        return {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(stage),
            "TMPDIR": str(stage),
            "HF_HOME": str(stage / "hf"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "CUDA_VISIBLE_DEVICES": "",
            "TOKENIZERS_PARALLELISM": "false",
        }

    def run(self, request, stage):
        # Recheck after immutable staging and immediately before process creation.
        input_path = stage / "input/request.json"
        with input_path.open("x") as f:
            f.write(request.model_dump_json())
        input_path.chmod(0o444)
        report = {
            "sandbox_verified": False,
            "personal_runtime_verified": True,
            "cleanup_verified": False,
            "oom_killed": False,
        }
        process = None
        local = request.plan.mode == "PERSONAL_LOCAL"
        group = (
            RssMemoryWatchdog(request.plan)
            if local
            else PersonalMemoryCgroup(request.plan.cgroup_parent, request.plan.request_id)
        )
        gate_read = gate_write = None
        memory = {"enforced": False, "limit_bytes": request.plan.ram_bytes}
        started = time.monotonic()
        diagnostic_fd = os.open(
            stage / "diagnostics.jsonl",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_APPEND,
            0o600,
        )
        observer = StageObserver(diagnostic_fd)
        diagnostics = {"timeout_source": "UNKNOWN"}
        report["diagnostics"] = diagnostics
        try:
            budget = getattr(request.plan, "time_budget", None)
            from .time_budget import bounded

            with (
                observer.stage("RUNTIME_VALIDATION"),
                bounded(budget.runtime_revalidation_seconds) if budget else nullcontext(),
            ):
                validate_personal_runtime(request)
            group.create()
            if not local:
                memory["before"] = group.before
            gate_read, gate_write = os.pipe()
            env = self.environment(stage)
            env["AAH_LAYA_START_FD"] = str(gate_read)
            env["AAH_LAYA_DIAGNOSTIC_FD"] = str(diagnostic_fd)
            env["AAH_LAYA_DIAGNOSTIC_ORIGIN_NS"] = str(observer.origin_ns)
            with (stage / "stdout.json").open("xb") as output:
                with bounded(budget.spawn_seconds) if budget else nullcontext():
                    observer.emit("SUBPROCESS_CREATE", "START")
                    process = subprocess.Popen(
                        self.arguments(request, stage),
                        cwd=stage,
                        stdin=subprocess.DEVNULL,
                        stdout=output,
                        stderr=subprocess.DEVNULL,
                        env=env,
                        pass_fds=(gate_read, diagnostic_fd),
                        start_new_session=True,
                    )
                    observer.emit("SUBPROCESS_CREATE", "END")
                    diagnostics["worker_pid"] = process.pid
                    os.close(gate_read)
                    gate_read = None
                    if local:

                        def result_state():
                            path = stage / "stdout.json"
                            try:
                                info = path.lstat()
                            except FileNotFoundError:
                                return "UNKNOWN"
                            if (
                                not stat.S_ISREG(info.st_mode)
                                or info.st_nlink != 1
                                or info.st_uid != os.getuid()
                            ):
                                raise ValueError("PERSONAL_RESULT_UNSAFE")
                            if info.st_size == 0:
                                return "UNKNOWN"
                            _, observed = read_events(stage)
                            return (
                                "CHILD_VALIDATED"
                                if any(
                                    e.stage == "RESULT_VALIDATION" and e.event == "END"
                                    for e in observed
                                )
                                else "PRODUCED"
                            )

                        group.result_state_reader = result_state
                    group.attach(process.pid)
                    if local:
                        diagnostics["worker_start_ticks"] = group.identities[process.pid]
                    if local and group.data.get("termination_reason"):
                        raise ValueError("PERSONAL_MEMORY_UNSAFE_BEFORE_MODEL_LOADING")
                    memory["enforced"] = not local
                    os.write(gate_write, b"1")
                    os.close(gate_write)
                    gate_write = None
                try:
                    if local:
                        report.update(group.wait(process, request.plan.timeout_seconds))
                        if report.get("timeout"):
                            diagnostics["timeout_source"] = "WORKER_WATCHDOG"
                    else:
                        process.wait(timeout=request.plan.timeout_seconds)
                except subprocess.TimeoutExpired:
                    report["timeout"] = True
                    diagnostics["timeout_source"] = "WORKER_WATCHDOG"
                if process.returncode is not None:
                    report["container_exit_code"] = process.returncode
        except TimeoutError as error:
            report["timeout"] = True
            diagnostics["timeout_source"] = (
                "HOST_DEADLINE"
                if str(error) in ("INTERACTIVE_TOOL_TIMEOUT", "ADVISOR_OUTER_DEADLINE_EXPIRED")
                else "UNKNOWN"
            )
            if local:
                group.data["termination_reason"] = "TIMEOUT"
        except (OSError, ValueError, KeyError, IndexError) as error:
            # Fixed diagnostic only; kernel paths/error strings are not copied.
            if not local:
                memory["error"] = "CGROUP_SETUP_OR_VERIFICATION_FAILED"
            if local:
                group.record_failure(error)
            report["container_exit_code"] = 70
        finally:
            diagnostic_write_failed = False
            try:
                observer.emit("CLEANUP", "START")
            except (OSError, ValueError):
                diagnostic_write_failed = True
            cleanup_deadline = time.monotonic() + 5
            for fd in (gate_read, gate_write):
                if fd is not None:
                    os.close(fd)
            if local:
                report["cleanup_verified"] = cleanup_personal_process(
                    process, group, cleanup_deadline
                )
            else:
                # Enforced cgroup policy and observation stay separate from Personal local.
                group_stopped = False
                try:
                    group.kill()
                    group_stopped = True
                except (OSError, ValueError):
                    memory["error"] = "CGROUP_CLEANUP_FAILED"
                if process is not None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        group_stopped = False
                    try:
                        process.wait(timeout=max(0.001, cleanup_deadline - time.monotonic()))
                        try:
                            os.killpg(process.pid, 0)
                        except ProcessLookupError:
                            report["cleanup_verified"] = True
                    except (subprocess.TimeoutExpired, OSError):
                        report["cleanup_verified"] = False
                else:
                    report["cleanup_verified"] = True
                if group.verified:
                    try:
                        memory["after"] = group.snapshot()
                        report["oom_killed"] = (
                            memory["after"]["events"]["oom_kill"]
                            > memory["before"]["events"]["oom_kill"]
                        )
                    except (OSError, ValueError):
                        memory["error"] = "CGROUP_OBSERVATION_FAILED"
                report["cleanup_verified"] &= (
                    group.cleanup(deadline=cleanup_deadline) and group_stopped
                )
            try:
                if report["cleanup_verified"]:
                    observer.emit("CLEANUP", "END")
            except (OSError, ValueError):
                diagnostic_write_failed = True
            finally:
                os.close(diagnostic_fd)
            diagnostic_status, events = read_events(stage)
            if diagnostic_write_failed:
                diagnostic_status = "INVALID"
            progress = [e for e in events if e.stage != "CLEANUP" and e.event != "TIMEOUT"]
            diagnostics.update(
                status=diagnostic_status,
                last_stage=progress[-1].stage if progress else None,
                events=[e.model_dump(mode="json") for e in events],
                cleanup_confirmed=report["cleanup_verified"],
                exit_code=process.returncode if process is not None else None,
            )
            if diagnostics["timeout_source"] == "UNKNOWN":
                sources = [e.timeout_source for e in events if e.timeout_source is not None]
                if sources:
                    diagnostics["timeout_source"] = sources[-1]
        if local:
            if group.data.get("termination_reason") == "TIMEOUT":
                group.set_state("TIMEOUT")
            elif group.data.get("termination_reason") == "RSS_THRESHOLD_EXCEEDED":
                group.set_state("MEMORY_EXCEEDED")
            if not report["cleanup_verified"]:
                group.data["monitoring_status"] = "CLEANUP_FAILED"
            elif (
                process is not None
                and process.returncode == 73
                and group.data.get("termination_reason") is None
            ):
                group.data["monitoring_status"] = "TIMEOUT_TERMINATED"
                group.set_state("TIMEOUT")
            if process is not None:
                group.data["process_exit_code"] = process.returncode
                report.setdefault("container_exit_code", process.returncode)
            if process is not None and process.returncode == 71:
                group.data["oom_status"] = "MEMORY_ERROR_REPORTED"
            report["local_memory_observation"] = group.observation()
            diagnostics["peak_rss_plus_swap_bytes"] = group.data.get(
                "peak_tree_rss_plus_swap_bytes"
            )
        else:
            report["memory_observation"] = memory
        report["elapsed_ms"] = (time.monotonic() - started) * 1000
        if process is not None and (
            local
            or (
                process.returncode == 0
                and not memory.get("error")
                and diagnostics["status"] == "VALID"
                and report["cleanup_verified"]
            )
        ):
            # Transport decoding only. Acceptance belongs to the executor's result
            # validator; observer failures cannot be forgiven by a valid JSON file.
            try:
                raw, _ = read_regular(
                    stage,
                    "stdout.json",
                    request.plan.max_output_bytes,
                    reject_hardlinks=True,
                    expected_owner=os.getuid(),
                )
                report["worker_output_produced"] = bool(raw)
                report["worker_output"] = json.loads(raw)
            except (OSError, ValueError):
                report["worker_output"] = None
        return report


class PersonalLayaWorkerExecutor(LayaWorkerExecutor):
    """Explicit local-only contract; managed defaults/namespace checks stay unchanged."""

    request_type = PersonalLayaRequest
    execution_scope = "PERSONAL_CPU_PROCESS"

    def __init__(self, manager, *, backend=None, **kwargs):
        super().__init__(manager, backend=backend or LocalLayaProcessBackend(), **kwargs)

    @staticmethod
    def ram_budget(request):
        return request.plan.ram_bytes

    def run(self, request, approval):
        from .time_budget import bounded

        # Validate before choosing budgets; caller-supplied model_copy cannot bypass literals.
        request = self.request_type.model_validate_json(request.model_dump_json())
        self._approved_ram_bytes = request.plan.ram_bytes
        budget = getattr(request.plan, "time_budget", None)
        if budget is None:
            self._preparation_events = None
            return super().run(request, approval)
        self._preparation_events = []
        self._preparation_origin = time.monotonic()
        with bounded(budget.total_seconds):
            return super().run(request, approval)

    def validate_runtime(self, request):
        from .time_budget import observed_budget

        budget = getattr(request.plan, "time_budget", None)
        if budget is None:
            return validate_personal_runtime(request)
        with observed_budget(
            budget.preflight_seconds,
            "PREFLIGHT",
            self._preparation_events,
            self._preparation_origin,
        ):
            validate_personal_runtime(request)

    def stage_inputs(self, request, stage):
        from .time_budget import observed_budget
        from .worker_files import snapshot_engine, snapshot_model

        budget = getattr(request.plan, "time_budget", None)
        if budget is None:
            return super().stage_inputs(request, stage)
        with observed_budget(
            budget.staging_seconds,
            "STAGING",
            self._preparation_events,
            self._preparation_origin,
        ):
            with observed_budget(
                budget.model_verification_seconds,
                "MODEL_VERIFICATION",
                self._preparation_events,
                self._preparation_origin,
            ):
                snapshot_model(request.plan, stage / "model")
            snapshot_engine(stage / "engine", request.plan.implementation_sha256)

    def preparation_events(self):
        return getattr(self, "_preparation_events", None)

    def verified_report(self, report):
        if report.get("diagnostics") is not None and report["diagnostics"].get("status") != "VALID":
            return False
        if report.get("local_memory_observation") is not None:
            memory = report["local_memory_observation"]
            cleanup = memory.get("cleanup")
            if cleanup is not None and (
                cleanup.get("status") != "COMPLETED"
                or cleanup.get("owned_child_reaped") is not True
                or cleanup.get("remaining_descendants") != 0
            ):
                return False
            return (
                report.get("personal_runtime_verified") is True
                and report.get("sandbox_verified") is False
                and memory.get("kernel_enforced") is False
                and memory.get("monitoring_verified") is True
                and not memory.get("termination_reason")
                and memory.get("limit_bytes", 2147483648) == self._approved_ram_bytes
                and memory.get("runner_state") in (None, "COMPLETED")
            )
        return (
            report.get("personal_runtime_verified") is True
            and report.get("sandbox_verified") is False
            and report.get("memory_observation", {}).get("enforced") is True
            and not report.get("memory_observation", {}).get("error")
        )


class PersonalLayaInitializationExecutor(PersonalLayaWorkerExecutor):
    """Initialization output validation over the shared Personal preflight/runner."""

    request_type = PersonalLayaInitializationRequest
    output_type = InitializationOutput

    def validate_output(self, request, result):
        if (
            result.input_sha256 != request.context.digest
            or result.model_sha256 != request.plan.model.weights_sha256
        ):
            raise ValueError("WORKER_INITIALIZATION_EVIDENCE_CHANGED")


class PersonalLayaChoiceExecutor(PersonalLayaWorkerExecutor):
    """One load and one three-candidate choice, using the same Host/watchdog/SQLite path."""

    request_type = PersonalLayaChoiceRequest
    output_type = WorkerOutput

    def preserve_result(self, request, approval, report, status, output_identity):
        from .personal_result import preserve_choice

        return preserve_choice(self, request, approval, report, status, output_identity)

    def validate_output(self, request, result):
        super().validate_output(request, result)
        if result.choice_signal is None or result.model_binding is None:
            raise ValueError("PERSONAL_CHOICE_VERIFICATION_MISSING")
        actual = {(f.path, f.size_bytes, f.sha256) for f in result.model_binding.files}
        expected = {(f.path, f.size_bytes, f.sha256) for f in request.plan.model_files}
        if actual != expected:
            raise ValueError("PERSONAL_CHOICE_MODEL_BINDING_CHANGED")
