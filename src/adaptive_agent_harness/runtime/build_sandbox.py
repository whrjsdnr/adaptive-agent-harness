"""Pinned local Docker only. No image build/pull, host backend execution or installs."""

import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.harness._utils import read_regular

from .docker import DockerCLI, RuntimeFailure

PEP517_CODE = (
    "import sys; sys.path.insert(0, '/backend'); "
    "import hatchling.build; print(hatchling.build.build_wheel('/output'))"
)
PEP517_ARGV = ("/usr/local/bin/python3", "-I", "-B", "-S", "-c", PEP517_CODE)


# Always starts with -S. Only the explicit trial branch processes a .pth.
DRIVER = r"""
import base64, errno, json, os, pathlib, platform, resource, socket, stat, subprocess, sys, threading
mode, expected = sys.argv[1], json.loads(sys.argv[2])
resource.setrlimit(resource.RLIMIT_AS, (expected['address_space_bytes'], expected['address_space_bytes']))
def read(path): return pathlib.Path(path).read_text().strip()
def denied(path):
    try:
        with open(path, 'wb') as f: f.write(b'probe')
    except OSError as e:
        return e.errno in (errno.EROFS, errno.EACCES, errno.EPERM)
    return False
checks = {
 'nonroot': os.geteuid() == 10001,
 'source_readable': os.access('/source', os.R_OK | os.X_OK),
 'backend_readable': os.access('/backend', os.R_OK | os.X_OK),
 'backend_executable': mode != 'build' or os.access('/backend/uv-build', os.R_OK | os.X_OK),
 'driver_readable': os.access('/driver/runner.py', os.R_OK),
 'source_readonly': denied('/source/probe-forbidden'),
 'backend_readonly': denied('/backend/probe-forbidden'),
 'driver_readonly': denied('/driver/probe-forbidden'),
 'root_readonly': denied('/etc/probe-forbidden'),
 'tmp_readonly': denied('/tmp/probe-forbidden'),
 'no_shared_memory_write': not pathlib.Path('/dev/shm').exists() or denied('/dev/shm/probe-forbidden'),
 'no_docker_socket': not pathlib.Path('/var/run/docker.sock').exists(),
 'no_capabilities': int(next(l.split()[1] for l in read('/proc/self/status').splitlines() if l.startswith('CapEff:')), 16) == 0,
 'no_new_privileges': next(l.split()[1] for l in read('/proc/self/status').splitlines() if l.startswith('NoNewPrivs:')) == '1',
 'memory': int(read('/sys/fs/cgroup/memory.max')) == expected['ram_bytes'],
 'swap': read('/sys/fs/cgroup/memory.swap.max') == '0',
 'pids': int(read('/sys/fs/cgroup/pids.max')) == expected['pids'],
 'python': sys.version.split()[0] == expected['python_version'],
 'platform': sys.platform == 'linux' and platform.machine() == 'x86_64',
 'fsize': resource.getrlimit(resource.RLIMIT_FSIZE)[0] == expected['output_bytes'],
 'cpu_time': resource.getrlimit(resource.RLIMIT_CPU)[0] == expected['cpu_seconds'],
 'address_space': resource.getrlimit(resource.RLIMIT_AS)[0] == expected['address_space_bytes'],
}
quota, period = read('/sys/fs/cgroup/cpu.max').split()
checks['cpu_quota'] = quota != 'max' and abs(int(quota)/int(period)-expected['cpu_cores']) < 0.00001
checks['network_interfaces'] = sorted(p.name for p in pathlib.Path('/sys/class/net').iterdir()) == ['lo']
with socket.socket() as s:
    s.settimeout(1)
    try: s.connect(('192.0.2.1', 9)); checks['network_connect'] = False
    except OSError as e: checks['network_connect'] = e.errno in (errno.ENETUNREACH,errno.EACCES,errno.EPERM)
pathlib.Path('/output/tmp').mkdir(exist_ok=True)
pathlib.Path('/output/probe').write_text('writable'); pathlib.Path('/output/probe').unlink()
checks['output_writable'] = True
report = {'probe': checks, 'probe_passed': all(checks.values()), 'mode': mode, 'python_version': sys.version.split()[0]}
if mode == 'hatchling':
    separate = os.readlink('/proc/self/ns/user') != expected['host_user_namespace']
    report['separate_user_namespace_observed'] = separate
    if expected.get('reviewed_product_policy'):
        checks['product_user_namespace_policy'] = True
    else:
        checks['separate_user_namespace'] = separate
    report['probe_passed'] = all(checks.values())
if not report['probe_passed']:
    print(json.dumps(report)); sys.exit(70)
if mode in ('build', 'hatchling'):
    buffers=[bytearray(),bytearray()]; truncated=[False,False]
    def drain(pipe, n):
        with pipe:
            while True:
                b=pipe.read(8192)
                if not b: break
                left=max(0, expected['log_bytes']-len(buffers[n]))
                buffers[n].extend(b[:left]);truncated[n] |= len(b)>left
    command = ['/backend/uv-build','build-wheel','/output']
    if mode == 'hatchling':
        command = ['/usr/local/bin/python3','-I','-B','-S','-c',expected['pep517_code']]
    p=subprocess.Popen(command,cwd='/source',stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    threads=[threading.Thread(target=drain,args=(p.stdout,0)),threading.Thread(target=drain,args=(p.stderr,1))]
    for t in threads:t.start()
    p.wait()
    for t in threads:t.join()
    report['memory_oom_kills'] = int(dict(l.split() for l in read('/sys/fs/cgroup/memory.events').splitlines()).get('oom_kill', '0'))
    report.update(backend_exit_code=p.returncode,stdout=bytes(buffers[0]).decode(errors='replace'),stderr=bytes(buffers[1]).decode(errors='replace'),logs_truncated=any(truncated))
    files=[p for p in pathlib.Path('/output').iterdir() if p.name!='tmp']
    if p.returncode==0 and len(files)==1 and files[0].suffix=='.whl':
        fd=os.open(files[0],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            info=os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size>expected['output_bytes']:raise RuntimeError('INVALID_WHEEL_OUTPUT')
            body=f.read(expected['output_bytes']+1)
        if len(body)>expected['output_bytes']:raise RuntimeError('WHEEL_OUTPUT_LIMIT')
        report.update(filename=files[0].name,wheel_base64=base64.b64encode(body).decode())
elif mode=='trial':
    import collections, site, contextlib, io
    def names():return [getattr(x,'__module__',type(x).__module__)+'.'+getattr(x,'__name__',type(x).__name__) for x in sys.meta_path]
    before=collections.Counter(names())
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        site.addsitedir('/backend')
    after=collections.Counter(names())
    report.update(meta_path_added=sorted((after-before).elements()),meta_path_removed=sorted((before-after).elements()))
    report.update(stdout=stdout.getvalue()[:expected['log_bytes']],stderr=stderr.getvalue()[:expected['log_bytes']])
print(json.dumps(report))
"""


def implementation_hash() -> str:
    h = hashlib.sha256()
    for path in (Path(__file__), Path(__file__).with_name("docker.py")):
        h.update(path.read_bytes())
    return h.hexdigest()


def create_staging_directory(root: Path, relative: Path) -> Path:
    """Make only private attempt's input copies guest-readable despite caller umask.

    Keep the attempt/managed parents private. Use directory descriptors so a
    symlink substitution cannot redirect chmod onto an original source directory.
    This never changes the process umask or the original input permissions.
    """
    if (
        relative.is_absolute()
        or not relative.parts
        or relative.parts[0] not in {"source", "backend", "driver", "readonly"}
        or any(p in {".", ".."} for p in relative.parts)
    ):
        raise ValueError("UNSAFE_STAGING_DIRECTORY")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(root, flags)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("PRIVATE_STAGING_ROOT_REQUIRED")
        for part in relative.parts:
            try:
                os.mkdir(part, mode=0o700, dir_fd=descriptor)
            except FileExistsError:
                pass
            child = os.open(part, flags, dir_fd=descriptor)
            try:
                if os.fstat(child).st_uid != os.geteuid():
                    raise ValueError("UNSAFE_STAGING_DIRECTORY")
                os.fchmod(child, 0o755)
                if stat.S_IMODE(os.fstat(child).st_mode) != 0o755:
                    raise ValueError("STAGING_PERMISSIONS_NOT_ENFORCED")
            except BaseException:
                os.close(child)
                raise
            os.close(descriptor)
            descriptor = child
    finally:
        os.close(descriptor)
    return root / relative


class DockerBuildSandbox:
    def __init__(self, *, cli_factory=None):
        self.cli_factory = cli_factory

    def run(
        self, root: Path, spec: BuildSandbox, mode: str, *, product_plan=None, product_approval=None
    ) -> dict:
        """Trusted fixed driver probes actual enforcement before invoking any backend."""
        spec = BuildSandbox.model_validate_json(spec.model_dump_json())
        deadline = time.monotonic() + spec.timeout_seconds
        if os.geteuid() == 0 or mode not in ("probe", "build", "trial", "hatchling"):
            raise ValueError("UNPRIVILEGED_FIXED_SANDBOX_OPERATION_REQUIRED")
        if product_plan is not None:
            from adaptive_agent_harness.porting.trusted_product import (
                validate_authority,
                validate_staged_source,
            )

            validate_authority(product_plan, product_approval)
            pinned = product_plan.sandbox.model_dump(mode="json")
            actual = spec.model_dump(mode="json")
            for field in ("created_at", "timeout_seconds"):
                pinned.pop(field, None)
                actual.pop(field, None)
            if (
                mode != "hatchling"
                or pinned != actual
                or spec.timeout_seconds > product_plan.sandbox.timeout_seconds
            ):
                raise ValueError("PRODUCT_SANDBOX_SCOPE_MISMATCH")
            validate_staged_source(product_plan, root / "source")
        elif product_approval is not None:
            raise ValueError("PRODUCT_PLAN_REQUIRED")
        self.preflight(root, spec)
        driver = create_staging_directory(root, Path("driver"))
        (driver / "runner.py").write_text(DRIVER)
        (driver / "runner.py").chmod(0o444)
        name = "aah-build-" + uuid4().hex
        args = [
            "create",
            "--pull=never",
            "--name",
            name,
            "--label",
            "org.adaptive-harness.secure-build=" + name,
            "--network=none",
            "--ipc=none",
            "--user=" + spec.user,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--read-only",
            "--no-healthcheck",
            "--log-driver=none",
            "--pids-limit=" + str(spec.pids),
            "--cpus=" + str(spec.cpu_cores),
            "--memory=" + str(spec.ram_bytes),
            "--memory-swap=" + str(spec.ram_bytes),
            "--ulimit",
            f"cpu={spec.cpu_seconds}:{spec.cpu_seconds}",
            "--ulimit",
            f"fsize={spec.output_bytes}:{spec.output_bytes}",
            "--tmpfs",
            f"/output:rw,noexec,nosuid,nodev,size={spec.output_bytes},uid=10001,gid=10001,mode=0700",
            "--workdir=/source",
            "--entrypoint=/usr/local/bin/python3",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            "--env=TMPDIR=/output/tmp",
            "--env=HOME=/output",
            "--env=PYTHONPATH=",
            "--env=PYTHONNOUSERSITE=1",
        ]
        mounts = {"source": "/source", "backend": "/backend", "driver": "/driver"}
        for directory, destination in mounts.items():
            source = str((root / directory).absolute())
            if any(c in source for c in (",", "\n")):
                raise ValueError("UNSAFE_SANDBOX_MOUNT")
            args += ["--mount", f"type=bind,src={source},dst={destination},readonly"]
        expected = spec.model_dump(mode="json")
        if product_plan is not None:
            expected["reviewed_product_policy"] = product_plan.product_policy_sha256
        if mode == "hatchling":
            expected["host_user_namespace"] = os.readlink("/proc/self/ns/user")
            expected["pep517_code"] = PEP517_CODE
        args += [
            spec.image_id,
            "-I",
            "-B",
            "-S",
            "/driver/runner.py",
            mode,
            json.dumps(expected),
        ]
        return self.execute_container(root, spec, args, mounts, name, deadline)

    def preflight(self, root: Path, spec: BuildSandbox) -> None:
        """Shared pinned-tool/image/cgroup check; never builds or pulls an image."""
        binary, _ = read_regular(
            Path(spec.docker_binary).parent, Path(spec.docker_binary).name, 256 * 1024**2
        )
        if hashlib.sha256(binary).hexdigest() != spec.docker_sha256:
            raise ValueError("DOCKER_TOOL_HASH_CHANGED")
        cli = (getattr(self, "cli_factory", None) or DockerCLI)(
            spec.endpoint, binary=spec.docker_binary
        )
        info = cli.preflight()
        if spec.ram_bytes > info.get("MemTotal", 0) or spec.cpu_cores > info.get("NCPU", 0):
            raise ValueError("BUILD_RESOURCES_EXCEED_DAEMON_CAPACITY")
        if (
            info.get("CgroupVersion") != "2"
            or info.get("Warnings")
            or "name=seccomp,profile=builtin" not in info.get("SecurityOptions", [])
        ):
            raise ValueError("CGROUP_ENFORCEMENT_NOT_CONFIRMED")
        image = json.loads(cli.command(["image", "inspect", spec.image_id], cwd=root).stdout)[0]
        if (
            image["Id"] != spec.image_id
            or image["Config"].get("Volumes")
            or image.get("Os") != "linux"
            or image.get("Architecture") != "amd64"
        ):
            raise ValueError("UNTRUSTED_BUILD_IMAGE")
        if any(
            e.split("=", 1)[0] not in ("PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256")
            for e in image["Config"].get("Env", [])
        ):
            raise ValueError("UNREVIEWED_IMAGE_ENVIRONMENT")

    def execute_container(
        self,
        root: Path,
        spec: BuildSandbox,
        args: list[str],
        mounts: dict[str, str],
        name: str,
        deadline: float,
        *,
        output_limit: int | None = None,
        mount_sources: dict[str, str] | None = None,
        owned_cleanup: bool = False,
    ) -> dict:
        """Trusted adapters supply fixed drivers; common inspection and forced cleanup."""
        cli = (getattr(self, "cli_factory", None) or DockerCLI)(
            spec.endpoint, binary=spec.docker_binary
        )
        created = False
        report = {}
        policy_verified = False
        created_id = None
        try:
            creation = cli.command(args, cwd=root)
            if owned_cleanup:
                candidate = creation.stdout.decode().strip()
                if re.fullmatch(r"[a-f0-9]{64}", candidate):
                    created_id = candidate
                else:
                    raise ValueError("SANDBOX_CONTAINER_ID_UNKNOWN")
            created = True
            identity = created_id if owned_cleanup else name
            observed = cli.inspect(identity)
            host, config = observed["HostConfig"], observed["Config"]
            if mount_sources is not None:
                report["observed_installation_config"] = {
                    "mount_sources": {
                        m["Destination"]: m["Source"] for m in observed.get("Mounts", [])
                    },
                    "tmpfs": host.get("Tmpfs"),
                    "entrypoint": config.get("Entrypoint"),
                    "env_keys": sorted(x.split("=", 1)[0] for x in config.get("Env", [])),
                }
            if not (
                host.get("NetworkMode") == "none"
                and host.get("IpcMode") == "none"
                and host.get("ReadonlyRootfs") is True
                and host.get("Privileged") is False
                and not host.get("CapAdd")
                and host.get("CapDrop") == ["ALL"]
                and "no-new-privileges:true" in host.get("SecurityOpt", [])
                and host.get("NanoCpus") == round(spec.cpu_cores * 1e9)
                and host.get("Memory") == spec.ram_bytes
                and host.get("MemorySwap") == spec.ram_bytes
                and host.get("PidsLimit") == spec.pids
                and config.get("User") == spec.user
                and observed.get("Image") == spec.image_id
                and len(observed.get("Mounts", [])) == len(mounts)
                and all(
                    not m["RW"]
                    and m["Type"] == "bind"
                    and m["Destination"] in mounts.values()
                    and (
                        mount_sources is None or mount_sources.get(m["Destination"]) == m["Source"]
                    )
                    for m in observed["Mounts"]
                )
            ):
                raise ValueError("SANDBOX_POLICY_NOT_ENFORCED")
            if mount_sources is not None:
                # New installation adapter also binds environment/entrypoint and tmpfs exactly.
                def option(prefix):
                    return [a[len(prefix) :] for a in args if a.startswith(prefix)]

                actual_env = dict(x.split("=", 1) for x in config.get("Env", []))
                requested_env = dict(x.split("=", 1) for x in option("--env="))
                if (
                    any(actual_env.get(k) != v for k, v in requested_env.items())
                    or set(actual_env)
                    - set(requested_env)
                    - {"GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256"}
                    or config.get("Entrypoint") != option("--entrypoint=")
                    or host.get("Tmpfs") != dict(x.split(":", 1) for x in option("--tmpfs="))
                ):
                    raise ValueError("INSTALLATION_SANDBOX_CONFIG_CHANGED")
            policy_verified = True
            raw = cli.command(
                ["start", "--attach", identity],
                cwd=root,
                timeout=max(0.1, deadline - time.monotonic()),
                limit=output_limit or spec.output_bytes * 2 + spec.log_bytes * 2 + 65536,
                allow_nonzero=True,
            )
            state = cli.inspect(identity)["State"]
            report.update(
                container_exit_code=state["ExitCode"],
                oom_killed=state.get("OOMKilled", False),
                running=state["Running"],
            )
            if raw.truncated or state["Running"]:
                raise ValueError("SANDBOX_OUTPUT_OR_STATE_UNKNOWN")
            # The fixed driver's enforcement failure exits 70 before any backend.
            # Preserve its real checks instead of losing them as generic stderr.
            if state["ExitCode"] in (0, 70):
                report.update(json.loads(raw.stdout))
                if state["ExitCode"] == 70 and (
                    report.get("probe_passed") or "backend_exit_code" in report
                ):
                    raise ValueError("INVALID_ENFORCEMENT_FAILURE_REPORT")
                if report.get("memory_oom_kills", 0) > 0:
                    report["oom_killed"] = True
            else:
                report.update(
                    error_code="SANDBOX_PROCESS_FAILED", stderr=raw.stderr.decode(errors="replace")
                )
        except ValueError as exc:
            if mount_sources is None:
                raise
            report.update(
                error_code=str(exc) if str(exc).isupper() else "SANDBOX_VALIDATION_FAILED"
            )
        except RuntimeFailure as exc:
            report.update(
                error_code=exc.code,
                timeout=exc.code == "COMMAND_TIMEOUT",
                stderr=exc.cause[: spec.log_bytes],
            )
        finally:
            # Even a failed create may have created a container; remove by our unique name.
            try:
                target = created_id if owned_cleanup else name
                removed = None
                if target is not None:
                    removed = cli.command(
                        ["rm", "--force", "--volumes", target], cwd=root, allow_nonzero=True
                    )
                query = (
                    "id=" + created_id if owned_cleanup and created_id else "name=^/" + name + "$"
                )
                remaining = cli.command(["ps", "--all", "--quiet", "--filter", query], cwd=root)
            except RuntimeFailure:
                raise RuntimeFailure(
                    "SANDBOX_CLEANUP_UNKNOWN", "Container removal could not be confirmed"
                ) from None
            report["cleanup_verified"] = not remaining.stdout.strip()
            if (created or owned_cleanup) and (
                not report["cleanup_verified"] or (removed is not None and removed.truncated)
            ):
                raise ValueError("SANDBOX_CLEANUP_UNKNOWN")
        report["host_policy_verified"] = policy_verified
        return report
