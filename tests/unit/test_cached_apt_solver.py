"""Private cached APT preparation and exact-plan failure boundaries; no acquisition."""

import gzip
import hashlib
import os

import pytest

from adaptive_agent_harness.contracts.apt_repository import DebianPackageLock
from adaptive_agent_harness.porting.apt_repository import (
    parse_new_install_plan,
    validate_package_install_plan,
    write_cached_solver_configuration,
)

STATUS = b"Package: python3\nVersion: 3.12.3\nArchitecture: amd64\nMulti-Arch: allowed\nStatus: install ok installed\n\n"
INDEX = b"Package: fixture\nVersion: 1\nArchitecture: amd64\nDepends: python3:any\n\n"


def inputs(tmp_path, compressed=False):
    path = tmp_path / ("Packages.gz" if compressed else "Packages")
    path.write_bytes(gzip.compress(INDEX) if compressed else INDEX)
    return (
        path,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        "http://packages.ros.org/ros2/ubuntu",
        "noble",
        "main",
    )


@pytest.mark.parametrize("compressed", [False, True])
def test_private_state_preserves_status_and_verified_index(tmp_path, compressed):
    entry = inputs(tmp_path, compressed)
    config = write_cached_solver_configuration(tmp_path / "state", STATUS, (entry,))
    assert (config.parent / "status").read_bytes() == STATUS
    seeded = list((config.parent / "lists").glob("*Packages"))
    assert len(seeded) == 1 and seeded[0].read_bytes() == INDEX
    text = config.read_text()
    assert 'sourceparts "-"' in text and "Dir::Bin::Methods" in text
    assert 'AllowUnauthenticated "false"' in text
    assert "trusted=yes" not in (config.parent / "etc/sources.list").read_text()
    assert "Pin: version 3.12.3" in (config.parent / "etc/preferences").read_text()
    assert (config.parent / "methods/http").stat().st_mode & 0o777 == 0o500
    assert not list((config.parent / "methods").glob("denied*"))
    assert hashlib.sha256(entry[0].read_bytes()).hexdigest() == entry[1]


@pytest.mark.parametrize(
    "mutation", ["hash", "symlink", "hardlink", "uri", "suite", "component", "duplicate"]
)
def test_invalid_index_is_rejected_before_state_creation(tmp_path, mutation):
    path, digest, uri, suite, component = inputs(tmp_path)
    if mutation == "hash":
        digest = "0" * 64
    elif mutation == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        path = link
    elif mutation == "hardlink":
        os.link(path, tmp_path / "hardlink")
    elif mutation == "uri":
        uri = "http://untrusted.invalid"
    elif mutation == "suite":
        suite = "../../escape"
    elif mutation == "component":
        component = "../../../escape"
    entries = ((path, digest, uri, suite, component),)
    if mutation == "duplicate":
        entries *= 2
    with pytest.raises((ValueError, OSError)):
        write_cached_solver_configuration(tmp_path / "state", STATUS, entries)
    assert not (tmp_path / "state").exists()


def test_existing_state_is_never_reused(tmp_path):
    entry = inputs(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    (state / "evidence").write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        write_cached_solver_configuration(state, STATUS, (entry,))
    assert (state / "evidence").read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "plan",
    [
        "Remv python3 [3.12.3]",
        "Inst python3 [3.12.3] (3.13 repo [amd64])",
        "Conf python3 (3.12.3 repo [amd64])",
        "Inst fixture (1 repo [arm64])",
        "Inst fixture (1 repo [amd64])\nInst fixture (1 repo [amd64])",
        "Inst fixture nonsense",
        "0 upgraded, 0 newly installed",
    ],
)
def test_non_new_or_ambiguous_plans_are_rejected(plan):
    with pytest.raises(ValueError):
        parse_new_install_plan(plan, STATUS)


@pytest.mark.parametrize("architecture", ["amd64", "all"])
def test_exact_new_install_plan(architecture):
    plan = f"Inst fixture (1 repo [{architecture}])\nConf fixture (1 repo [{architecture}])"
    assert parse_new_install_plan(plan, STATUS) == {"fixture": "1"}
    lock = DebianPackageLock(
        package="fixture",
        version="1",
        architecture=architecture,
        filename="fixture.deb",
        size_bytes=1,
        sha256="a" * 64,
    )
    validate_package_install_plan(plan, (lock,))
    with pytest.raises(ValueError, match="NOT_EXACT_LOCK"):
        validate_package_install_plan(plan, (lock.model_copy(update={"version": "2"}),))
    with pytest.raises(ValueError, match="NOT_EXACT_LOCK"):
        validate_package_install_plan(plan, (lock, lock))


def arm64_inputs(tmp_path):
    path = tmp_path / "Packages"
    path.write_bytes(INDEX.replace(b"amd64", b"arm64"))
    return (
        path,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        "https://deb.debian.org/debian",
        "trixie",
        "main",
    )


def test_explicit_arm64_scope_seeds_only_private_target_state_and_denies_https(tmp_path):
    entry = arm64_inputs(tmp_path)
    status = STATUS.replace(b"amd64", b"arm64")
    config = write_cached_solver_configuration(
        tmp_path / "arm64", status, (entry,), platform_scope="DEBIAN_TRIXIE_ARM64"
    )
    assert 'APT::Architecture "arm64"' in config.read_text()
    assert (config.parent / "status").read_bytes() == status
    assert "arch=arm64" in (config.parent / "etc/sources.list").read_text()
    assert list((config.parent / "lists").glob("*binary-arm64_Packages"))
    assert (config.parent / "methods/https").stat().st_mode & 0o777 == 0o500
    assert (config.parent / "methods/https").read_bytes() == (
        config.parent / "methods/http"
    ).read_bytes()
    with pytest.raises(ValueError, match="CONTEXT_INVALID"):
        write_cached_solver_configuration(tmp_path / "legacy", STATUS, (entry,))


@pytest.mark.parametrize("change", ["host_status", "ubuntu", "suite", "architecture_scope"])
def test_arm64_configuration_cannot_relabel_host_or_ubuntu_evidence(tmp_path, change):
    path, digest, uri, suite, component = arm64_inputs(tmp_path)
    status = STATUS.replace(b"amd64", b"arm64")
    scope = "DEBIAN_TRIXIE_ARM64"
    if change == "host_status":
        status = STATUS
    elif change == "ubuntu":
        uri = "http://archive.ubuntu.com/ubuntu"
    elif change == "suite":
        suite = "noble"
    else:
        scope = "UNREVIEWED"
    with pytest.raises(ValueError):
        write_cached_solver_configuration(
            tmp_path / "state",
            status,
            ((path, digest, uri, suite, component),),
            platform_scope=scope,
        )
    assert not (tmp_path / "state").exists()


def test_arm64_plan_parser_keeps_default_amd64_boundary_and_rejects_base_upgrade():
    status = STATUS.replace(b"amd64", b"arm64")
    plan = (
        "Inst fixture (1 Debian:13.7/stable [arm64])\nConf fixture (1 Debian:13.7/stable [arm64])"
    )
    assert parse_new_install_plan(plan, status, architecture="arm64") == {"fixture": "1"}
    with pytest.raises(ValueError, match="FOREIGN_ARCHITECTURE"):
        parse_new_install_plan(plan, status)
    with pytest.raises(ValueError, match="EXISTING_PACKAGE_CHANGE"):
        parse_new_install_plan(
            "Inst python3 [3.12.3] (3.13 repo [arm64])", status, architecture="arm64"
        )
    with pytest.raises(ValueError, match="TARGET_ARCHITECTURE"):
        parse_new_install_plan(plan, status, architecture="anything")
