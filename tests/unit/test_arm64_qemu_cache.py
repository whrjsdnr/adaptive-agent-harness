"""Cached host-emulator metadata is not a downloaded/installed ARM runtime."""

import hashlib
from types import SimpleNamespace

import pytest
from scripts.prepare_arm64_runtime_closure import cached_qemu_metadata


def cache(tmp_path, monkeypatch, *, signature=0, index_match=True, architecture="amd64"):
    stem = "archive.ubuntu.com_ubuntu_dists_noble_"
    raw = (
        f"Package: qemu-user-static\nVersion: 1:8.2.2-1\nArchitecture: {architecture}\nFilename: pool/universe/q/qemu/static_amd64.deb\nSize: 1234\nSHA256: {'a' * 64}\n\n"
    ).encode()
    (tmp_path / (stem + "universe_binary-amd64_Packages")).write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest() if index_match else "b" * 64
    (tmp_path / (stem + "InRelease")).write_text(
        f"SHA256:\n {digest} {len(raw)} universe/binary-amd64/Packages\n"
    )
    calls = []

    def gpgv(args, **kwargs):
        calls.append(args)
        assert args[0] == "/usr/bin/gpgv" and kwargs["timeout"] == 15
        return SimpleNamespace(
            returncode=signature,
            stderr="fixture signature result",
            stdout=(tmp_path / (stem + "InRelease")).read_text(),
        )

    monkeypatch.setattr("scripts.prepare_arm64_runtime_closure.subprocess.run", gpgv)
    return calls


@pytest.mark.parametrize(
    "signature,index_match,verified", [(0, True, True), (1, True, False), (0, False, False)]
)
def test_signature_and_index_are_both_required(
    tmp_path, monkeypatch, signature, index_match, verified
):
    calls = cache(tmp_path, monkeypatch, signature=signature, index_match=index_match)
    rows = cached_qemu_metadata(tmp_path)
    assert len(calls) == 1 and len(rows) == 1
    assert rows[0]["official_cached_metadata_verified"] is verified
    assert rows[0]["host_architecture"] == "amd64"
    assert (
        rows[0]["url"] == "https://archive.ubuntu.com/ubuntu/pool/universe/q/qemu/static_amd64.deb"
    )
    assert not rows[0]["artifact_downloaded"] and not rows[0]["installation_or_execution_approved"]
    assert rows[0]["binary_sha256"] is None


def test_arm64_deb_is_not_a_host_x86_emulator(tmp_path, monkeypatch):
    cache(tmp_path, monkeypatch, architecture="arm64")
    with pytest.raises(ValueError, match="CANDIDATE_PATH_OR_SHA"):
        cached_qemu_metadata(tmp_path)


def test_unsigned_checksum_is_not_a_verified_release_hash(tmp_path, monkeypatch):
    cache(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "scripts.prepare_arm64_runtime_closure.subprocess.run",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stderr="", stdout="Signed data without the claimed checksum\n"
        ),
    )
    result = cached_qemu_metadata(tmp_path)
    assert not result[0]["signed_index_matches"]
    assert not result[0]["official_cached_metadata_verified"]
