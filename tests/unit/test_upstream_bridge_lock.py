"""Signed-metadata boundary fixtures. No network, DEB install or runtime claims."""

import hashlib
import subprocess
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from adaptive_agent_harness.porting.apt_repository import lock_upstream_packages


@pytest.fixture
def metadata(tmp_path, monkeypatch):
    index = tmp_path / "Packages"
    signed = tmp_path / "InRelease"
    key = tmp_path / "keyring.gpg"
    signed.write_bytes(
        b"-----BEGIN PGP SIGNED MESSAGE-----\noffline fixture\n-----END PGP SIGNATURE-----\n"
    )
    key.write_bytes(b"offline key")
    raw = (
        b"Package: ros-jazzy-ros-gz-bridge\nVersion: 1.0.0-fixture\nArchitecture: amd64\nFilename: pool/main/r/ros-jazzy-ros-gz-bridge/bridge.deb\nSize: 123\nSHA256: "
        + b"a" * 64
        + b"\nDepends: ros-jazzy-gz-transport-vendor (>= 0.0.1), ros-jazzy-sensor-msgs\n\n"
    )
    index.write_bytes(raw)
    state = {
        "fingerprint": "A" * 40,
        "index": raw,
        "architecture": "amd64",
        "codename": "noble",
        "expires": datetime.now(UTC) + timedelta(days=1),
    }

    def run(argv, **kw):
        assert argv[0] == "/usr/bin/gpgv" and kw["check"]
        release = (
            f"Suite: noble\nComponents: main\nDate: {format_datetime(datetime.now(UTC))}\nCodename: {state['codename']}\nArchitectures: {state['architecture']}\nValid-Until: {format_datetime(state['expires'])}\nSHA256:\n {hashlib.sha256(state['index']).hexdigest()} {len(state['index'])} main/binary-amd64/Packages\n"
        ).encode()
        return subprocess.CompletedProcess(
            argv,
            0,
            release,
            f"[GNUPG:] VALIDSIG {state['fingerprint']} 2026-10-27 1793088000 0 4 0 1 8 01 {state['fingerprint']}".encode(),
        )

    monkeypatch.setattr("adaptive_agent_harness.porting.apt_repository.subprocess.run", run)
    args = dict(
        keyring_sha256=hashlib.sha256(key.read_bytes()).hexdigest(),
        fingerprint="A" * 40,
        index_relative="main/binary-amd64/Packages",
        requested={"ros-jazzy-ros-gz-bridge": "1.0.0-fixture"},
    )
    return signed, index, key, args, state


def test_exact_index_lock_is_not_closure_or_runtime(metadata):
    signed, index, key, args, state = metadata
    result = lock_upstream_packages(signed, index, key, **args)
    assert result["signature_verified"] and result["packages"][0]["sha256"] == "a" * 64
    assert not result["dependency_closure_verified"] and not result["oci_runtime_abi_verified"]
    assert "vendor" in result["dependency_rows"][0]["depends"]
    assert result["packages"][0]["download_url"] == (
        "https://packages.ros.org/ros2/ubuntu/pool/main/r/ros-jazzy-ros-gz-bridge/bridge.deb"
    )
    assert result["freshness"] == "VALID_UNTIL_CHECKED"
    assert not result["execution_authority"]


@pytest.mark.parametrize(
    "change", ["signature", "index", "key", "version", "architecture", "expired", "path"]
)
def test_unknown_or_changed_metadata_is_not_locked(metadata, change):
    signed, index, key, args, state = metadata
    if change == "signature":
        state["fingerprint"] = "B" * 40
    elif change == "index":
        index.write_bytes(index.read_bytes() + b"# altered")
    elif change == "key":
        key.write_bytes(b"replaced key")
    elif change == "version":
        args["requested"] = {"ros-jazzy-ros-gz-bridge": "9.9.9"}
    elif change == "architecture":
        state["architecture"] = "arm64"
    elif change == "expired":
        state["expires"] = datetime.now(UTC) - timedelta(days=1)
    elif change == "path":
        raw = index.read_bytes().replace(
            b"pool/main/r/ros-jazzy-ros-gz-bridge/bridge.deb", b"pool/../bridge.deb"
        )
        index.write_bytes(raw)
        state["index"] = raw
    with pytest.raises(ValueError):
        lock_upstream_packages(signed, index, key, **args)


@pytest.mark.parametrize(
    "filename",
    [
        "pool/bridge.deb?redirect=evil",
        "pool/bridge.deb#fragment",
        "pool/%2e%2e/bridge.deb",
        "pool//bridge.deb",
        "pool/./bridge.deb",
        "pool/bridge.deb/extra",
        "https://elsewhere.invalid/bridge.deb",
    ],
)
def test_authenticated_row_cannot_redirect_download(metadata, filename):
    signed, index, key, args, state = metadata
    raw = index.read_bytes().replace(
        b"pool/main/r/ros-jazzy-ros-gz-bridge/bridge.deb", filename.encode()
    )
    index.write_bytes(raw)
    state["index"] = raw
    with pytest.raises(ValueError, match="UPSTREAM_PACKAGE_PATH_INVALID"):
        lock_upstream_packages(signed, index, key, **args)
