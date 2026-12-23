import gzip
import hashlib
import io
import lzma
import tarfile
import zipfile

import pytest

from adaptive_agent_harness.runtime.arm64_archive_sources import Arm64ArchiveSources


@pytest.mark.parametrize("kind", ["zip", "tar", "gzip"])
def test_real_fixture_archive_streams_without_extracting(tmp_path, kind):
    path = tmp_path / "archive"
    if kind == "zip":
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("usr/file", b"fixture")
    else:
        with tarfile.open(path, "w:gz" if kind == "gzip" else "w") as archive:
            info = tarfile.TarInfo("./usr/file")
            info.size = 7
            archive.addfile(info, io.BytesIO(b"fixture"))
    reader = Arm64ArchiveSources(
        {
            str(path): {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "kind": "EXISTING_ZIP_MEMBER" if kind == "zip" else "EXISTING_OCI_LAYER_MEMBER",
            }
        },
        check=lambda: None,
    )
    result = [(name, body.read()) for name, body in reader(str(path), {"usr/file"})]
    assert result == [("usr/file", b"fixture")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["archive"]


def test_archive_hash_and_canonical_duplicate_fail(tmp_path):
    path = tmp_path / "archive"
    with tarfile.open(path, "w") as archive:
        for name in ["usr/file", "./usr/file"]:
            info = tarfile.TarInfo(name)
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
    pins = {str(path): {"sha256": "a" * 64, "kind": "EXISTING_OCI_LAYER_MEMBER"}}
    with pytest.raises(ValueError, match="SOURCE_SHA"):
        list(Arm64ArchiveSources(pins, check=lambda: None)(str(path), {"usr/file"}))
    pins[str(path)]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    reader = Arm64ArchiveSources(pins, check=lambda: None)
    with pytest.raises(ValueError, match="DUPLICATE"):
        for _, body in reader(str(path), {"usr/file"}):
            body.read()


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_selected_tar_link_is_not_a_regular_source(tmp_path, link_kind):
    path = tmp_path / "source.tar"
    with tarfile.open(path, "w") as archive:
        info = tarfile.TarInfo("usr/file")
        info.type = tarfile.SYMTYPE if link_kind == "symlink" else tarfile.LNKTYPE
        info.linkname = "/outside"
        archive.addfile(info)
    pins = {
        str(path): {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "kind": "EXISTING_OCI_LAYER_MEMBER",
        }
    }
    with pytest.raises(ValueError, match="NON_REGULAR_SOURCE"):
        list(Arm64ArchiveSources(pins, check=lambda: None)(str(path), {"usr/file"}))


def test_expansion_cap_stops_before_selected_body(tmp_path):
    path = tmp_path / "source.tar"
    with tarfile.open(path, "w") as archive:
        info = tarfile.TarInfo("usr/file")
        info.size = 100
        archive.addfile(info, io.BytesIO(b"x" * 100))
    pins = {
        str(path): {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "kind": "EXISTING_OCI_LAYER_MEMBER",
        }
    }
    with pytest.raises((ValueError, RuntimeError), match="LIMIT"):
        list(
            Arm64ArchiveSources(pins, check=lambda: None, maximum_tar_bytes=10)(
                str(path), {"usr/file"}
            )
        )


def test_security_headers_record_privilege_caps_links_and_devices_without_extraction(tmp_path):
    path = tmp_path / "base.tar"
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as source:
        info = tarfile.TarInfo("usr/bin/tool")
        info.size = 7
        info.mode = 0o4755
        info.uid = 0
        info.gid = 42
        info.pax_headers = {"SCHILY.xattr.security.capability": "fixture-capability"}
        source.addfile(info, io.BytesIO(b"fixture"))
        device = tarfile.TarInfo("dev/special")
        device.type = tarfile.CHRTYPE
        source.addfile(device)
    pins = {
        str(path): {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "kind": "EXISTING_OCI_LAYER_MEMBER",
        }
    }
    result = Arm64ArchiveSources(pins, check=lambda: None).inspect_oci_security_headers(
        str(path), {"usr/bin/tool"}
    )
    row = result["entries"]["usr/bin/tool"]
    assert row["mode"] == 0o4755 and row["uid"] == 0 and row["gid"] == 42
    assert row["sha256"] == hashlib.sha256(b"fixture").hexdigest()
    assert row["capability_metadata"] and result["device_nodes_in_scanned_layer"] == ["dev/special"]
    assert not result["extracted"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["base.tar"]


def deb_fixture(path, payload, suffix):
    raw = b"!<arch>\n"
    for name, body in [
        ("debian-binary", b"2.0\n"),
        ("control.tar", b""),
        ("data.tar" + suffix, payload),
    ]:
        raw += f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(body):<10}`\n".encode() + body
        raw += b"\n" if len(body) % 2 else b""
    path.write_bytes(raw)
    return {
        str(path): {"sha256": hashlib.sha256(raw).hexdigest(), "kind": "EXISTING_DEB_DATA_MEMBER"}
    }


@pytest.mark.parametrize("suffix", ["", ".gz", ".xz"])
def test_deb_in_process_does_not_spawn_or_extract(tmp_path, suffix):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        item = tarfile.TarInfo("./usr/file")
        item.size = 7
        archive.addfile(item, io.BytesIO(b"fixture"))
    raw = stream.getvalue()
    payload = (
        gzip.compress(raw) if suffix == ".gz" else lzma.compress(raw) if suffix == ".xz" else raw
    )
    path = tmp_path / "fixture.deb"
    pins = deb_fixture(path, payload, suffix)
    reader = Arm64ArchiveSources(pins, check=lambda: None, deb_backend="in_process")
    assert [(n, b.read()) for n, b in reader(str(path), {"usr/file"})] == [("usr/file", b"fixture")]
    assert [x.name for x in tmp_path.iterdir()] == ["fixture.deb"]


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "escape", "expansion", "crc", "zstd"])
def test_inprocess_deb_boundaries_fail_without_host_fallback(tmp_path, attack):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        item = tarfile.TarInfo("../../outside" if attack == "escape" else "usr/file")
        if attack in {"symlink", "hardlink"}:
            item.type = tarfile.SYMTYPE if attack == "symlink" else tarfile.LNKTYPE
            item.linkname = "/outside"
            archive.addfile(item)
        else:
            item.size = 7
            archive.addfile(item, io.BytesIO(b"fixture"))
    payload = lzma.compress(stream.getvalue())
    if attack == "crc":
        payload = payload[:-2] + b"xx"
    path = tmp_path / "fixture.deb"
    pins = deb_fixture(path, payload, ".zst" if attack == "zstd" else ".xz")
    reader = Arm64ArchiveSources(
        pins,
        check=lambda: None,
        deb_backend="in_process",
        maximum_tar_bytes=10 if attack == "expansion" else 1024**2,
    )
    with pytest.raises((ValueError, lzma.LZMAError)):
        for _, body in reader(str(path), {"usr/file", "../../outside"}):
            body.read()
    assert [x.name for x in tmp_path.iterdir()] == ["fixture.deb"]
