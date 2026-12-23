"""Inert Docker fixture only. Never imports Setuptools, SOC, SDKs or models."""

import codecs
import hashlib
import importlib.util
import json
import os
import resource
import sys
from pathlib import Path


def main():
    resource.setrlimit(resource.RLIMIT_AS, (536870912, 536870912))
    expected = json.loads(Path("/driver/fixture.json").read_bytes())
    module_path = Path("/driver/read_boundary.py")
    assert hashlib.sha256(module_path.read_bytes()).hexdigest() == expected["implementation_sha256"]
    sys.path.insert(0, "/driver")
    from read_boundary import ReadBoundary

    sys.path.pop(0)
    files = {p: tuple(v) for p, v in expected["files"].items()}
    boundary = ReadBoundary(files)
    active = {"value": False}

    def audit(event, args):
        if active["value"]:
            if event.startswith("socket.") or event in {"subprocess.Popen", "os.fork", "os.system"}:
                raise PermissionError("FIXTURE_PROCESS_NETWORK_FORBIDDEN")
            boundary.audit(event, args)

    sys.addaudithook(audit)
    active["value"] = True
    checks = {}
    try:
        checks["runtime_read"] = Path("/source/value.txt").read_bytes() == b"fixture"
        checks["hook_read"] = Path("/source/inert_hook.txt").read_bytes() == b"no executable hook"

        def search(name):
            if name != "manifest_fixture_utf8":
                return None
            spec = importlib.util.spec_from_file_location(
                "fixture_codec", "/source/fixture_codec.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.getregentry()

        codecs.register(search)
        try:
            checks["codec_lazy_load"] = (
                codecs.decode(b"\xef\xbb\xbffixture", "manifest_fixture_utf8") == "fixture"
            )
        finally:
            codecs.unregister(search)
        for label, path in [
            ("external", "/etc/passwd"),
            ("traversal", "/source/../etc/passwd"),
            ("symlink", "/source/linked.txt"),
            ("hardlink", "/source/hardlinked.txt"),
            ("hash", "/source/changed.txt"),
        ]:
            try:
                Path(path).read_bytes()
            except OSError:
                checks[label + "_denied"] = True
            else:
                checks[label + "_denied"] = False
        try:
            Path("/source/value.txt").write_bytes(b"bad")
        except OSError:
            checks["write_denied"] = True
        else:
            checks["write_denied"] = False
    finally:
        active["value"] = False
    checks.update(
        nonroot=os.geteuid() == os.getegid() == 10001,
        root_readonly=bool(os.statvfs("/").f_flag & os.ST_RDONLY),
        source_readonly=bool(os.statvfs("/source").f_flag & os.ST_RDONLY),
        driver_readonly=bool(os.statvfs("/driver").f_flag & os.ST_RDONLY),
        pids16=Path("/sys/fs/cgroup/pids.max").read_text().strip() == "16",
        memory512MiB=Path("/sys/fs/cgroup/memory.max").read_text().strip() == "536870912",
        cpu1=Path("/sys/fs/cgroup/cpu.max").read_text().split() == ["100000", "100000"],
        network_none=sorted(p.name for p in Path("/sys/class/net").iterdir()) == ["lo"],
    )
    print(json.dumps({"checks": checks, "events": boundary.events, "passed": all(checks.values())}))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
