"""Actual filesystem link/race tests; no ROS imports, model, container or SITL."""

import hashlib
import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def installed(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "px4_install_fixture", Path(__file__).parents[1] / "fixtures/px4_telemetry_agent/app.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "trusted"
    root.mkdir(mode=0o700)
    (root / "install").mkdir()
    (root / "src").mkdir()
    source = root / "src/VehicleStatus.msg"
    source.write_bytes(b"uint64 timestamp\n")
    link = root / "install/VehicleStatus.msg"
    link.symlink_to(source)
    return module, root, source, link


def read(installed, relative="install/VehicleStatus.msg", **kwargs):
    module, root, _, _ = installed
    return module.read_installed_message(
        root, relative, owner_uid=os.getuid(), require_readonly=False, **kwargs
    )


@pytest.mark.parametrize("kind", ["absolute", "relative", "directory", "regular"])
def test_trusted_ros_install_links_and_regular_file(installed, kind):
    _, root, source, link = installed
    if kind != "absolute":
        link.unlink()
    if kind == "relative":
        link.symlink_to("../src/VehicleStatus.msg")
    elif kind == "directory":
        (root / "install").rmdir()
        (root / "install").symlink_to("src", target_is_directory=True)
    elif kind == "regular":
        link.write_bytes(source.read_bytes())
    assert read(installed) == b"uint64 timestamp\n"


@pytest.mark.parametrize(
    "kind", ["outside", "cycle", "dangling", "writable", "directory", "fifo", "large", "hardlink"]
)
def test_unsafe_link_targets_are_blocked(installed, tmp_path, kind):
    _, root, source, link = installed
    if kind in ("outside", "cycle", "dangling"):
        link.unlink()
        link.symlink_to(
            {"outside": tmp_path / "outside", "cycle": link, "dangling": root / "gone"}[kind]
        )
    elif kind == "writable":
        source.chmod(0o666)
    elif kind in ("directory", "fifo"):
        source.unlink()
        source.mkdir() if kind == "directory" else os.mkfifo(source)
    elif kind == "large":
        source.write_bytes(b"x" * 65537)
    else:
        os.link(source, root / "alias")
    with pytest.raises((ValueError, OSError)):
        read(installed)


@pytest.mark.parametrize("relative", ["../outside", "/etc/passwd", ""])
def test_requested_path_cannot_escape(installed, relative):
    with pytest.raises(ValueError):
        read(installed, relative)


def test_wrong_owner_and_writable_root_are_rejected(installed):
    module, root, _, _ = installed
    with pytest.raises(ValueError, match="OWNER"):
        module.read_installed_message(root, "src/VehicleStatus.msg", owner_uid=os.getuid() + 1)
    root.chmod(0o777)
    with pytest.raises(ValueError, match="MODE"):
        read(installed)


def test_production_requires_readonly_mount(installed):
    module, root, _, _ = installed
    with pytest.raises(ValueError, match="NOT_READONLY"):
        module.read_installed_message(root, "src/VehicleStatus.msg", owner_uid=os.getuid())


@pytest.mark.parametrize("change", ["content", "replace", "link"])
def test_file_or_link_change_during_read_is_detected(installed, monkeypatch, change):
    module, root, source, link = installed
    original = os.read

    def changing(fd, size):
        raw = original(fd, size)
        if change == "content":
            source.write_bytes(b"uint32 timestamp\n")
        elif change == "replace":
            other = root / "replacement"
            other.write_bytes(raw)
            other.replace(source)
        else:
            link.unlink()
            link.symlink_to("../src/VehicleStatus.msg")
        return raw

    monkeypatch.setattr(module.os, "read", changing)
    with pytest.raises(ValueError, match="CHANGED|REPLACED"):
        read(installed)


def test_root_symlink_is_blocked(installed):
    module, root, _, _ = installed
    alias = root.parent / "alias"
    alias.symlink_to(root, target_is_directory=True)
    with pytest.raises(OSError):
        module.read_installed_message(alias, "src/VehicleStatus.msg", require_readonly=False)


def test_definition_hash_still_checked_after_safe_read(installed, monkeypatch):
    module, _, _, _ = installed
    monkeypatch.setitem(
        sys.modules,
        "ament_index_python.packages",
        SimpleNamespace(
            get_package_share_directory=lambda name: "/opt/px4_ros2/install/px4_msgs/share/px4_msgs"
        ),
    )
    monkeypatch.setattr(module, "read_installed_message", lambda *args: b"uint64 timestamp\n")
    binding = {
        "key": "vehicle_status",
        "definition_sha256": hashlib.sha256(b"uint64 timestamp\n").hexdigest(),
    }
    module.verify_message_files({"topics": [binding]})
    binding["definition_sha256"] = "a" * 64
    with pytest.raises(ValueError, match="DEFINITION_CHANGED"):
        module.verify_message_files({"topics": [binding]})
