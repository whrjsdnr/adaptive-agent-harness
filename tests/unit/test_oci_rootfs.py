"""Virtual layers never write payload paths or execute inspected ELF files."""

import gzip
import hashlib
import io
import tarfile
import time
from pathlib import Path

import pytest

from adaptive_agent_harness.porting.oci_rootfs import (
    FileInspection,
    apply_layer,
    image_path,
    inspect_archive_rootfs,
    static_dependency_closure,
)
from adaptive_agent_harness.runtime.oci_io import OCIIOControl


def regular(value=b"old"):
    return {
        "kind": "regular",
        "sha256": hashlib.sha256(value).hexdigest(),
        "size": len(value),
        "uid": 0,
        "gid": 0,
        "mode": 0o644,
    }


def test_whiteout_and_opaque_affect_lower_only_even_after_new_file():
    old = {"d": {"kind": "directory"}, "d/old": regular(), "other": regular()}
    new = regular(b"new")
    r = apply_layer(
        old,
        [("d/new", new), ("d/.wh..wh..opq", regular()), ("d/old", new), (".wh.other", regular())],
    )
    assert r["d/new"] == new and r["d/old"] == new and "other" not in r
    assert old["d/old"] != new


def test_hardlink_content_does_not_change_when_target_replaced_in_later_layer():
    old = regular()
    layer = apply_layer(
        {"a": old}, [("b", {"kind": "hardlink", "target": "a", "uid": 0, "gid": 0, "mode": 0o644})]
    )
    final = apply_layer(layer, [("a", regular(b"new"))])
    assert final["b"]["sha256"] == old["sha256"] != final["a"]["sha256"]


@pytest.mark.parametrize("name", ["../escape", "/etc/passwd", "a/../b", "bad\x00name"])
def test_member_escape_rejected(name):
    with pytest.raises(ValueError, match="ESCAPE"):
        image_path(name)


def test_virtual_parent_symlink_is_blocked_instead_of_host_extraction():
    with pytest.raises(ValueError, match="PARENT_ALIAS"):
        apply_layer({"a": {"kind": "symlink", "target": "/host"}}, [("a/file", regular())])


def test_hardlink_missing_or_metadata_difference_blocks():
    with pytest.raises(ValueError):
        apply_layer(
            {},
            [("b", {"kind": "hardlink", "target": "missing", "uid": 0, "gid": 0, "mode": 0o644})],
        )
    with pytest.raises(ValueError, match="METADATA"):
        apply_layer(
            {"a": regular()},
            [("b", {"kind": "hardlink", "target": "a", "uid": 1, "gid": 0, "mode": 0o644})],
        )


def fixture_archive(tmp_path, *, corrupt=False):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        t = tarfile.TarInfo("data")
        t.size = 4
        t.mode = 0o640
        t.uid = 65532
        t.gid = 65532
        tar.addfile(t, io.BytesIO(b"data"))
    expanded = raw.getvalue()
    blob = gzip.compress(expanded)
    path = tmp_path / "archive.bin"
    path.write_bytes(blob)
    st = path.stat()
    proof = {
        "archive_graph_verified": True,
        "archive": str(path),
        "bytes": len(blob),
        "manifest": {
            "layers": [{"digest": "sha256:" + hashlib.sha256(blob).hexdigest(), "size": len(blob)}]
        },
        "rootfs_diff_ids": [
            "sha256:" + ("0" * 64 if corrupt else hashlib.sha256(expanded).hexdigest())
        ],
        "blob_ranges": {hashlib.sha256(blob).hexdigest(): {"offset": 0, "size": len(blob)}},
        "identity": {
            "device": st.st_dev,
            "inode": st.st_ino,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "ctime_ns": st.st_ctime_ns,
            "mode": 0o644,
            "uid": st.st_uid,
            "gid": st.st_gid,
        },
    }
    return path, proof


def test_full_diffid_file_hash_permissions_and_no_extraction(tmp_path):
    path, proof = fixture_archive(tmp_path)
    before = path.read_bytes()
    out = inspect_archive_rootfs(
        proof, OCIIOControl(deadline=time.monotonic() + 10, observe=lambda: None)
    )
    assert out["entries"]["data"]["sha256"] == hashlib.sha256(b"data").hexdigest()
    assert out["entries"]["data"]["uid"] == 65532 and out["entries"]["data"]["mode"] == 0o640
    assert not (tmp_path / "data").exists() and path.read_bytes() == before


@pytest.mark.parametrize("kind", ["diffid", "limit", "identity", "pressure"])
def test_graph_expansion_identity_and_pressure_fail_closed(tmp_path, kind):
    path, proof = fixture_archive(tmp_path, corrupt=kind == "diffid")
    if kind == "identity":
        path.unlink()
        path.write_bytes(b"replaced")

    def observe():
        if kind == "pressure":
            raise RuntimeError("HOST_MEMORY_PRESSURE")

    with pytest.raises((ValueError, RuntimeError)):
        inspect_archive_rootfs(
            proof,
            OCIIOControl(deadline=time.monotonic() + 10, observe=observe),
            maximum_bytes=1 if kind == "limit" else 1024**2,
        )


def test_static_closure_resolves_image_links_without_host_ldd():
    elf = {
        "status": "STATIC_PARSED",
        "machine": 62,
        "needed": ["libtest.so"],
        "rpath": [],
        "runpath": [],
    }
    entries = {
        "bin": {"kind": "directory"},
        "bin/a": {**regular(), "elf": elf},
        "lib": {"kind": "directory"},
        "lib/libtest.so": {**regular(), "elf": {**elf, "needed": []}},
    }
    assert static_dependency_closure(entries, ["/bin/a"], ["/lib"])["static_paths_resolved"]
    del entries["lib/libtest.so"]
    assert static_dependency_closure(entries, ["/bin/a"], ["/lib"])["missing"]


def test_arm64_static_closure_does_not_accept_x86_provider():
    elf = {
        "status": "STATIC_PARSED",
        "machine": 183,
        "needed": ["libtest.so"],
        "rpath": [],
        "runpath": [],
    }
    entries = {
        "bin": {"kind": "directory"},
        "usr": {"kind": "directory"},
        "usr/lib": {"kind": "directory"},
        "usr/lib/aarch64-linux-gnu": {"kind": "directory"},
        "bin/a": {**regular(), "elf": elf},
        "usr/lib/aarch64-linux-gnu/libtest.so": {**regular(), "elf": {**elf, "needed": []}},
    }
    assert static_dependency_closure(entries, ["/bin/a"], [], machine=183)["static_paths_resolved"]
    entries["usr/lib/aarch64-linux-gnu/libtest.so"]["elf"]["machine"] = 62
    result = static_dependency_closure(entries, ["/bin/a"], [], machine=183)
    assert not result["static_paths_resolved"] and result["unknown"]
    assert not static_dependency_closure(entries, ["/bin/a"], [])["static_paths_resolved"]


def test_native_elf_is_parsed_as_bytes_never_loaded():
    inspect = FileInspection()
    with Path("/usr/bin/true").open("rb") as f:
        for raw in iter(lambda: f.read(4096), b""):
            inspect.consume(raw)
    out = inspect.result()
    assert out["elf"]["machine"] == 62 and "libc.so.6" in out["elf"]["needed"]


@pytest.mark.parametrize("tamper", [None, "hash", "mode", "missing", "link"])
def test_authenticated_payload_files_compared_without_install(tmp_path, monkeypatch, tamper):
    from types import SimpleNamespace

    from adaptive_agent_harness.porting.bridge_integration import verify_virtual_package_files

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        file = tarfile.TarInfo("./data")
        file.size = 3
        file.mode = 0o644
        tar.addfile(file, io.BytesIO(b"old"))
        link = tarfile.TarInfo("./link")
        link.type = tarfile.SYMTYPE
        link.linkname = "data"
        tar.addfile(link)
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.bridge_integration.verify_deb_artifact",
        lambda *_: {"sha256": "verified"},
    )
    monkeypatch.setattr(
        "subprocess.run", lambda *args, **kwargs: SimpleNamespace(stdout=raw.getvalue())
    )
    entries = {"data": regular(), "link": {"kind": "symlink", "target": "data"}}
    if tamper == "hash":
        entries["data"]["sha256"] = "0" * 64
    if tamper == "mode":
        entries["data"]["mode"] = 0o600
    if tamper == "missing":
        del entries["data"]
    if tamper == "link":
        entries["link"]["target"] = "other"
    result = verify_virtual_package_files(entries, tmp_path / "fixture.deb", {"package": "fixture"})
    assert result["verified"] is (tamper is None)
