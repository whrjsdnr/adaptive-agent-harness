"""Reviewed, offline container guest. Importing this module performs no work."""

import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def installed(raw):
    result = {}
    for paragraph in raw.decode().split("\n\n"):
        fields = dict(
            line.split(": ", 1)
            for line in paragraph.splitlines()
            if ": " in line and not line.startswith(" ")
        )
        if fields.get("Status") == "install ok installed":
            result[fields["Package"]] = (fields["Version"], fields["Architecture"])
    return result


def verify_delta(before, after, packages):
    expected = {p["package"]: (p["version"], p["architecture"]) for p in packages}
    if set(before) & set(expected) or len(expected) != 25:
        raise ValueError("INSTALL_NOT_25_NEW_PACKAGES")
    if after != before | expected:
        raise ValueError("INSTALL_BASE_CHANGED_OR_CLOSURE_MISMATCH")


def apt_configuration(state, repository, status):
    state.mkdir()
    for name in (
        "etc/parts",
        "etc/preferences.d",
        "lists/partial",
        "cache/archives/partial",
        "log",
    ):
        (state / name).mkdir(parents=True)
    (state / "etc/sources.list").write_text(
        f"deb [arch=amd64 signed-by={repository}/repository-key.gpg] {repository.as_uri()} ./\n"
    )
    config = state / "apt.conf"
    config.write_text(
        f'Dir::Etc "{state}/etc";\nDir::Etc::main "-";\n'
        f'Dir::Etc::parts "{state}/etc/parts";\n'
        'Dir::Etc::sourcelist "sources.list";\nDir::Etc::sourceparts "-";\n'
        f'Dir::State "{state}";\nDir::State::lists "{state}/lists";\n'
        f'Dir::State::status "{status}";\nDir::Cache "{state}/cache";\n'
        f'Dir::Log "{state}/log";\nAPT::Architecture "amd64";\n'
        'APT::Architectures { "amd64"; };\nAcquire::Languages "none";\n'
        'Acquire::Check-Valid-Until "true";\nAcquire::AllowInsecureRepositories "false";\n'
        'APT::Get::AllowUnauthenticated "false";\n'
    )
    return config


def main():
    if os.environ.get("AAH_PHASE13_BUILD_ONLY") != "1" or os.geteuid() != 0:
        raise ValueError("ISOLATED_REVIEWED_BUILD_CONTAINER_REQUIRED")
    prepared = Path("/opt/aah-input/prepared")
    binding = json.loads(Path("/opt/aah-binding/checkpoint.json").read_bytes())
    if set(Path("/sys/class/net").iterdir()) != {Path("/sys/class/net/lo")}:
        raise ValueError("NETWORK_NONE_REQUIRED")
    if Path("/var/run/docker.sock").exists():
        raise ValueError("DOCKER_SOCKET_FORBIDDEN_IN_GUEST")
    cgroup = Path("/sys/fs/cgroup")
    if (
        (cgroup / "memory.max").read_text().strip() != "3221225472"
        or (cgroup / "memory.swap.max").read_text().strip() != "0"
        or (cgroup / "pids.max").read_text().strip() != "128"
        or (cgroup / "cpu.max").read_text().split() != ["200000", "100000"]
        or os.sched_getaffinity(0) != {0, 1}
    ):
        raise ValueError("BUILD_RESOURCE_LIMIT_MISMATCH")
    out = Path("/work/gst-camera")
    out.mkdir(parents=True, exist_ok=False)
    evidence = out / "evidence"
    evidence.mkdir()
    deadline = time.monotonic() + 600
    env = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": str(out),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "DEBIAN_FRONTEND": "noninteractive",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    commands = []

    def run(argv, label, seconds=120):
        stdout, stderr = evidence / (label + ".stdout"), evidence / (label + ".stderr")
        commands.append(argv)
        with stdout.open("xb") as output, stderr.open("xb") as errors:
            process = subprocess.Popen(
                argv, cwd=out, env=env, stdout=output, stderr=errors, start_new_session=True
            )
            end = min(deadline, time.monotonic() + seconds)
            try:
                while process.poll() is None:
                    if time.monotonic() >= end:
                        raise TimeoutError(label)
                    if stdout.stat().st_size + stderr.stat().st_size > 16 * 1024**2:
                        raise ValueError("COMMAND_OUTPUT_LIMIT:" + label)
                    time.sleep(0.05)
                if process.returncode:
                    raise ValueError("COMMAND_FAILED:" + label + ":" + str(process.returncode))
            finally:
                # Include descendants even if the direct child already exited.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=2)
        return stdout.read_text()

    spec = importlib.util.spec_from_file_location("reviewed_helpers", prepared / "helpers.py")
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    packages = binding["packages"]
    manifest = SimpleNamespace(packages=tuple(SimpleNamespace(**p) for p in packages))
    receipt = {"status": "FAILED", "review_sha256": binding["review_sha256"], "commands": commands}
    try:
        repository = Path("/opt/aah-input/repository")
        for relative, digest in binding["repository_hashes"].items():
            path = repository / relative
            if path.is_symlink() or sha(path) != digest:
                raise ValueError("REPOSITORY_INPUT_CHANGED:" + relative)
        for relative, digest in binding["source_hashes"].items():
            if sha(Path("/opt/aah-input/source") / relative) != digest:
                raise ValueError("SOURCE_CHANGED:" + relative)
        run(
            [
                "/usr/bin/gpgv",
                "--keyring",
                str(repository / "repository-key.gpg"),
                str(repository / "InRelease"),
            ],
            "local-repository-signature",
        )
        for row in packages:
            path = repository / "pool" / (row["sha256"] + ".deb")
            if path.stat().st_size != row["size_bytes"] or sha(path) != row["sha256"]:
                raise ValueError("DEB_CHANGED:" + row["package"])
        status = Path("/var/lib/dpkg/status")
        if sha(status) != binding["base_status_sha256"]:
            raise ValueError("BASE_DPKG_STATUS_CHANGED")
        before = installed(status.read_bytes())
        state = out / "apt"
        config = apt_configuration(state, repository, status)
        (state / "etc/preferences").write_text(
            "\n".join(
                f"Package: {name}\nPin: version {version}\nPin-Priority: 1001\n"
                for name, (version, _) in sorted(before.items())
            )
        )
        # Prevent maintainer scripts from starting services in this isolated image.
        Path("/usr/sbin/policy-rc.d").write_text("#!/bin/sh\nexit 101\n")
        Path("/usr/sbin/policy-rc.d").chmod(0o755)
        prefix = ["/usr/bin/apt-get", "-c", str(config)]
        run(prefix + ["update"], "apt-local-index")  # file:// only, Network none
        suffix = ["--no-remove", "--no-install-recommends", "install"] + [
            f"{p['package']}={p['version']}" for p in packages
        ]
        plan = run(prefix + ["--simulate"] + suffix, "apt-plan")
        if re.search(r"^Inst \S+ \[", plan, re.MULTILINE):
            raise ValueError("APT_UPGRADE_FORBIDDEN")
        helpers.validate_install_plan(plan, manifest)
        run(prefix + ["--yes"] + suffix, "apt-install", 180)
        verify_delta(before, installed(status.read_bytes()), packages)
        (evidence / "installed-status").write_bytes(status.read_bytes())
        build = out / "build"
        query = build / ".cmake/api/v1/query"
        query.mkdir(parents=True)
        (query / "codemodel-v2").touch()
        run(
            [
                "/usr/bin/cmake",
                "-S",
                str(prepared),
                "-B",
                str(build),
                "-DCMAKE_BUILD_TYPE=Release",
                "-DCMAKE_SKIP_RPATH=ON",
            ],
            "cmake-configure",
        )
        graph = helpers.read_plugin_codemodel(build / ".cmake/api/v1/reply", camera_only=True)
        closure = helpers.validate_plugin_graph(graph, camera_only=True)
        (evidence / "dependency-graph.json").write_text(
            json.dumps({"graph": graph, "closure": closure})
        )
        run(
            [
                "/usr/bin/cmake",
                "--build",
                str(build),
                "--target",
                "GstCameraSystem",
                "--parallel",
                "2",
            ],
            "cmake-build",
            300,
        )
        plugin = build / "gstreamer/libGstCameraSystem.so"
        raw = plugin.read_bytes()
        if (raw[:6], raw[16:20]) != (b"\x7fELF\x02\x01", b"\x03\x00\x3e\x00"):
            raise ValueError("ELF_AMD64_SHARED_REQUIRED")
        dynamic = run(["/usr/bin/readelf", "--dynamic", "--wide", str(plugin)], "elf-dynamic")
        symbols = run(["/usr/bin/readelf", "--dyn-syms", "--wide", str(plugin)], "elf-symbols")
        if not any("GzPluginHook" in line and " UND " not in line for line in symbols.splitlines()):
            raise ValueError("GAZEBO_REGISTRATION_SYMBOL_MISSING")
        if b"custom::GstCameraSystem" not in raw or re.search(r"\((?:RUNPATH|RPATH)\)", dynamic):
            raise ValueError("GAZEBO_ALIAS_OR_RPATH_INVALID")
        for family, major in (("sim", "8"), ("sensors", "8"), ("transport", "13"), ("plugin", "2")):
            for found in re.findall(r"libgz-" + family + r"(\d+)", dynamic):
                if found != major:
                    raise ValueError("GAZEBO_ABI_MISMATCH:" + family)
        resolved = run(["/usr/bin/ldd", "-r", str(plugin)], "ldd-relocations")
        if "not found" in resolved or "undefined symbol" in resolved:
            raise ValueError("PLUGIN_SHARED_LIBRARY_UNRESOLVED")
        run(
            [
                "/usr/bin/python3",
                "-I",
                "-B",
                "-c",
                "import ctypes,os; ctypes.CDLL(" + repr(str(plugin)) + ", mode=os.RTLD_NOW)",
            ],
            "loader-now",
            15,
        )
        exports = out / "exports"
        exports.mkdir()
        exported = exports / plugin.name
        exported.write_bytes(raw)
        exported.chmod(0o755)
        if sha(exported) != sha(plugin):
            raise ValueError("IN_CONTAINER_EXPORT_HASH_MISMATCH")
        receipt.update(
            status="GST_CAMERA_PLUGIN_BUILT_LOADER_CHECKED",
            packages_installed=25,
            upgrades=0,
            removals=0,
            closure=closure,
            exports={plugin.name: {"bytes": len(raw), "sha256": sha(exported)}},
            actual_gazebo_execution=False,
        )
    except Exception as error:
        receipt["failure"] = {"type": type(error).__name__, "reason": str(error)}
        raise
    finally:
        receipt["cgroup_before_guest_exit"] = {
            name: (cgroup / name).read_text()
            for name in ("cpu.stat", "memory.peak", "memory.events", "pids.peak")
            if (cgroup / name).exists()
        }
        receipt["cpu_final_after_container_exit"] = None
        (out / "receipt.json").write_text(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
