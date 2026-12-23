"""Trusted stdlib-only guest driver. Package import requires exact opt-in CLI approval.

Executed with pinned Python -I -B -S, after Docker host-config inspection. This file
is copied read-only into the sandbox and bound into the execution approval hash.
"""

import base64
import csv
import errno
import hashlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import threading


def sha(body):
    return hashlib.sha256(body).hexdigest()


def file_sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition, code):
    if not condition:
        raise ValueError(code)


def inventory(root, *, venv_root=None):
    result = {}
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = pathlib.Path(parent) / name
            require(len(result) < 100000, "INSTALLED_FILE_COUNT_LIMIT")
            info = p.lstat()
            relative = p.relative_to(root).as_posix()
            link_root = venv_root or root
            link_relative = (
                p.relative_to(link_root).as_posix() if p.is_relative_to(link_root) else ""
            )
            if stat.S_ISLNK(info.st_mode):
                require(
                    (
                        link_relative in ("bin/python", "bin/python3", "bin/python3.12")
                        and str(p.resolve()) == params["interpreter"]
                    )
                    or (
                        link_relative == "lib64"
                        and os.readlink(p) == "lib"
                        and p.resolve() == link_root / "lib"
                    ),
                    "UNEXPECTED_INSTALLED_LINK",
                )
                result[relative] = {"link": os.readlink(p), "origin": "UV_SCAFFOLD"}
            elif stat.S_ISREG(info.st_mode):
                require(info.st_nlink == 1, "INSTALLED_HARDLINK")
                require(info.st_size <= params["output_bytes"], "INSTALLED_FILE_LIMIT")
                result[relative] = {"sha256": file_sha(p), "size_bytes": info.st_size}
            else:
                require(stat.S_ISDIR(info.st_mode), "UNEXPECTED_INSTALLED_FILE_TYPE")
    return result


def command(argv, report, stage):
    # Never publish raw uv output: package metadata/errors can contain credentials.
    process = subprocess.Popen(
        argv,
        cwd=params["output"],
        env=params["environment"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    streams = [{"size_bytes": 0, "sha256": None}, {"size_bytes": 0, "sha256": None}]

    def drain(pipe, index):
        digest = hashlib.sha256()
        with pipe:
            while chunk := pipe.read(8192):
                digest.update(chunk)
                streams[index]["size_bytes"] += len(chunk)
        streams[index]["sha256"] = digest.hexdigest()

    threads = [
        threading.Thread(target=drain, args=(p, i))
        for i, p in enumerate((process.stdout, process.stderr))
    ]
    for t in threads:
        t.start()
    exit_code = process.wait()
    for t in threads:
        t.join()
    report["commands"].append(
        {"stage": stage, "exit_code": exit_code, "stdout": streams[0], "stderr": streams[1]}
    )
    require(exit_code == 0, "UV_" + stage + "_FAILED")


def verify_installed(venv, scaffold, layouts, prior, helpers):
    after = inventory(venv)
    for name, item in prior.items():
        require(name in after and after[name] == item, "PREVIOUS_BATCH_FILE_CHANGED")
    expected = {}
    scripts = {}
    directories = {}
    for layout in layouts:
        for item in layout["files"]:
            expected[item["destination"]] = item
        for item in layout["console_scripts"]:
            scripts[item["destination"]] = item
        directories[layout["dist_info"]] = layout
    interpreter = str(venv / "bin/python")
    origins = {}
    for name, item in expected.items():
        require(name in after, "INSTALLED_PAYLOAD_MISSING")
        if item["mode"] == "EXACT":
            require(after[name].get("sha256") == item["sha256"], "INSTALLED_PAYLOAD_MISMATCH")
        else:
            body = helpers["strip_python_header"]((venv / name).read_bytes(), interpreter)
            require(sha(body) == item["tail_sha256"], "INSTALLED_SCRIPT_BODY_CHANGED")
        origins[name] = "WHEEL" if item["mode"] == "EXACT" else "WHEEL_SHEBANG_REWRITTEN"
    for name, item in scripts.items():
        require(name in after, "CONSOLE_SCRIPT_MISSING")
        helpers["validate_console"](
            (venv / name).read_bytes(), interpreter, item["module"], item["attribute"]
        )
        origins[name] = "UV_CONSOLE_SCRIPT_STATICALLY_VERIFIED_NOT_EXECUTED"
    for name, item in after.items():
        if name in scaffold:
            require(item == scaffold[name], "UV_SCAFFOLD_CHANGED")
            origins[name] = "UV_SCAFFOLD"
        elif name in origins:
            pass
        elif name == ".lock":
            require(
                item.get("sha256") == sha(b"") and item.get("size_bytes") == 0,
                "UNEXPECTED_UV_LOCK_CONTENT",
            )
            origins[name] = "UV_METADATA"
        else:
            relative = pathlib.PurePosixPath(name)
            require(
                relative.parent.as_posix() in directories
                and relative.name in ("RECORD", "INSTALLER", "REQUESTED", "uv_cache.json"),
                "UNEXPECTED_INSTALLED_FILE",
            )
            if relative.name == "INSTALLER":
                require((venv / name).read_bytes() in (b"uv", b"uv\n"), "UNEXPECTED_INSTALLER")
            elif relative.name == "REQUESTED":
                require((venv / name).read_bytes() == b"", "UNEXPECTED_REQUESTED_METADATA")
            origins[name] = "UV_METADATA"
    for directory, layout in directories.items():
        record = venv / layout["record_destination"]
        # RECORD may address relocated files, but only this Wheel's approved inventory.
        allowed = {f["destination"] for f in layout["files"]} | {
            f["destination"] for f in layout["console_scripts"]
        }
        allowed |= {
            name
            for name in after
            if str(pathlib.PurePosixPath(name).parent) == directory
            and origins[name] == "UV_METADATA"
        }
        recorded = set()
        for row in csv.reader(io.StringIO(record.read_text())):
            require(len(row) == 3, "INVALID_INSTALLED_RECORD")
            rel, encoded, size = row
            require(
                not pathlib.PurePosixPath(rel).is_absolute() and "\\" not in rel,
                "INSTALLED_RECORD_ESCAPE",
            )
            path = (record.parent.parent / rel).resolve()
            require(
                path.is_relative_to(venv) and path.is_file() and not path.is_symlink(),
                "INSTALLED_RECORD_ESCAPE",
            )
            name = path.relative_to(venv).as_posix()
            require(name in allowed and name not in recorded, "INSTALLED_RECORD_UNAPPROVED_FILE")
            recorded.add(name)
            if path == record:
                require(encoded == size == "", "INVALID_RECORD_SELF_HASH")
            else:
                require(
                    encoded.startswith("sha256=")
                    and size == str(path.stat().st_size)
                    and base64.urlsafe_b64encode(bytes.fromhex(file_sha(path))).decode().rstrip("=")
                    == encoded.removeprefix("sha256="),
                    "INSTALLED_RECORD_HASH_MISMATCH",
                )
        require(
            set(f["destination"] for f in layout["files"])
            | set(f["destination"] for f in layout["console_scripts"])
            | {layout["record_destination"]}
            <= recorded,
            "INSTALLED_RECORD_INCOMPLETE",
        )
    manifest = {name: item | {"origin": origins[name]} for name, item in after.items()}
    return after, manifest


def execute(report):
    output = pathlib.Path(params["output"])
    # Only the pinned runtime and supplied read-only inputs are admitted.
    require(sys.version.split()[0] == "3.12.14", "RUNTIME_VERSION_MISMATCH")
    require(str(pathlib.Path(sys.executable)) == params["interpreter"], "RUNTIME_PATH_MISMATCH")
    require(sys.base_prefix == params["runtime_prefix"], "RUNTIME_PREFIX_MISMATCH")
    for p in sys.path:
        require(p.startswith(params["runtime_prefix"] + "/"), "RUNTIME_SYS_PATH_ESCAPE")
    for path, expected in params["input_hashes"].items():
        p = pathlib.Path(path)
        require(
            not p.is_symlink() and p.is_file() and p.stat().st_nlink == 1, "INPUT_FILE_TYPE_CHANGED"
        )
        require(file_sha(p) == expected, "GUEST_INPUT_HASH_CHANGED")
    maps = pathlib.Path("/proc/self/maps").read_text()
    loaded = sorted(
        {line.split()[-1] for line in maps.splitlines() if line.split()[-1].startswith("/")}
    )
    report["loaded_library_paths"] = loaded
    require(
        all(
            p in params["input_hashes"]
            or p == str(pathlib.Path("/lib64/ld-linux-x86-64.so.2").resolve())
            for p in loaded
        ),
        "UNPINNED_LOADED_LIBRARY",
    )
    namespaces = {name: os.readlink("/proc/self/ns/" + name) for name in params["host_namespaces"]}
    isolation = {name: namespaces[name] != host for name, host in params["host_namespaces"].items()}
    require(
        all(isolation[n] for n in ("pid", "net", "mnt", "ipc", "uts")),
        "NAMESPACE_ISOLATION_NOT_ENFORCED",
    )
    report["namespaces"] = namespaces
    report["namespace_isolation"] = isolation
    user_ns = os.readlink("/proc/self/ns/user")
    distinct = user_ns != params["host_user_namespace"]
    require(distinct or not params["require_distinct_user_namespace"], "USER_NAMESPACE_REQUIRED")
    readonly_checks = {}
    for path in (params["runtime_prefix"], params["wheelhouse"]):
        probe = pathlib.Path(path) / "forbidden-install-write-probe"
        try:
            with probe.open("xb") as stream:
                stream.write(b"blocked")
        except OSError as exc:
            readonly_checks[path] = exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM)
        else:
            probe.unlink()
            readonly_checks[path] = False
    require(all(readonly_checks.values()), "INSTALL_INPUT_WRITE_NOT_BLOCKED")
    require(
        not any(pathlib.Path(p).exists() for p in params["protected_paths"]),
        "ORIGINAL_SOURCE_OR_MODELS_VISIBLE",
    )
    report["input_write_denials"] = readonly_checks
    report["original_source_models_not_exposed"] = True
    report.update(
        runtime={
            "version": sys.version.split()[0],
            "executable": sys.executable,
            "sys_path": sys.path,
            "loaded_libraries": loaded,
        },
        user_namespace="DISTINCT" if distinct else "SHARED",
        uid=os.getuid(),
        gid=os.getgid(),
    )
    # statvfs and mount options attest hard capacity, not an installed-size estimate.
    fs = os.statvfs(output)
    require(fs.f_frsize * fs.f_blocks == params["output_bytes"], "DISK_QUOTA_NOT_ENFORCED")
    report["output_capacity_bytes"] = fs.f_frsize * fs.f_blocks
    report["disk_exhaustion_verified"] = False
    if params["verify_disk_exhaustion"]:
        probe = output / "disk-limit-probe"
        probe.mkdir()
        count = 0
        try:
            while count <= params["output_bytes"]:
                with (probe / str(count)).open("wb", buffering=0) as stream:
                    for _ in range(16):
                        count += stream.write(b"x" * 65536)
        except OSError as exc:
            require(exc.errno == errno.ENOSPC, "UNEXPECTED_DISK_PROBE_FAILURE")
            report["disk_exhaustion_verified"] = True
        finally:
            for entry in probe.iterdir():
                entry.unlink()
            probe.rmdir()
        require(report["disk_exhaustion_verified"], "DISK_LIMIT_NOT_ENFORCED")
    command(params["commands"][0], report, "CREATE_EMPTY_VENV")
    venv = output / "venv"
    site = venv / "lib/python3.12/site-packages"
    initial = inventory(venv)
    # No startup exceptions: quarantine only uv's exact, reviewed single-line hook.
    hook = site / "_virtualenv.pth"
    module = site / "_virtualenv.py"
    report["quarantined_uv_files"] = {}
    for p in site.rglob("*.pth"):
        require(p == hook and file_sha(p) == params["uv_hook_sha256"], "UNAPPROVED_GENERATED_PTH")
    if hook.exists():
        require(module.is_file() and not module.is_symlink(), "UV_HOOK_MODULE_MISSING")
        quarantine = output / "quarantine"
        quarantine.mkdir()
        for p in (hook, module):
            report["quarantined_uv_files"][p.name] = file_sha(p)
            p.rename(quarantine / p.name)
    require(not list(site.rglob("*.pth")), "STARTUP_CODE_NOT_BLOCKED")
    before = inventory(venv)
    helpers = {}
    exec(
        compile(pathlib.Path("/driver/files.py").read_bytes(), "/driver/files.py", "exec"), helpers
    )
    layouts = {layout["name"]: layout for layout in params["layouts"]}
    batches = params["batches"] or [dict(index=1, names=list(layouts), argv=params["commands"][1])]
    completed = []
    previous = before
    report["batches"] = []
    for batch in batches:
        # Re-inventory before each invocation; never accept drift between batches.
        require(inventory(venv) == previous, "BETWEEN_BATCH_STATE_CHANGED")
        entry = dict(index=batch["index"], names=batch["names"], status="STARTED")
        report["batches"].append(entry)
        try:
            command(
                batch["argv"],
                report,
                "INSTALL_PINNED_WHEELS"
                if not params["batches"]
                else "INSTALL_BATCH_" + str(batch["index"]),
            )
            require(not list(site.rglob("*.pth")), "UNAPPROVED_INSTALLED_PTH")
            completed.extend(layouts[name] for name in batch["names"])
            previous, after = verify_installed(venv, before, completed, previous, helpers)
            entry.update(
                status="VERIFIED",
                inventory=after,
                manifest_sha256=sha(json.dumps(after, sort_keys=True).encode()),
                file_count=len(after),
            )
        except Exception:
            entry["status"] = "FAILED"
            raise
    # No .pth remains; normal isolated startup can now attest venv prefix/path.
    code = (
        "import json,sys; print(json.dumps({'version':sys.version.split()[0],"
        "'prefix':sys.prefix,'base_prefix':sys.base_prefix,'path':sys.path}))"
    )
    attestation = subprocess.run(
        [str(venv / "bin/python"), "-I", "-B", "-c", code],
        env=params["environment"],
        cwd=output,
        capture_output=True,
        check=True,
        timeout=10,
    )
    attested = json.loads(attestation.stdout)
    require(
        attested["version"] == "3.12.14"
        and attested["prefix"] == str(venv)
        and attested["base_prefix"] == params["runtime_prefix"]
        and all(
            p.startswith(params["runtime_prefix"] + "/") or p.startswith(str(venv) + "/")
            for p in attested["path"]
        ),
        "INSTALLED_SYS_PATH_ESCAPE",
    )
    require(
        "include-system-site-packages = false" in (venv / "pyvenv.cfg").read_text(),
        "EXISTING_SITE_PACKAGES_ENABLED",
    )
    if params.get("cli_validation", False):
        run_cli_checks(venv, report)
    report.update(
        installation_passed=True,
        inventory=after,
        attestation=attested,
        initial_uv_scaffold_files=len(initial),
        installed_bytes=sum(e.get("size_bytes", 0) for e in after.values()),
        persistent_environment_created=False,
    )


def run_cli_checks(venv, report):
    import tempfile

    namespace = {}
    exec(
        compile(
            pathlib.Path("/driver/cli_checks.py").read_bytes(), "/driver/cli_checks.py", "exec"
        ),
        namespace,
    )
    plan = namespace["cli_check_plan"](str(venv))
    script = venv / "bin/aah"
    require(script.is_file() and not script.is_symlink(), "CLI_SCRIPT_MISSING")
    require(
        script.read_bytes().splitlines()[0] == ("#!" + str(venv / "bin/python")).encode(),
        "CLI_SHEBANG_MISMATCH",
    )
    before = inventory(pathlib.Path(params["output"]), venv_root=venv)
    observations = []
    for argv in plan["commands"]:
        with (
            tempfile.TemporaryFile(dir=params["output"]) as stdout,
            tempfile.TemporaryFile(dir=params["output"]) as stderr,
        ):
            done = subprocess.run(
                argv,
                cwd=params["output"],
                env=params["environment"],
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                timeout=plan["per_command_timeout_seconds"],
                check=False,
            )
            size, error_size = stdout.tell(), stderr.tell()
            require(
                size <= plan["stdout_limit_bytes"] and error_size <= plan["stdout_limit_bytes"],
                "CLI_OUTPUT_LIMIT",
            )
            stdout.seek(0)
            body = stdout.read(plan["stdout_limit_bytes"])
        row = dict(
            argv=argv,
            exit_code=done.returncode,
            timeout=False,
            truncated=False,
            state_files_unchanged=inventory(pathlib.Path(params["output"]), venv_root=venv)
            == before,
            stdout_sha256=sha(body),
            stdout_bytes=size,
            stderr_bytes=error_size,
        )
        if not observations:
            row["metadata"] = json.loads(body)
        observations.append(row)
        require(done.returncode == 0, "CLI_HELP_OR_IMPORT_FAILED")
        require(row["state_files_unchanged"], "CLI_CHECK_STATE_MUTATION")
    namespace["validate_cli_observations"](plan, observations)
    metadata = observations[0]["metadata"]
    require(
        metadata.get("base_prefix") == params["runtime_prefix"]
        and all(
            p.startswith(str(venv) + "/") or p.startswith(params["runtime_prefix"] + "/")
            for p in metadata.get("sys_path", [])
        )
        and bool(metadata.get("sys_path")),
        "CLI_SYS_PATH_ESCAPE",
    )
    report["cli_observations"] = observations
    report["cli_validation_passed"] = True


if __name__ == "__main__":
    params = json.loads(pathlib.Path("/backend/config.json").read_text())
    os.environ.clear()
    os.environ.update(params["environment"])
    # Shared DockerBuildSandbox's actual-enforcement preamble, unchanged apart from output path.
    report = {}
    exec(compile(pathlib.Path("/driver/probe.py").read_bytes(), "/driver/probe.py", "exec"))
    report["commands"] = []
    report["installation_passed"] = False
    try:
        execute(report)
    except Exception as exc:
        code = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        # Only bounded, machine-defined codes; no arbitrary paths/content/exceptions.
        report["error_code"] = code if code.isupper() and len(code) < 128 else "INSTALLATION_FAILED"
    cg = pathlib.Path("/sys/fs/cgroup")
    events = dict(line.split() for line in (cg / "memory.events").read_text().splitlines())
    report["memory_oom_kills"] = int(events.get("oom_kill", "0"))
    report["resource_usage"] = {
        "memory_peak_bytes": int((cg / "memory.peak").read_text())
        if (cg / "memory.peak").exists()
        else None,
        "cpu_usage_usec": int(
            dict(line.split() for line in (cg / "cpu.stat").read_text().splitlines()).get(
                "usage_usec", "0"
            )
        ),
    }
    print(json.dumps(report))
