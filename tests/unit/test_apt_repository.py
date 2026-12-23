"""Authenticating local package data never grants installation authority."""

import gzip
import hashlib
import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.apt_repository import DebianPackageLock
from adaptive_agent_harness.porting.apt_repository import (
    build_repository,
    parse_deb822,
    pinned_install_arguments,
    sign_repository,
    validate_package_index,
    verify_repository,
    write_apt_configuration,
)


@pytest.fixture(autouse=True)
def offline_tools(monkeypatch):
    """Model parser/signer boundaries; real GPG is checked by artifact verification."""
    fingerprint = "A" * 40

    def run(argv, **kwargs):
        if argv[0] == "/usr/bin/dpkg-deb":
            raw = Path(argv[-1]).read_bytes()
            offset = 8
            while offset < len(raw):
                header = raw[offset : offset + 60]
                size = int(header[48:58])
                data = raw[offset + 60 : offset + 60 + size]
                if header[:16].strip().rstrip(b"/") == b"control.tar.gz":
                    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                        kwargs["stdout"].write(archive.extractfile("control").read())
                    break
                offset += 60 + size + size % 2
            return subprocess.CompletedProcess(argv, 0)
        if argv[0] == "/usr/bin/gpgv":
            release = Path(argv[-1]).with_name("Release").read_bytes()
            return subprocess.CompletedProcess(
                argv, 0, release, f"[GNUPG:] VALIDSIG {fingerprint} dummy".encode()
            )
        output = b""
        if "--list-keys" in argv:
            output = ("fpr:::::::::" + fingerprint + ":\n").encode()
        elif "--export" in argv:
            output = b"mock-public-key"
        elif "--clearsign" in argv:
            Path(argv[argv.index("--output") + 1]).write_bytes(b"mock-signed-release")
        return subprocess.CompletedProcess(argv, 0, output, b"")

    monkeypatch.setattr("adaptive_agent_harness.porting.apt_repository.subprocess.run", run)


def package(root: Path) -> DebianPackageLock:
    control = b"Package: fixture\nVersion: 1.0\nArchitecture: amd64\nMaintainer: Fixture <fixture@example.invalid>\nDescription: Offline fixture\n"

    def archive(name, data):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as stream:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            stream.addfile(info, io.BytesIO(data))
        return gzip.compress(output.getvalue())

    raw = bytearray(b"!<arch>\n")
    for name, data in [
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", archive("control", control)),
        ("data.tar.gz", archive("usr/share/fixture", b"fixture")),
    ]:
        raw += f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode() + data
        if len(data) % 2:
            raw += b"\n"
    (root / "fixture.deb").write_bytes(raw)
    return DebianPackageLock(
        package="fixture",
        version="1.0",
        architecture="amd64",
        filename="fixture.deb",
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )


@pytest.fixture
def signed(tmp_path):
    row = package(tmp_path)
    repository = tmp_path / "repository"
    build_repository(tmp_path, repository, (row,))
    return repository, sign_repository(repository, (row,))


def test_signed_repository_and_isolated_pinned_simulation(signed, tmp_path):
    repository, manifest = signed
    verify_repository(repository, manifest)
    assert not manifest.execution_authority and not manifest.installed
    status = tmp_path / "status"
    status.write_text("")
    config = write_apt_configuration(tmp_path / "state", repository, manifest, status)
    assert 'sourceparts "-"' in config.read_text()
    assert 'AllowUnauthenticated "false"' in config.read_text()
    source = (config.parent / "etc/sources.list").read_text()
    assert "signed-by=" in source and "trusted=yes" not in source
    argv = pinned_install_arguments(manifest, simulate=True)
    assert "--simulate" in argv and argv[-1] == "fixture=1.0"
    assert "--no-remove" in argv


@pytest.mark.parametrize(
    "name", ["Packages", "Packages.gz", "Release", "InRelease", "repository-key.gpg", "pool"]
)
def test_tampered_repository_rejected(signed, name):
    repository, manifest = signed
    path = repository / name
    if name == "pool":
        (path / "unapproved.deb").write_bytes(b"bad")
    else:
        with path.open("ab") as output:
            output.write(b"bad")
    with pytest.raises((ValueError, OSError)):
        verify_repository(repository, manifest)


@pytest.mark.parametrize("change", ["hash", "version", "architecture", "symlink", "hardlink"])
def test_payload_or_identity_change_rejected(tmp_path, change):
    row = package(tmp_path)
    if change in ("version", "architecture"):
        row = row.model_copy(update={change: "2.0" if change == "version" else "all"})
    elif change == "hash":
        row = row.model_copy(update={"sha256": "0" * 64})
    elif change == "symlink":
        (tmp_path / "fixture.deb").rename(tmp_path / "real.deb")
        (tmp_path / "fixture.deb").symlink_to("real.deb")
    else:
        os.link(tmp_path / "fixture.deb", tmp_path / "extra.deb")
    with pytest.raises((ValueError, OSError)):
        build_repository(tmp_path, tmp_path / "repository", (row,))


@pytest.mark.parametrize("change", ["missing", "duplicate", "filename", "version"])
def test_unapproved_index_rejected(tmp_path, change):
    row = package(tmp_path)
    raw = build_repository(tmp_path, tmp_path / "repository", (row,))
    if change == "missing":
        raw = b""
    elif change == "duplicate":
        raw += raw
    elif change == "filename":
        raw = raw.replace(f"pool/{row.sha256}.deb".encode(), b"../outside.deb")
    else:
        raw = raw.replace(b"Version: 1.0", b"Version: 9.9")
    with pytest.raises(ValueError):
        validate_package_index(raw, (row,))


def test_duplicate_fields_rejected():
    with pytest.raises(ValueError):
        parse_deb822(b"Package: fixture\nPackage: different\n")


def test_signed_identity_must_match(signed):
    repository, manifest = signed
    with pytest.raises(ValueError, match="SIGNATURE_IDENTITY"):
        verify_repository(repository, manifest.model_copy(update={"signing_fingerprint": "0" * 40}))


@pytest.mark.parametrize(
    "plan",
    [
        "Inst fixture (1.0 AAH-Offline [amd64])\nRemv other [1.0]",
        "Inst fixture (2.0 AAH-Offline [amd64])",
        "Inst fixture (1.0 AAH-Offline [amd64])\nInst extra (1.0 Local [amd64])",
        "",
        "Inst fixture (1.0 AAH-Offline [amd64])\nInst fixture (1.0 Local [amd64])",
    ],
)
def test_nonexact_install_plan_rejected(signed, plan):
    from adaptive_agent_harness.porting.apt_repository import validate_install_plan

    with pytest.raises(ValueError):
        validate_install_plan(plan, signed[1])


def test_exact_upgrade_plan_accepted(signed):
    from adaptive_agent_harness.porting.apt_repository import validate_install_plan

    validate_install_plan("Inst fixture [0.9] (1.0 AAH-Offline [amd64])", signed[1])
