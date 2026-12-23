"""Explicit opt-in only; fixed local image, inert codec and file fixtures, no hook."""

import encodings
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from adaptive_agent_harness.runtime import read_boundary
from adaptive_agent_harness.runtime.docker import DockerCLI

pytestmark = pytest.mark.observer_fixture
IMAGE = "sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1"


def test_actual_inert_read_boundary_and_lazy_codec(tmp_path):
    assert os.geteuid() != 0
    source, driver = tmp_path / "source", tmp_path / "driver"
    source.mkdir()
    driver.mkdir()
    files = {}
    bodies = {
        "value.txt": b"fixture",
        "inert_hook.txt": b"no executable hook",
        "fixture_codec.py": (Path(encodings.__file__).parent / "utf_8_sig.py").read_bytes(),
        "changed.txt": b"changed",
        "hardlinked.txt": b"linked",
        "linked.txt": b"symlink target",
    }
    for name, body in bodies.items():
        p = source / name
        p.write_bytes(body)
        p.chmod(0o444)
        files["/source/" + name] = (
            hashlib.sha256(b"before" if name == "changed.txt" else body).hexdigest(),
            len(body),
            "HOOK" if name == "inert_hook.txt" else "RUNTIME",
        )
    (source / "linked.txt").unlink()
    (source / "linked.txt").symlink_to("value.txt")
    os.link(source / "hardlinked.txt", source / "alias.txt")
    implementation = Path(read_boundary.__file__).read_bytes()
    (driver / "read_boundary.py").write_bytes(implementation)
    fixture = Path(__file__).parents[1] / "fixtures/observer_read_case.py"
    (driver / "fixture.py").write_bytes(fixture.read_bytes())
    (driver / "fixture.json").write_text(
        json.dumps(
            {"files": files, "implementation_sha256": hashlib.sha256(implementation).hexdigest()}
        )
    )
    for p in driver.iterdir():
        p.chmod(0o444)
    source.chmod(0o755)
    driver.chmod(0o755)
    cli = DockerCLI("unix:///var/run/docker.sock", binary="/usr/bin/docker")
    info = cli.preflight()
    assert str(info["CgroupVersion"]) == "2"
    assert "name=seccomp,profile=builtin" in info["SecurityOptions"]
    image = json.loads(cli.command(["image", "inspect", IMAGE], cwd=tmp_path).stdout)[0]
    assert image["Id"] == IMAGE and image["Os"] == "linux" and image["Architecture"] == "amd64"
    assert not image["Config"].get("Volumes")
    name = "aah-observer-fixture-" + uuid4().hex
    attempted = False
    try:
        attempted = True
        cli.command(
            [
                "create",
                "--pull=never",
                "--name",
                name,
                "--label",
                "org.adaptive-harness.observer-fixture=" + name,
                "--network=none",
                "--ipc=none",
                "--cgroupns=private",
                "--user=10001:10001",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--read-only",
                "--pids-limit=16",
                "--cpus=1",
                "--memory=536870912",
                "--memory-swap=536870912",
                "--ulimit",
                "cpu=15:15",
                "--ulimit",
                "nofile=128:128",
                "--ulimit",
                "fsize=4194304:4194304",
                "--log-driver=none",
                "--no-healthcheck",
                "--tmpfs",
                "/output:rw,noexec,nosuid,nodev,size=4194304,uid=10001,gid=10001,mode=0700",
                "--workdir=/output",
                "--entrypoint=/usr/local/bin/python3",
                "--mount",
                f"type=bind,src={source},dst=/source,readonly",
                "--mount",
                f"type=bind,src={driver},dst=/driver,readonly",
                IMAGE,
                "-I",
                "-B",
                "-S",
                "/driver/fixture.py",
            ],
            cwd=tmp_path,
        )
        inspected = cli.inspect(name)
        assert inspected["Image"] == IMAGE
        h = inspected["HostConfig"]
        assert h["ReadonlyRootfs"] and not h["Privileged"]
        assert h["NanoCpus"] == 1000000000 and h["Memory"] == h["MemorySwap"] == 536870912
        assert h["PidsLimit"] == 16 and h["NetworkMode"] == "none" and h["IpcMode"] == "none"
        assert h["CapDrop"] == ["ALL"] and not h["CapAdd"]
        assert "no-new-privileges:true" in h["SecurityOpt"]
        assert inspected["Config"]["User"] == "10001:10001"
        assert len(inspected["Mounts"]) == 2 and all(not m["RW"] for m in inspected["Mounts"])
        result = cli.command(["start", "--attach", name], cwd=tmp_path, timeout=30)
        report = json.loads(result.stdout)
        assert report["passed"], report
        assert all(report["checks"].values())
        assert cli.inspect(name)["State"]["ExitCode"] == 0
    finally:
        if attempted:
            found = cli.command(
                ["ps", "--all", "--quiet", "--filter", "name=^/" + name + "$"], cwd=tmp_path
            ).stdout.strip()
            if found:
                owned = cli.inspect(name)
                assert owned["Image"] == IMAGE
                assert owned["Config"]["Labels"]["org.adaptive-harness.observer-fixture"] == name
                cli.command(["rm", "--force", "--volumes", name], cwd=tmp_path, timeout=5)
                assert not cli.command(
                    ["ps", "--all", "--quiet", "--filter", "name=^/" + name + "$"], cwd=tmp_path
                ).stdout.strip()
