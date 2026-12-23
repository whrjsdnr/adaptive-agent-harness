"""Reviewed offline Bridge installation or read-only ABI probe; no execution on import."""

import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(argv, env, timeout=30):
    result = subprocess.run(
        argv, cwd="/work", env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout
    )
    if len(result.stdout) + len(result.stderr) > 8 * 1024**2:
        raise ValueError("BRIDGE_COMMAND_OUTPUT_LIMIT")
    if result.returncode:
        raise ValueError(
            "BRIDGE_COMMAND_FAILED:"
            + json.dumps(
                {
                    "argv": argv,
                    "exit_code": result.returncode,
                    "stdout": result.stdout.decode(errors="replace")[-8192:],
                    "stderr": result.stderr.decode(errors="replace")[-8192:],
                }
            )
        )
    return result.stdout.decode()


PINNED_BRIDGE_SHA256 = "c913a164072ee795bad4f7598d2a8b945e24723e20461cc2941fbbb091980c80"
PINNED_HELP_SHA256 = "f5f0f07f904a8ea2dbcee08231d5c1c7ce1f51521b7b42b22f5f4b3f45c88c19"
PINNED_BRIDGE_VERSION = "1.0.24-1noble.20260920.234644"


def usage_contract(version, binary_sha256, result):
    """Exact observed usage branch, not a blanket acceptance of exit 255."""
    warnings = (
        "ROS_LOCALHOST_ONLY is deprecated but still honored if it is enabled. Use "
        "ROS_AUTOMATIC_DISCOVERY_RANGE and ROS_STATIC_PEERS instead.",
        "'localhost_only' is enabled, 'automatic_discovery_range' and 'static_peers' "
        "will be ignored.",
    )
    stderr_ok = all(
        any(re.fullmatch(r"\[WARN\] \[\d+\.\d+\] \[rcl\]: " + re.escape(w), line) for w in warnings)
        for line in result["stderr"].splitlines()
    )
    return (
        version == PINNED_BRIDGE_VERSION
        and binary_sha256 == PINNED_BRIDGE_SHA256
        and result["exit_code"] == 255
        and hashlib.sha256(result["stdout"].encode()).hexdigest() == PINNED_HELP_SHA256
        and stderr_ok
    )


class ABIJournal:
    """Flush each result to captured stderr before any subsequent command can fail."""

    def __init__(self):
        self.records = []

    def record(self, stage, argv, code, stdout, stderr, started, verdict):
        row = {
            "sequence": len(self.records) + 1,
            "stage": stage,
            "command": argv,
            "exit_code": code,
            "stdout": stdout,
            "stderr": stderr,
            "elapsed_seconds": time.monotonic() - started,
            "verdict": verdict,
        }
        row["evidence_sha256"] = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.records.append(row)
        print("AAH_ABI_EVIDENCE:" + json.dumps(row, sort_keys=True), file=sys.stderr, flush=True)
        return row

    def command(self, argv, env, timeout=30, *, stage=None, accept=None):
        started = time.monotonic()
        stage = stage or (
            "ELF_DT_NEEDED"
            if "readelf" in argv[0]
            else "Dynamic_Loader"
            if "ldd" in argv[0]
            else "Package_Inventory"
            if "dpkg" in argv[0]
            else "Image_CameraInfo_RMW"
            if "_TYPE_SUPPORT" in " ".join(argv)
            else "Gazebo_ROS_Shared_Load"
        )
        try:
            proc = subprocess.run(
                argv,
                cwd="/work",
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            partial_out = getattr(error, "stdout", None) or b""
            partial_err = getattr(error, "stderr", None) or b""
            self.record(
                stage,
                argv,
                None,
                partial_out[:8192].decode(errors="replace"),
                partial_err[:8192].decode(errors="replace") + str(error),
                started,
                "FAILED",
            )
            raise
        out = proc.stdout.decode(errors="replace")
        err = proc.stderr.decode(errors="replace")
        result = {"exit_code": proc.returncode, "stdout": out, "stderr": err}
        bounded = len(proc.stdout) + len(proc.stderr) <= 8 * 1024**2
        ok = bounded and (accept(result) if accept else proc.returncode == 0)
        row = self.record(
            stage,
            argv,
            proc.returncode,
            out if bounded else out[:8192],
            err if bounded else err[:8192],
            started,
            "PASS" if ok else "FAILED",
        )
        if not ok:
            raise ValueError("BRIDGE_ABI_COMMAND_FAILED:" + row["evidence_sha256"])
        return out


def protected_files():
    result = {}
    for root in ("/opt/aah-runtime", "/opt/px4_ros2", "/opt/ros/jazzy"):
        for path in sorted(Path(root).rglob("*")):
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            result[str(path)] = {
                "mode": stat.S_IMODE(info.st_mode),
                "uid": info.st_uid,
                "gid": info.st_gid,
                "symlink": os.readlink(path) if path.is_symlink() else None,
                "sha256": None if path.is_symlink() else digest(path),
            }
    return result


def runtime_library_path(env):
    vendors = sorted(Path("/opt/ros/jazzy/opt").glob("gz_*_vendor/lib"))
    for vendor in vendors:
        if not vendor.resolve().is_relative_to(Path("/opt/ros/jazzy/opt")):
            raise ValueError("BRIDGE_VENDOR_LIBRARY_PATH_ESCAPE")
    paths = [str(x) for x in vendors] + [
        str(x / "x86_64-linux-gnu") for x in vendors if (x / "x86_64-linux-gnu").is_dir()
    ]
    result = ":".join(paths + [env.get("LD_LIBRARY_PATH", "")])
    if any(c.isspace() for c in result):
        raise ValueError("BRIDGE_LIBRARY_PATH_UNSAFE")
    return result


def load_guest_helpers():
    """Load held, hash-verified source bytes; never alter safe-path or sys.path."""
    directory = Path(__file__).absolute().parent
    if directory.is_symlink() or stat.S_IMODE(directory.stat().st_mode) != 0o555:
        raise ValueError("BRIDGE_SUPPORT_DIRECTORY_CONTRACT")
    contract = json.loads((directory / "bridge-loader-contract.json").read_bytes())
    path = directory / "bridge_guest_helpers.py"
    if path.is_symlink():
        raise ValueError("BRIDGE_HELPER_FILE_CONTRACT")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o444
            or before.st_size > 1024**2
        ):
            raise ValueError("BRIDGE_HELPER_FILE_CONTRACT")
        raw = stream.read(1024**2 + 1)
        after = os.fstat(stream.fileno())

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            info.st_nlink,
            info.st_mode,
        )

    if identity(before) != identity(after) or identity(path.lstat()) != identity(before):
        raise ValueError("BRIDGE_HELPER_REPLACED")
    if hashlib.sha256(raw).hexdigest() != contract["helper_sha256"]:
        raise ValueError("BRIDGE_HELPER_SHA_CHANGED")
    spec = importlib.util.spec_from_loader(
        "aah_reviewed_bridge_helpers", loader=None, origin=str(path)
    )
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def validate_mount_contract(mountinfo, mode):
    mounts = {line.split()[4]: set(line.split()[5].split(",")) for line in mountinfo.splitlines()}
    if "ro" not in mounts.get("/opt/harness", set()):
        raise ValueError("BRIDGE_SUPPORT_MOUNT_NOT_READONLY")
    if ("ro" in mounts.get("/", set())) != (mode == "abi"):
        raise ValueError("BRIDGE_ROOTFS_POLICY_MISMATCH")
    if mode == "install" and "ro" not in mounts.get("/opt/bridge-repository", set()):
        raise ValueError("BRIDGE_REPOSITORY_MOUNT_NOT_READONLY")


def import_preflight(mode, lock):
    if os.environ.get("PYTHONSAFEPATH") != "1" or not sys.flags.safe_path:
        raise ValueError("BRIDGE_SAFE_PATH_MUST_REMAIN_ENABLED")
    expected_uid = 65532 if mode == "abi" else 0
    if os.geteuid() != expected_uid or os.getegid() != expected_uid:
        raise ValueError("BRIDGE_STAGE_UID_GID_MISMATCH")
    if Path(__file__).absolute().parent != Path("/opt/harness"):
        raise ValueError("BRIDGE_SUPPORT_PATH_MISMATCH")
    validate_mount_contract(Path("/proc/self/mountinfo").read_text(), mode)
    helpers = load_guest_helpers()
    packages = SimpleNamespace(packages=tuple(SimpleNamespace(**row) for row in lock["packages"]))
    plan = Path("/opt/harness/validated-install-plan.txt").read_text()
    helpers.validate_install_plan(plan, packages)
    return {
        "mode": "import-preflight",
        "stage": mode,
        "import_success": True,
        "PYTHONSAFEPATH": os.environ["PYTHONSAFEPATH"],
        "python_safe_path_flag": sys.flags.safe_path,
        "sys_path": list(sys.path),
        "python_executable": sys.executable,
        "uid": os.geteuid(),
        "gid": os.getegid(),
        "helper_origin": helpers.__file__,
        "helper_sha256": digest(Path(helpers.__file__)),
        "support_mount_readonly": True,
        "rootfs_readonly": mode == "abi",
        "APT_install_invocations": 0,
        "installation_success": False,
    }


def install(lock, env):
    helpers = load_guest_helpers()

    if os.geteuid() != 0:
        raise ValueError("BRIDGE_INSTALL_REQUIRES_ISOLATED_CONTAINER_ROOT")
    status = Path("/var/lib/dpkg/status")
    before = status.read_bytes()
    if hashlib.sha256(before).hexdigest() != lock["actual_status"]["sha256"]:
        raise ValueError("BRIDGE_BASE_STATUS_CHANGED")
    preserved = protected_files()
    repository = Path("/opt/bridge-repository")
    manifest = json.loads((repository / "manifest.json").read_bytes())
    manifest = SimpleNamespace(
        **{**manifest, "packages": tuple(SimpleNamespace(**x) for x in manifest["packages"])}
    )
    helpers.verify_repository(repository, manifest)
    packages = lock["packages"]
    if {
        x.package: (x.version, x.architecture, x.sha256, x.size_bytes) for x in manifest.packages
    } != {
        x["package"]: (x["version"], x["architecture"], x["sha256"], x["size_bytes"])
        for x in packages
    }:
        raise ValueError("BRIDGE_LOCAL_REPOSITORY_NOT_EXACT_LOCK")
    config = helpers.apt_configuration(Path("/work/apt"), repository, status)
    old_rows = helpers.parse_deb822(before)
    (config.parent / "etc/preferences").write_text(
        "\n".join(
            f"Package: {r['Package']}\nPin: version {r['Version']}\nPin-Priority: 1001\n"
            for r in old_rows
        )
    )
    policy = Path("/usr/sbin/policy-rc.d")
    if policy.is_symlink() or policy.exists() and policy.stat().st_nlink != 1:
        raise ValueError("BRIDGE_SERVICE_POLICY_PATH_UNSAFE")
    policy_before = (
        (policy.read_bytes(), stat.S_IMODE(policy.stat().st_mode)) if policy.exists() else None
    )
    try:
        policy.write_text("#!/bin/sh\nexit 101\n")
        policy.chmod(0o755)
        prefix = ["/usr/bin/apt-get", "-c", str(config)]
        run(prefix + ["update"], env)
        suffix = ["--no-remove", "--no-upgrade", "--no-install-recommends", "install"] + [
            f"{p['package']}={p['version']}" for p in packages
        ]
        plan = run(prefix + ["--simulate"] + suffix, env)
        helpers.parse_new_install_plan(plan, before)
        helpers.validate_install_plan(plan, manifest)
        output = run(prefix + ["--yes"] + suffix, env, 180)
        delta = helpers.verify_bridge_installed_delta(before, status.read_bytes(), packages)
    finally:
        if policy_before is None:
            policy.unlink(missing_ok=True)
        else:
            policy.write_bytes(policy_before[0])
            policy.chmod(policy_before[1])
    for name, value in preserved.items():
        path = Path(name)
        info = path.lstat()
        actual = {
            "mode": stat.S_IMODE(info.st_mode),
            "uid": info.st_uid,
            "gid": info.st_gid,
            "symlink": os.readlink(path) if path.is_symlink() else None,
            "sha256": None if path.is_symlink() else digest(path),
        }
        if actual != value:
            raise ValueError("BRIDGE_PROTECTED_RUNTIME_FILE_CHANGED:" + name)
    return {
        "mode": "install",
        "delta": delta,
        "installed_status_sha256": digest(status),
        "installed_status": status.read_text(),
        "runtime_library_path": runtime_library_path(env),
        "preserved_runtime_files": len(preserved),
        "preserved_runtime_manifest_sha256": hashlib.sha256(
            json.dumps(preserved, sort_keys=True).encode()
        ).hexdigest(),
        "plan": plan,
        "install_log_tail": output[-8192:],
    }


def abi(lock, env):
    journal = ABIJournal()
    run = journal.command
    helpers = load_guest_helpers()

    if os.geteuid() != 65532:
        raise ValueError("BRIDGE_ABI_REQUIRES_RUNTIME_UID")
    inventory_started = time.monotonic()
    current = {
        r["Package"]: r for r in helpers.parse_deb822(Path("/var/lib/dpkg/status").read_bytes())
    }
    if len(current) != lock["installed_package_count"] + len(lock["packages"]) or any(
        current.get(r["package"], {}).get("Version") != r["version"]
        or current.get(r["package"], {}).get("Architecture") != r["architecture"]
        or current.get(r["package"], {}).get("Status") != "install ok installed"
        for r in lock["packages"]
    ):
        raise ValueError("BRIDGE_DERIVED_INSTALLED_STATUS_MISMATCH")
    journal.record(
        "Package_Inventory",
        ["python-inline", "parse /var/lib/dpkg/status; compare lock"],
        0,
        json.dumps(
            {
                "installed_packages": len(current),
                "lock_packages": len(lock["packages"]),
                "status_sha256": digest(Path("/var/lib/dpkg/status")),
            }
        ),
        "",
        inventory_started,
        "PASS",
    )
    package_check = run(
        ["/usr/bin/dpkg", "--verify", *[row["package"] for row in lock["packages"]]], env
    )
    if package_check.strip():
        raise ValueError("BRIDGE_INSTALLED_PACKAGE_FILES_CHANGED:" + package_check[:4096])
    listing = run(["/usr/bin/dpkg-query", "-L", "ros-jazzy-ros-gz-bridge"], env).splitlines()
    exe = next(Path(p) for p in listing if p.endswith("/parameter_bridge"))
    libraries = [Path(p) for p in listing if p.endswith(".so") and Path(p).is_file()]
    if not libraries:
        raise ValueError("BRIDGE_SHARED_LIBRARY_MISSING")
    env = {**env, "LD_LIBRARY_PATH": runtime_library_path(env)}
    evidence = []
    for path in [exe, *libraries]:
        headers = run(["/usr/bin/readelf", "-h", "-d", str(path)], env)
        resolution = run(["/usr/bin/ldd", str(path)], env)
        if "ELF64" not in headers or "X86-64" not in headers or "not found" in resolution:
            raise ValueError("BRIDGE_ELF_OR_DEPENDENCY_MISMATCH")
        evidence.append(
            {"path": str(path), "sha256": digest(path), "ELF_DT_NEEDED": headers, "ldd": resolution}
        )
    for library in libraries:
        run(
            [
                "/usr/bin/python3",
                "-B",
                "-c",
                "import ctypes,sys;ctypes.CDLL(sys.argv[1])",
                str(library),
            ],
            env,
        )
    run(
        [
            "/usr/bin/python3",
            "-B",
            "-c",
            "from sensor_msgs.msg import Image,CameraInfo;"
            "Image.__class__.__import_type_support__();CameraInfo.__class__.__import_type_support__();"
            "assert Image.__class__._TYPE_SUPPORT is not None and "
            "CameraInfo.__class__._TYPE_SUPPORT is not None;print('Image CameraInfo PASS')",
        ],
        env,
        stage="Image_CameraInfo_Type_Support",
    )
    types = run(
        [
            "/usr/bin/python3",
            "-B",
            "-c",
            "from rclpy.utilities import get_rmw_implementation_identifier;"
            "print(get_rmw_implementation_identifier())",
        ],
        env,
        stage="RMW",
    )
    if types.strip() != "rmw_fastrtps_cpp":
        raise ValueError("BRIDGE_UNEXPECTED_RMW")
    version = current["ros-jazzy-ros-gz-bridge"]["Version"]
    help_output = run(
        [str(exe), "--help"],
        env,
        10,
        stage="Bridge_Entrypoint",
        accept=lambda result: usage_contract(version, digest(exe), result),
    )
    return {
        "mode": "abi",
        "libraries": evidence,
        "loader": "PASS",
        "RMW_and_Image_CameraInfo": types.strip(),
        "help_exit_code": journal.records[-1]["exit_code"],
        "entrypoint_contract": "PINNED_USAGE_RETURN_MINUS_ONE",
        "entrypoint_binary_sha256": digest(exe),
        "entrypoint_package_version": version,
        "stages": journal.records,
        "help_output": help_output,
        "LD_LIBRARY_PATH": env["LD_LIBRARY_PATH"],
        "installed_status_sha256": digest(Path("/var/lib/dpkg/status")),
        "bridge_traffic_verified": False,
        "installed_package_files": {
            "packages": len(lock["packages"]),
            "dpkg_verify_output": package_check,
            "scope": "dpkg database MD5 checks plus explicit Bridge ELF SHA256; not all-file SHA256",
        },
    }


def main():
    if (
        set(Path("/sys/class/net").iterdir()) != {Path("/sys/class/net/lo")}
        or Path("/var/run/docker.sock").exists()
    ):
        raise ValueError("BRIDGE_ISOLATION_REQUIRED")
    cg = Path("/sys/fs/cgroup")
    if (
        (cg / "memory.max").read_text().strip(),
        (cg / "memory.swap.max").read_text().strip(),
        (cg / "pids.max").read_text().strip(),
        (cg / "cpu.max").read_text().split(),
        os.sched_getaffinity(0),
    ) != ("3221225472", "0", "128", ["200000", "100000"], {0, 1}):
        raise ValueError("BRIDGE_RESOURCE_LIMITS_NOT_ENFORCED")
    lock = json.loads(Path("/opt/harness/lock.json").read_bytes())
    env = {
        **os.environ,
        "HOME": "/work",
        "TMPDIR": "/work",
        "LC_ALL": "C.UTF-8",
        "DEBIAN_FRONTEND": "noninteractive",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if len(sys.argv) != 2 or sys.argv[1] not in {"install", "abi"}:
        raise ValueError("BRIDGE_STAGE_CONTRACT")
    preflight = import_preflight(sys.argv[1], lock)
    contract = json.loads(Path("/opt/harness/bridge-loader-contract.json").read_bytes())
    if contract["intent"] == "IMPORT_PREFLIGHT":
        print(json.dumps(preflight, sort_keys=True))
        return
    if contract["intent"] != "EXECUTE_STAGE":
        raise ValueError("BRIDGE_EXECUTION_INTENT_UNKNOWN")
    result = install(lock, env) if sys.argv[1] == "install" else abi(lock, env)
    result["import_preflight"] = preflight
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
