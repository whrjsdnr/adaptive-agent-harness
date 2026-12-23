"""Offline install closure and isolated APT configuration failure boundaries."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/phase13_gst_camera_guest.py"
spec = importlib.util.spec_from_file_location("gst_guest", SCRIPT)
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)


@pytest.fixture
def closure():
    packages = [
        {"package": f"locked-{i}", "version": "1.0", "architecture": "amd64"} for i in range(25)
    ]
    before = {"libudev1": ("255.4-1ubuntu8.17", "amd64")}
    after = before | {p["package"]: (p["version"], p["architecture"]) for p in packages}
    return before, after, packages


def test_exact_new_25_keep_all_existing_packages(closure):
    guest.verify_delta(*closure)


@pytest.mark.parametrize("mutation", ["upgrade", "remove", "extra", "wrong-arch", "missing"])
def test_install_delta_cannot_modify_base_or_expand_lock(closure, mutation):
    before, after, packages = closure
    if mutation == "upgrade":
        after["libudev1"] = ("255.4-1ubuntu8.18", "amd64")
    elif mutation == "remove":
        del after["libudev1"]
    elif mutation == "extra":
        after["unreviewed"] = ("1", "amd64")
    elif mutation == "wrong-arch":
        after["locked-0"] = ("1.0", "arm64")
    else:
        del after["locked-0"]
    with pytest.raises(ValueError, match="BASE_CHANGED_OR_CLOSURE_MISMATCH"):
        guest.verify_delta(before, after, packages)


def test_already_installed_package_is_an_upgrade_scope_violation(closure):
    before, after, packages = closure
    before["locked-0"] = ("0.9", "amd64")
    with pytest.raises(ValueError, match="NOT_25_NEW"):
        guest.verify_delta(before, after, packages)


def test_only_fully_installed_status_counts():
    raw = (
        b"Package: a\nStatus: install ok installed\nVersion: 1\nArchitecture: amd64\n\n"
        b"Package: b\nStatus: deinstall ok config-files\nVersion: 2\nArchitecture: amd64\n"
    )
    assert guest.installed(raw) == {"a": ("1", "amd64")}


def test_apt_uses_private_parts_status_and_one_signed_file_repository(tmp_path):
    repository, status = tmp_path / "repository", tmp_path / "status"
    repository.mkdir()
    status.write_bytes(b"untouched")
    config = guest.apt_configuration(tmp_path / "private-state", repository, status)
    sources = (config.parent / "etc/sources.list").read_text()
    assert "https:" not in sources and "http:" not in sources
    assert f"signed-by={repository}/repository-key.gpg" in sources
    assert f"{repository.as_uri()} ./" in sources
    assert 'Dir::Etc::sourceparts "-"' in config.read_text()
    assert 'Dir::Etc::main "-"' in config.read_text()
    assert list((config.parent / "etc/parts").iterdir()) == []
    assert status.read_bytes() == b"untouched"


def test_guest_rejects_host_invocation_before_any_write(monkeypatch):
    monkeypatch.delenv("AAH_PHASE13_BUILD_ONLY", raising=False)
    with pytest.raises(ValueError, match="ISOLATED_REVIEWED_BUILD_CONTAINER_REQUIRED"):
        guest.main()
