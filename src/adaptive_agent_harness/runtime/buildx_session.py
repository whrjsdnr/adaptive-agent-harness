"""Official Buildx session client with pinned local OCI input and deny-first source policy."""

import hashlib
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread, Timer
from uuid import UUID

from adaptive_agent_harness.contracts.build_session import DevBuildSessionScope
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

BUILDX_VERSION = "v0.30.1"
BUILDX_SHA256 = "c37114fcd034025ec68e224657c8a5a850df472ded3ddcbca75ad3a7ebb9710d"
BUILDX_BYTES = 71069880


def stream_local_image_archive(
    image_id: str,
    output: Path,
    *,
    deadline: float,
    bytes_per_second: int = 8 * 1024**2,
    maximum_bytes: int = 4 * 1024**3,
    sync_interval_bytes: int | None = None,
    release_synced_cache: bool = False,
    diagnostics: bool = False,
) -> dict:
    """Rate-limit an immutable local image GET. No pull/build/container endpoints.

    Run in an owned child so the independent controller can cancel without waiting
    for this socket, fsync, or Audit I/O. A failed partial file remains quarantined.
    """
    if (
        not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
        or not 0 < bytes_per_second <= 8 * 1024**2
        or (sync_interval_bytes is not None and not 1024**2 <= sync_interval_bytes <= 64 * 1024**2)
        or (release_synced_cache and sync_interval_bytes is None)
    ):
        raise ValueError("LOCAL_IMAGE_EXPORT_SCOPE_INVALID")
    no_symlink_ancestors(output)
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.settimeout(5)
    connection = http.client.HTTPConnection("localhost")

    def cancel():
        try:
            stream.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = Timer(max(0, deadline - time.monotonic()), cancel)
    timer.daemon = True
    timer.start()
    started = time.monotonic()
    io_timings = []
    io_summary = {}

    def measured(stage, operation):
        if not diagnostics:
            return operation()
        begin, cpu = time.monotonic(), time.thread_time()
        try:
            return operation()
        finally:
            end = time.monotonic()
            row = dict(
                stage=stage,
                start=begin,
                end=end,
                seconds=end - begin,
                thread_cpu_seconds=time.thread_time() - cpu,
            )
            io_timings.append(row)
            del io_timings[:-32]
            summary = io_summary.setdefault(stage, dict(count=0, seconds=0, maximum_seconds=0))
            summary["count"] += 1
            summary["seconds"] += row["seconds"]
            summary["maximum_seconds"] = max(summary["maximum_seconds"], row["seconds"])

    try:
        stream.connect("/var/run/docker.sock")
        connection.sock = stream
        connection.request("GET", "/v1.52/images/" + image_id + "/get")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("LOCAL_IMAGE_EXPORT_HTTP_STATUS:" + str(response.status))
        size = 0
        synced_bytes = 0
        incremental_sync_count = 0
        incremental_sync_max_seconds = 0.0
        cache_released_bytes = 0
        digest = hashlib.sha256()
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as target:
            while block := response.read(65536):
                size += len(block)
                if size > maximum_bytes or time.monotonic() >= deadline:
                    raise ValueError("LOCAL_IMAGE_EXPORT_SIZE_OR_TIME_LIMIT")
                measured("archive_write", lambda: target.write(block))
                digest.update(block)
                if sync_interval_bytes is not None and size - synced_bytes >= sync_interval_bytes:
                    measured("archive_flush", target.flush)
                    before_incremental_sync = time.monotonic()
                    measured("archive_incremental_fsync", lambda: os.fsync(target.fileno()))
                    after_incremental_sync = time.monotonic()
                    incremental_sync_count += 1
                    incremental_sync_max_seconds = max(
                        incremental_sync_max_seconds,
                        after_incremental_sync - before_incremental_sync,
                    )
                    if release_synced_cache and hasattr(os, "posix_fadvise"):
                        measured(
                            "archive_cache_return",
                            lambda synced_bytes=synced_bytes, size=size: os.posix_fadvise(
                                target.fileno(),
                                synced_bytes,
                                size - synced_bytes,
                                os.POSIX_FADV_DONTNEED,
                            ),
                        )
                        cache_released_bytes += size - synced_bytes
                    synced_bytes = size
                    if after_incremental_sync >= deadline:
                        raise TimeoutError("LOCAL_IMAGE_EXPORT_SYNC_DEADLINE")
                due = started + size / bytes_per_second
                measured(
                    "archive_rate_wait",
                    lambda due=due: time.sleep(
                        max(0, min(due - time.monotonic(), max(0, deadline - time.monotonic())))
                    ),
                )
            measured("archive_flush", target.flush)
            before_sync = time.monotonic()
            measured("archive_final_fsync", lambda: os.fsync(target.fileno()))
            synced = time.monotonic()
        if synced >= deadline:
            raise TimeoutError("LOCAL_IMAGE_EXPORT_DEADLINE")
        return dict(
            bytes=size,
            sha256=digest.hexdigest(),
            elapsed_seconds=synced - started,
            fsync_seconds=synced - before_sync,
            rate_limit_bytes_per_second=bytes_per_second,
            incremental_sync_count=incremental_sync_count,
            incremental_sync_max_seconds=incremental_sync_max_seconds,
            synced_cache_released_bytes=cache_released_bytes,
            io_summary=io_summary,
            latest_io_timings=io_timings,
        )
    except BaseException as error:
        if diagnostics:
            error.export_io_timing = dict(summary=io_summary, latest=io_timings)
        raise
    finally:
        timer.cancel()
        connection.close()
        stream.close()


def local_source_policy(digest: str) -> dict:
    if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
        raise ValueError("BUILDX_BASE_DIGEST_INVALID")
    # BuildKit: the last matching ALLOW/DENY rule wins. Numeric enum values are
    # the pinned source-policy protobuf contract consumed by encoding/json.
    return {
        "version": 1,
        "rules": [
            {"action": 1, "selector": {"identifier": "*", "match_type": 0}},
            {"action": 0, "selector": {"identifier": "local://context", "match_type": 1}},
            {"action": 0, "selector": {"identifier": "local://dockerfile", "match_type": 1}},
            {
                "action": 0,
                "selector": {"identifier": "^oci-layout://.+@" + digest + "$", "match_type": 2},
            },
        ],
    }


def verify_buildx_binary(scope: DevBuildSessionScope) -> Path:
    if scope.buildx_path is None or scope.buildx_sha256 != BUILDX_SHA256:
        raise ValueError("APPROVED_BUILDX_CLIENT_PIN_REQUIRED")
    path = Path(scope.buildx_path)
    if not path.is_absolute() or not path.is_relative_to(Path(scope.project_root) / "artifacts"):
        raise ValueError("BUILDX_CLIENT_PATH_DENIED")
    raw, mode = read_regular(path.parent, path.name, 80 * 1024**2, reject_hardlinks=True)
    if (
        len(raw) != BUILDX_BYTES
        or hashlib.sha256(raw).hexdigest() != BUILDX_SHA256
        or raw[:6] != b"\x7fELF\x02\x01"
        or raw[18:20] != b"\x3e\x00"
        or mode & 0o022
        or not mode & 0o100
        or path.stat().st_uid != os.getuid()
    ):
        raise ValueError("BUILDX_CLIENT_INTEGRITY_OR_MODE_INVALID")
    return path


def bounded_command(argv: list[str], *, cwd: Path, env: dict, timeout: float) -> dict:
    """Control-plane output goes to bounded private temporary files, not the observer."""
    if timeout <= 0:
        raise TimeoutError("BUILDX_CONTROL_DEADLINE")
    with tempfile.TemporaryFile(dir=cwd) as out, tempfile.TemporaryFile(dir=cwd) as err:
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            end = time.monotonic() + timeout
            while process.poll() is None:
                if time.monotonic() >= end:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if max(os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size) > 2**20:
                    process.kill()
                    process.wait(timeout=1)
                    raise ValueError("BUILDX_CONTROL_OUTPUT_LIMIT")
                time.sleep(0.01)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)
            raise
        if max(out.tell(), err.tell()) > 2**20:
            raise ValueError("BUILDX_CONTROL_OUTPUT_LIMIT")
        out.seek(0)
        err.seek(0)
        if process_group_members(process.pid):
            raise ValueError("BUILDX_CONTROL_DESCENDANTS_REMAIN")
        return dict(returncode=process.returncode, stdout=out.read(), stderr=err.read())


class BuildxSessionClient:
    def __init__(self, scope: DevBuildSessionScope, config_root: Path, *, command=bounded_command):
        self.scope, self.config_root, self.command = scope, config_root, command
        self.binary = Path(scope.buildx_path) if scope.buildx_path else None
        no_symlink_ancestors(config_root)
        if not config_root.is_relative_to(Path(scope.test_root)):
            raise ValueError("BUILDX_CONFIG_SCOPE_DENIED")
        self.env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "HOME": str(config_root),
            "DOCKER_HOST": "unix:///var/run/docker.sock",
            "DOCKER_CONFIG": str(config_root / "docker"),
            "BUILDX_CONFIG": str(config_root / "buildx"),
            "BUILDX_NO_DEFAULT_ATTESTATIONS": "1",
            "BUILDX_GIT_INFO": "0",
            "BUILDX_METADATA_PROVENANCE": "disabled",
            "DOCKER_BUILDKIT": "1",
        }

    def query(self, args: list[str], *, timeout=2) -> bytes:
        result = self.command(
            [str(self.binary), "--builder", "default", *args],
            cwd=self.config_root,
            env=self.env,
            timeout=timeout,
        )
        if result["returncode"]:
            detail = result["stderr"].decode(errors="replace")[:512].strip()
            raise ValueError("BUILDX_CONTROL_FAILED:" + detail)
        return result["stdout"]

    def preflight(self) -> dict:
        verify_buildx_binary(self.scope)
        self.config_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in ("docker", "buildx"):
            (self.config_root / name).mkdir(mode=0o700, exist_ok=True)
        version = self.query(["version"]).decode()
        if BUILDX_VERSION not in version:
            raise ValueError("BUILDX_VERSION_CHANGED")
        # v0.30.1 inspect has no --format flag. Parse the pinned client's
        # C-locale fields strictly; never accept a remote driver or endpoint.
        raw = self.query(["inspect", "default"], timeout=5).decode()
        drivers = re.findall(r"^Driver:\s*(\S+)\s*$", raw, re.M)
        endpoints = re.findall(r"^Endpoint:\s*(\S+)\s*$", raw, re.M)
        statuses = re.findall(r"^Status:\s*(\S+)\s*$", raw, re.M)
        versions = re.findall(r"^BuildKit version:\s*(\S+)\s*$", raw, re.M)
        if (
            drivers != ["docker"]
            or not endpoints
            or any(v not in {"default", "unix:///var/run/docker.sock"} for v in endpoints)
            or statuses != ["running"] * len(endpoints)
            or versions != ["v0.26.2"] * len(endpoints)
        ):
            raise ValueError("BUILDX_LOCAL_DOCKER_DRIVER_REQUIRED")
        return dict(
            client_version=version.strip(),
            driver="docker",
            remote_builders=False,
            buildkit_version="v0.26.2",
        )

    def build_argv(self, plan: dict, output: Path) -> tuple[list[str], dict]:
        run = str(UUID(plan["run_id"]))
        if output != Path(plan["output_root"]) or output.parent != Path(self.scope.test_root):
            raise ValueError("BUILDX_OUTPUT_SCOPE_INVALID")
        if plan.get("base_oci_root") != self.scope.base_oci_root:
            raise ValueError("BUILDX_OCI_SCOPE_CHANGED")
        if plan.get("buildx_sha256") != self.scope.buildx_sha256:
            raise ValueError("BUILDX_CLIENT_SCOPE_CHANGED")
        root = Path(self.scope.base_oci_root)
        no_symlink_ancestors(root)
        # The exact FROM is overridden by a client OCI content store. Registry
        # fallback is additionally denied by the supplied source policy.
        reference = plan["base_reference"]
        if not reference.endswith("@sha256:" + self.scope.base_image_id):
            raise ValueError("BUILDX_BASE_REFERENCE_CHANGED")
        policy = output / "source-policy.json"
        fd = os.open(policy, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(local_source_policy("sha256:" + self.scope.base_image_id), stream)
        env = {**self.env, "EXPERIMENTAL_BUILDKIT_SOURCE_POLICY": str(policy)}
        argv = [
            str(self.binary),
            "--builder",
            "default",
            "build",
            "--network=none",
            "--platform=linux/amd64",
            "--pull=false",
            "--provenance=false",
            "--sbom=false",
            "--progress=rawjson",
            "--load",
            "--file",
            "Dockerfile.runtime",
            "--tag",
            "aah-px4-runtime:" + run,
            "--metadata-file",
            str(output / "build-metadata.json"),
            "--build-context",
            reference + "=oci-layout://" + str(root) + "@sha256:" + self.scope.base_image_id,
            "--build-arg",
            "BUILDKIT_BUILD_NAME=aah-" + run,
        ]
        for key, value in sorted(plan["image_labels"].items()):
            argv += ["--label", key + "=" + value]
        return argv + [self.scope.context_root], env

    def terminal_history(self, plan: dict, started: str, *, timeout=2) -> dict | None:
        name = "aah-" + str(UUID(plan["run_id"]))
        template = '{{if eq .Name "' + name + '"}}{{json .}}{{end}}'
        # ls JSON uses lower-case keys and a qualified ref; inspect on the
        # selected local driver takes the bare ref and returns upper-case keys.
        # v0.30.1 does not support a startedAt filter.
        raw = self.query(["history", "ls", "--no-trunc", "--format", template], timeout=timeout)
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if len(rows) != 1 or rows[0].get("name") != name:
            return None
        full_ref = rows[0].get("ref", "")
        if not re.fullmatch(r"default/default/[a-z0-9]{1,64}", full_ref):
            return None
        ref = full_ref.rsplit("/", 1)[1]
        record = json.loads(
            self.query(["history", "inspect", "--format", "json", ref], timeout=timeout)
        )
        labels = {row["Name"]: row["Value"] for row in record.get("Labels", [])}
        if (
            record.get("Name") != name
            or record.get("Ref") != ref
            or record.get("Status") not in {"completed", "failed", "canceled"}
            or not record.get("StartedAt")
            or not record.get("CompletedAt")
            or any(labels.get(k) != v for k, v in plan["image_labels"].items())
        ):
            return None
        begin = datetime.fromisoformat(record["StartedAt"])
        end = datetime.fromisoformat(record["CompletedAt"])
        expected_start = datetime.fromisoformat(started)
        if (
            begin.tzinfo is None
            or end.tzinfo is None
            or expected_start.tzinfo is None
            or begin < expected_start
            or end < begin
        ):
            return None

        return record


class BuildxOwnedJob:
    """Owned native client context cancellation; daemon terminal proof is separate."""

    def __init__(self, client: BuildxSessionClient, plan: dict, output: Path):
        self.client, self.plan, self.output = client, plan, output
        self.process = None
        self.record = None
        self.error = None
        self.pid_starttime = None
        self.descendants_clear = False
        self.finished_monotonic = None
        self.thread = Thread(target=self._run, daemon=True, name="buildx-" + plan["run_id"])

    def _run(self):
        try:
            argv, env = self.client.build_argv(self.plan, self.output)
            started = datetime.now(UTC).isoformat()
            with (
                (self.output / "build.stdout").open("xb") as out,
                (self.output / "build.stderr").open("xb") as err,
            ):
                self.process = subprocess.Popen(
                    argv,
                    cwd=self.client.scope.context_root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
                self.pid_starttime = self._identity()
                while self.process.poll() is None:
                    if (
                        max(os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size)
                        > 16 * 1024**2
                    ):
                        self._signal(signal.SIGINT)
                        raise ValueError("BUILDX_STREAM_LIMIT_EXCEEDED")
                    time.sleep(0.02)
                self.process.wait()
            self.descendants_clear = not process_group_members(self.process.pid)
            self.finished_monotonic = time.monotonic()
            self.record = self.client.terminal_history(self.plan, started)
        except BaseException as error:
            self.error = type(error).__name__ + ":" + str(error)[:256]

    def _identity(self):
        raw = Path(f"/proc/{self.process.pid}/stat").read_text()
        return int(raw[raw.rfind(")") + 2 :].split()[19])

    def start(self):
        self.thread.start()

    def alive(self):
        return self.thread.is_alive() or bool(self.process and self.process.poll() is None)

    def terminal(self):
        return bool(
            not self.alive()
            and self.record
            and self.process
            and self.process.returncode is not None
            and self.descendants_clear
        )

    def success(self):
        return bool(
            self.terminal()
            and self.process.returncode == 0
            and self.record["Status"] == "completed"
        )

    def _signal(self, sig):
        if self.process and self.process.poll() is None:
            if self.pid_starttime is None or self._identity() != self.pid_starttime:
                raise ValueError("BUILDX_PID_IDENTITY_CHANGED")
            self.process.send_signal(sig)

    def cancel(self, timeout):
        self._signal(signal.SIGINT)
        self.thread.join(timeout=max(0, timeout))
        return self.terminal()

    def close_transport(self):
        self._signal(signal.SIGKILL)


def process_group_members(group: int) -> list[int]:
    """Read-only residual check; access errors are never proof of cleanup."""
    members = []
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            raw = (path / "stat").read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue
        fields = raw[raw.rfind(")") + 2 :].split()
        if int(fields[2]) == group:
            members.append(int(path.name))
    return members


def observe_owned_process(
    process,
    *,
    deadline: float,
    cleanup_seconds: float,
    observe,
    archive: Path | None = None,
    maximum_bytes: int = 4 * 1024**3,
) -> dict:
    """Observe an already owned Popen child; cleanup never calls the Audit sink.

    Keep the first observation error separate from termination errors. Signals are
    restricted to this unreaped child; residual descendants quarantine the result.
    """
    started = time.monotonic()
    first_failure = None
    errors = []
    try:
        while process.poll() is None:
            observe()
            if time.monotonic() >= deadline:
                raise TimeoutError("OWNED_PROCESS_DEADLINE")
            candidates = (
                []
                if archive is None
                else [archive, *archive.parent.glob(".tmp-" + archive.name + "*")]
            )
            if sum(p.stat().st_size for p in candidates if p.exists()) > maximum_bytes:
                raise ValueError("OWNED_EXPORT_SIZE_LIMIT")
            time.sleep(0.02)
        if process.wait() != 0:
            raise ValueError("OWNED_PROCESS_EXIT_FAILED")
    except Exception as error:
        first_failure = dict(type=type(error).__name__, reason=str(error))
    finally:
        cleanup_start = time.monotonic()
        cleanup_deadline = cleanup_start + max(0, cleanup_seconds)
        # Popen owns the unreaped child, so its PID cannot be reused before wait().
        if process.poll() is None:
            for method in ("terminate", "kill"):
                try:
                    getattr(process, method)()
                    allowance = max(0, cleanup_deadline - time.monotonic())
                    if method == "terminate":
                        allowance = min(allowance, cleanup_seconds / 2)
                    process.wait(timeout=allowance)
                    break
                except Exception as error:
                    errors.append(dict(stage=method, type=type(error).__name__, reason=str(error)))
        try:
            descendants = process_group_members(process.pid)
            verified = process.poll() is not None and not descendants
        except Exception as error:
            descendants, verified = None, False
            errors.append(dict(stage="descendants", type=type(error).__name__, reason=str(error)))
        cleanup_end = time.monotonic()
        if cleanup_end > cleanup_deadline:
            verified = False
    return dict(
        first_failure=first_failure,
        cleanup_errors=errors,
        descendants=descendants,
        cleanup_verified=verified,
        returncode=process.poll(),
        timings=dict(
            started=started,
            cleanup_started=cleanup_start,
            cleanup_finished=cleanup_end,
            total_seconds=cleanup_end - started,
            docker_exit_check_seconds=cleanup_end - cleanup_start,
        ),
    )
