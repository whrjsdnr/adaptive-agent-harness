"""Debian ARM64 metadata and exact-pin boundaries; no network or package install."""

import hashlib
import io
import lzma
import subprocess
import tarfile
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from adaptive_agent_harness.porting.apt_repository import inspect_upstream_release_signature
from adaptive_agent_harness.porting.arm64_system import (
    inspect_arm64_system_index,
    package_candidate,
    system_dependency_plan,
)


def row(name, **extra):
    return {
        "Package": name,
        "Version": "1.0",
        "Architecture": "arm64",
        "Filename": f"pool/main/f/{name}/{name}_1.0_arm64.deb",
        "Size": "10",
        "SHA256": "a" * 64,
        **extra,
    }


def test_transitive_exact_pins_reuse_base_and_keep_runtime_unknown():
    base = [row("libc6", Status="install ok installed")]
    packages = [
        row("libgl1", Depends="libglvnd0 (>= 1.0)", **{"Pre-Depends": "libc6 (= 1.0)"}),
        row("libglvnd0", Depends="libc6 (>= 1.0)"),
    ]
    p = system_dependency_plan(base, packages, ("libgl1",), {"libgl1": "1.0", "libglvnd0": "1.0"})
    assert p["static_constraints_resolved"] and p["new_deb_count"] == 2 and p["new_deb_bytes"] == 20
    assert {r["field"] for r in p["edges"]} == {"Depends", "Pre-Depends"}
    assert not p["dependency_lock_verified"] and not p["runtime_verified"]


@pytest.mark.parametrize(
    "change", ["unpin", "version", "alternative", "multiarch", "conflict", "reverse", "virtual"]
)
def test_uncertain_dependency_or_conflict_never_yields_download_count(change):
    base = [row("libc6", Status="install ok installed")]
    packages = [row("libgl1", Depends="libglvnd0 (>= 1.0)"), row("libglvnd0")]
    pins = {"libgl1": "1.0", "libglvnd0": "1.0"}
    if change == "unpin":
        del pins["libglvnd0"]
    elif change == "version":
        packages[0]["Depends"] = "libglvnd0 (>> 1.0)"
    elif change == "alternative":
        packages += [row("other")]
        pins["other"] = "1.0"
        packages[0]["Depends"] = "libglvnd0 | other"
    elif change == "multiarch":
        packages[0]["Depends"] = "libglvnd0:any"
    elif change == "conflict":
        packages[0]["Conflicts"] = "libc6"
    elif change == "reverse":
        base[0]["Breaks"] = "libgl1 (<= 1.0)"
    else:
        packages[0]["Depends"] = "unbound-virtual"
    p = system_dependency_plan(base, packages, ("libgl1",), pins)
    assert p["blockers"] and p["new_deb_count"] is None and p["new_deb_bytes"] is None


@pytest.mark.parametrize(
    "field,value",
    [("Architecture", "amd64"), ("SHA256", "wrong"), ("Filename", "pool/../escape.deb")],
)
def test_foreign_artifacts_bad_hashes_or_paths_rejected(field, value):
    package = row("libgl1", **{field: value})
    with pytest.raises(ValueError):
        package_candidate(package)


def test_base_upgrade_and_ambiguous_status_are_not_implicitly_allowed():
    base = [row("libgl1", Status="install ok installed")]
    p = system_dependency_plan(base, [], ("libgl1",), {"libgl1": "2.0"})
    assert p["blockers"] == ["BASE_UPGRADE_NOT_APPROVED:libgl1"]
    with pytest.raises(ValueError, match="AMBIGUOUS"):
        system_dependency_plan(base + base, [], ("libgl1",), {"libgl1": "1.0"})


@pytest.mark.parametrize(
    "path",
    [
        "pool/%2e%2e/escape.deb",
        "pool/main/a%2fb.deb",
        "pool/main/%252e%252e.deb",
        "pool/main/a%0ab.deb",
    ],
)
def test_encoded_repository_escapes_rejected(path):
    with pytest.raises(ValueError, match="REPOSITORY_PATH"):
        package_candidate(row("fixture", Filename=path))


@pytest.fixture
def signed_index(tmp_path, monkeypatch):
    raw = b"Package: libgl1\nVersion: 1.0\nArchitecture: arm64\n\n"
    compressed = lzma.compress(raw)
    index = tmp_path / "Packages.xz"
    index.write_bytes(compressed)
    key = tmp_path / "key.pgp"
    key.write_bytes(b"fixture-key")
    signed = tmp_path / "InRelease"
    signed.write_bytes(
        b"-----BEGIN PGP SIGNED MESSAGE-----\nfixture\n-----END PGP SIGNATURE-----\n"
    )
    state = {
        "origin": "Debian",
        "suite": "stable",
        "codename": "trixie",
        "arch": "arm64",
        "compressed": compressed,
        "expiry": datetime.now(UTC) + timedelta(days=1),
        "sig": "A" * 40,
        "bad": False,
    }

    def gpgv(argv, **kwargs):
        assert argv[0] == "/usr/bin/gpgv"
        release = f"Origin: {state['origin']}\nSuite: {state['suite']}\nCodename: {state['codename']}\nArchitectures: {state['arch']}\nComponents: main\nDate: {format_datetime(datetime.now(UTC))}\n"
        if state["expiry"]:
            release += f"Valid-Until: {format_datetime(state['expiry'])}\n"
        release += f"SHA256:\n {hashlib.sha256(state['compressed']).hexdigest()} {len(state['compressed'])} main/binary-arm64/Packages.xz\n {hashlib.sha256(raw).hexdigest()} {len(raw)} main/binary-arm64/Packages\n"
        status = "\n".join(
            f"[GNUPG:] VALIDSIG {fp} 2026-10-29 1793088000 0 4 0 1 8 01 {fp}"
            for fp in ("B" * 40, state["sig"])
        )
        if state["bad"]:
            status += "\n[GNUPG:] BADSIG invalid"
        return subprocess.CompletedProcess(argv, 0, release.encode(), status.encode())

    monkeypatch.setattr("adaptive_agent_harness.porting.apt_repository.subprocess.run", gpgv)
    args = {"keyring_sha256": hashlib.sha256(key.read_bytes()).hexdigest(), "fingerprint": "A" * 40}
    return signed, index, key, args, state


def test_debian_multisignature_and_bounded_index_are_not_runtime_or_ros_acceptance(signed_index):
    signed, index, key, args, state = signed_index
    proof = inspect_arm64_system_index(signed, index, key, **args)
    assert proof["rows"][0]["Architecture"] == "arm64" and proof["freshness_accepted"]
    assert not proof["execution_authority"] and not proof["runtime_verified"]
    with pytest.raises(ValueError):
        inspect_upstream_release_signature(signed, key, **args)
    state["expiry"] = None
    proof = inspect_arm64_system_index(signed, index, key, **args)
    assert proof["freshness"] == "UNKNOWN_NO_SIGNED_EXPIRY" and not proof["freshness_accepted"]


@pytest.mark.parametrize(
    "change", ["sig", "bad", "arch", "origin", "codename", "expired", "hash", "xz"]
)
def test_signature_platform_freshness_and_index_integrity_fail_closed(signed_index, change):
    signed, index, key, args, state = signed_index
    if change in {"sig", "bad", "arch", "origin", "codename"}:
        state[change] = {
            "sig": "C" * 40,
            "bad": True,
            "arch": "amd64",
            "origin": "Ubuntu",
            "codename": "noble",
        }[change]
    elif change == "expired":
        state["expiry"] = datetime.now(UTC) - timedelta(days=1)
    elif change == "hash":
        index.write_bytes(index.read_bytes() + b"change")
    else:
        state["compressed"] = b"not-xz"
        index.write_bytes(b"not-xz")
    with pytest.raises((ValueError, lzma.LZMAError)):
        inspect_arm64_system_index(signed, index, key, **args)


def test_xz_resource_limit_rejects_before_parsing_or_allocating_large_fixture(
    signed_index, monkeypatch
):
    signed, index, key, args, state = signed_index
    observed = {}

    class Huge:
        def __len__(self):
            return 256 * 1024**2 + 1

    class Decoder:
        def __init__(self, *, memlimit):
            observed["memlimit"] = memlimit

        def decompress(self, raw, *, max_length):
            observed["max_length"] = max_length
            return Huge()

    monkeypatch.setattr(lzma, "LZMADecompressor", Decoder)
    with pytest.raises(ValueError, match="EXPANDED_LIMIT"):
        inspect_arm64_system_index(signed, index, key, **args)
    assert observed == {"memlimit": 128 * 1024**2, "max_length": 256 * 1024**2 + 1}


@pytest.mark.parametrize("attack", [None, "blob", "member", "link"])
def test_base_key_data_reuse_is_hash_bound_and_never_extracts_rootfs(tmp_path, attack):
    from scripts.prepare_arm64_system_runtime import selected_base_data

    path = tmp_path / "layer-0"
    body = b"inert key data"
    with tarfile.open(path, "w:gz") as archive:
        item = tarfile.TarInfo("usr/share/keyrings/fixture.pgp")
        item.size = len(body)
        if attack == "link":
            item.type = tarfile.SYMTYPE
            item.linkname = "/outside"
            item.size = 0
        archive.addfile(item, io.BytesIO(body) if item.isfile() else None)
    entries = {
        item.name: {
            "kind": "regular",
            "layer": 0,
            "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
    }
    sources = {str(path.absolute()): hashlib.sha256(path.read_bytes()).hexdigest()}
    if attack == "blob":
        sources[str(path.absolute())] = "0" * 64
    elif attack == "member":
        entries[item.name]["sha256"] = "0" * 64
    if attack:
        with pytest.raises(ValueError):
            selected_base_data(tmp_path, entries, (item.name,), sources)
    else:
        assert selected_base_data(tmp_path, entries, (item.name,), sources) == {item.name: body}
    assert list(tmp_path.iterdir()) == [path]
