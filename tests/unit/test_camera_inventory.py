"""Inventory query contracts only; Docker/compiler/ROS/Agent never run in tests."""

import hashlib
import os
from types import SimpleNamespace as N

import pytest

from adaptive_agent_harness.runtime import camera_inventory as probe


def test_guest_status_evidence_reads_exact_bytes_and_digest(tmp_path):
    path = tmp_path / "status"
    raw = b"Package: fixture\nStatus: install ok installed\nVersion: 1\nArchitecture: amd64\n"
    path.write_bytes(raw)
    result = probe.installed_status_evidence(path)
    assert result["raw"].encode() == raw
    assert result["sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["actual_guest_file"] and result["bytes"] == len(raw)


@pytest.mark.parametrize("failure", ["symlink", "hardlink", "oversized"])
def test_guest_status_rejects_unsafe_sources(tmp_path, failure):
    source = tmp_path / "source"
    source.write_bytes(b"fixture")
    path = tmp_path / "status"
    if failure == "symlink":
        path.symlink_to(source)
    elif failure == "hardlink":
        os.link(source, path)
    else:
        with path.open("wb") as stream:
            stream.truncate(16 * 1024**2 + 1)
    with pytest.raises((ValueError, OSError)):
        probe.installed_status_evidence(path)


def test_probe_requires_explicit_guest_contract(monkeypatch):
    monkeypatch.setattr(probe.os, "geteuid", lambda: 1000)
    with pytest.raises(ValueError, match="APPROVED_CAMERA_GUEST"):
        probe.inventory()


def test_query_keeps_missing_tools_unknown_and_bounds_output(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(probe.subprocess, "run", missing)
    assert probe.query(["/missing"])["status"] == "TOOL_NOT_INSTALLED"
    monkeypatch.setattr(
        probe.subprocess, "run", lambda *a, **k: N(returncode=0, stdout=b"x" * 65537, stderr=b"")
    )
    with pytest.raises(ValueError, match="OUTPUT_LIMIT"):
        probe.query(["/fixed"])


def test_expected_missing_packages_and_imports_do_not_become_runtime_success(monkeypatch):
    monkeypatch.setattr(probe.os, "geteuid", lambda: 65532)
    monkeypatch.setenv("AAH_CAMERA_CLOSURE_PROBE", "1")
    calls = []

    def query(argv, timeout=5):
        calls.append(argv)
        return {"exit_code": 1, "stdout": "", "stderr": "not installed"}

    monkeypatch.setattr(probe, "query", query)

    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(probe.importlib, "import_module", missing)
    monkeypatch.setattr(probe, "inspect_elf", lambda path: {"status": "NOT_FOUND"})

    def cdll(path):
        raise OSError("not installed")

    monkeypatch.setattr(probe.ctypes, "CDLL", cdll)
    report = probe.inventory()
    assert {argv[-1] for argv in calls if "-W" in argv} == set(probe.PACKAGES)
    assert ["/usr/bin/dpkg-query", "-L", "ros-jazzy-ros-gz-bridge"] in calls
    assert all(v["status"] == "UNAVAILABLE_OR_ABI_FAILED" for v in report["imports"].values())
    assert not report["agent_started"] and not report["gazebo_started"]
    report = probe.inventory(compile_helper=True)
    assert report["first_failure"] == "CAMERA_HELPER_COMPILE_FAILED"
    assert sum(argv[0] == "/usr/bin/g++" for argv in calls) == 1
