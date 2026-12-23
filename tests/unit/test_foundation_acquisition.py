"""Offline byte fixtures only. Never contact a Registry, install or execute a guest."""

import gzip
import hashlib
import io
import json
import lzma
import struct
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import arm64_foundation_acquisition as acquisition
from scripts.vision_dependency_metadata import ACTIONS, save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting import foundation_artifacts
from adaptive_agent_harness.porting.foundation_artifacts import (
    LimitedReader,
    inspect_base,
    inspect_qemu_deb,
    inspect_tar,
    verify_oci_documents,
)


@pytest.fixture(autouse=True)
def prohibit_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("REAL_NETWORK_FORBIDDEN_IN_OFFLINE_FIXTURE")

    monkeypatch.setattr(acquisition.http.client, "HTTPSConnection", forbidden)


def tar_bytes(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, body, kind in files:
            member = tarfile.TarInfo(name)
            member.mode = 0o644
            if kind == "regular":
                member.size = len(body)
                archive.addfile(member, io.BytesIO(body))
            else:
                member.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                member.linkname = body
                archive.addfile(member)
    return buffer.getvalue()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def base_fixture(root, *, architecture="arm64", bad_diffid=False):
    original = tar_bytes([("old", b"removed", "regular"), ("keep", b"kept", "regular")])
    update = tar_bytes([(".wh.old", b"", "regular"), ("file", b"data", "regular")])
    compressed = [gzip.compress(original), gzip.compress(update)]
    config = json.dumps(
        {
            "architecture": architecture,
            "os": "linux",
            "rootfs": {
                "type": "layers",
                "diff_ids": [
                    "sha256:" + digest(original),
                    "sha256:" + ("0" * 64 if bad_diffid else digest(update)),
                ],
            },
            "config": {"Cmd": ["python3"]},
        }
    ).encode()
    blobs = [
        {
            "digest": "sha256:" + digest(config),
            "size": len(config),
            "mediaType": "application/vnd.oci.image.config.v1+json",
        }
    ]
    blobs += [
        {
            "digest": "sha256:" + digest(raw),
            "size": len(raw),
            "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
        }
        for raw in compressed
    ]
    manifest = json.dumps({"schemaVersion": 2, "config": blobs[0], "layers": blobs[1:]}).encode()
    candidate = {
        "manifest": {"digest": "sha256:" + digest(manifest), "size_bytes": len(manifest)},
        "blobs": [
            {"digest": row["digest"], "size_bytes": row["size"], "media_type": row["mediaType"]}
            for row in blobs
        ],
    }
    for name, raw in [
        ("manifest", manifest),
        ("config", config),
        *[(f"layer-{i}", raw) for i, raw in enumerate(compressed)],
    ]:
        (root / name).write_bytes(raw)
    return candidate


def elf(machine=62, header_type=None):
    data = bytearray(64 + (56 if header_type is not None else 0))
    data[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", data, 18, machine)
    struct.pack_into("<Q", data, 32, 64)
    struct.pack_into("<HH", data, 54, 56, int(header_type is not None))
    if header_type is not None:
        struct.pack_into("<I", data, 64, header_type)
    return bytes(data)


def deb_fixture(root, machine=62, header_type=None, architecture="amd64", binary=None):
    control = f"Package: qemu-user-static\nVersion: 1:test\nArchitecture: {architecture}\n".encode()
    pieces = [
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", gzip.compress(tar_bytes([("./control", control, "regular")]))),
        (
            "data.tar.xz",
            lzma.compress(
                tar_bytes(
                    [
                        (
                            "./usr/bin/qemu-aarch64-static",
                            elf(machine, header_type) if binary is None else binary,
                            "regular",
                        )
                    ]
                )
            ),
        ),
    ]
    raw = b"!<arch>\n"
    for name, body in pieces:
        raw += f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(body):<10}`\n".encode() + body
        if len(body) % 2:
            raw += b"\n"
    path = root / "qemu.deb"
    path.write_bytes(raw)
    return {"version": "1:test", "sha256": digest(raw), "size_bytes": len(raw)}


def test_real_stream_hashes_diffids_and_whiteouts_without_extraction(tmp_path):
    candidate = base_fixture(tmp_path)
    result = inspect_base(tmp_path, candidate)
    assert "old" not in result["entries"]
    assert result["entries"]["keep"]["sha256"] == digest(b"kept")
    assert result["entries"]["file"]["sha256"] == digest(b"data")
    assert not (tmp_path / "file").exists()
    assert not result["runtime_executed"]


@pytest.mark.parametrize(
    ("architecture", "bad_diffid", "error"),
    [("amd64", False, "ARCHITECTURE"), ("arm64", True, "DIFFID_MISMATCH")],
)
def test_static_base_fails_wrong_architecture_or_diffid(tmp_path, architecture, bad_diffid, error):
    candidate = base_fixture(tmp_path, architecture=architecture, bad_diffid=bad_diffid)
    with pytest.raises(ValueError, match=error):
        inspect_base(tmp_path, candidate)


def test_modified_layer_and_manifest_cannot_be_accepted(tmp_path):
    candidate = base_fixture(tmp_path)
    (tmp_path / "layer-0").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="LAYER_SHA_SIZE"):
        inspect_base(tmp_path, candidate)
    with pytest.raises(ValueError, match="MANIFEST_SHA_SIZE"):
        verify_oci_documents(b"{}", (tmp_path / "config").read_bytes(), candidate)


@pytest.mark.parametrize(
    ("name", "target", "kind"),
    [
        ("../host", b"bad", "regular"),
        ("a/link", "../../host", "symlink"),
        ("link", "../../host", "hardlink"),
    ],
)
def test_tar_escape_rejected_before_any_filesystem_write(name, target, kind):
    with pytest.raises(ValueError, match="ESCAPE|PATH"):
        inspect_tar(LimitedReader(io.BytesIO(tar_bytes([(name, target, kind)])), lambda: None))


def test_decompression_bound_precedes_tar_extended_header_allocation():
    reader = LimitedReader(io.BytesIO(b"x" * 50), lambda: None, maximum=10)
    with pytest.raises(ValueError, match="EXPANSION_LIMIT"):
        reader.read(50)


def test_qemu_host_static_binary_and_deb_control_inspected_only(tmp_path):
    candidate = deb_fixture(tmp_path)
    result = inspect_qemu_deb(tmp_path / "qemu.deb", candidate)
    assert result["binary"]["sha256"] == digest(elf())
    assert result["binary"]["elf_program_headers"]["machine"] == 62
    assert not result["installed"] and not result["executed"]
    assert not (tmp_path / "usr").exists()


@pytest.mark.parametrize(
    ("machine", "header_type", "architecture", "error"),
    [
        (183, None, "amd64", "HOST_ELF"),
        (62, 3, "amd64", "HOST_ELF"),
        (62, 2, "amd64", "HOST_ELF"),
        (62, None, "arm64", "CONTROL_IDENTITY"),
    ],
)
def test_wrong_host_or_dynamic_qemu_is_not_static(
    tmp_path, machine, header_type, architecture, error
):
    candidate = deb_fixture(tmp_path, machine, header_type, architecture)
    with pytest.raises(ValueError, match=error):
        inspect_qemu_deb(tmp_path / "qemu.deb", candidate)


@pytest.mark.parametrize(
    "url",
    [
        "http://production.cloudflare.docker.com/registry-v2/docker/registry/v2/blobs/sha256/aa/"
        + "a" * 64
        + "/data",
        "https://evil.test/registry-v2/docker/registry/v2/blobs/sha256/aa/" + "a" * 64 + "/data",
        "https://production.cloudflare.docker.com/other/" + "a" * 64 + "/data",
        "https://user@production.cloudflare.docker.com/registry-v2/docker/registry/v2/blobs/sha256/aa/"
        + "a" * 64
        + "/data",
    ],
)
def test_unsafe_redirects_rejected(url):
    assert not acquisition.redirect_allowed(url, "a" * 64, sorted(acquisition.CDN))


def test_digest_specific_https_redirect_is_proposed_not_auto_authorized():
    url = (
        "https://production.cloudflare.docker.com/registry-v2/docker/registry/v2/blobs/sha256/aa/"
        + "a" * 64
        + "/data?signature=opaque"
    )
    assert acquisition.redirect_allowed(url, "a" * 64, sorted(acquisition.CDN))
    assert not acquisition.redirect_allowed(url, "b" * 64, sorted(acquisition.CDN))


def fixture_execution(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    candidate = base_fixture(source)
    qemu = deb_fixture(source)
    scope = {
        "operation": acquisition.OPERATION,
        "session_id": "fixture-session",
        "run_id": "fixture-run",
        "maximum_seconds": 60,
        "maximum_requests": 13,
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "execution_root": str(tmp_path / "execution"),
        "token_url": acquisition.TOKEN,
        "token_body_limit": 65536,
        "request_timeout_seconds": 10,
        "minimum_free_bytes": 0,
        "protection": {"minimum_available_bytes": 0},
        "redirect_hosts": sorted(acquisition.CDN),
        "base": candidate,
        "qemu": qemu,
        "ca_file": "UNUSED_FAKE_TRANSPORT",
    }
    scope["items"] = [
        {
            "name": name,
            "url": "https://registry-1.docker.io/v2/library/python/" + name,
            "sha256": sha(p),
            "size_bytes": p.stat().st_size,
            "redirect": name == "config",
        }
        for name in ("manifest", "config", "layer-0", "layer-1", "qemu.deb")
        if (p := source / name).is_file()
    ]
    monkeypatch.setattr(acquisition, "validate", lambda *a: {"scope": scope})
    sample = SimpleNamespace(
        available_bytes=10**12,
        memory_full_avg10=0,
        swap_used_bytes=0,
        oom_kill_count=0,
        model_dump=lambda **k: {"scope": "OFFLINE_FIXTURE"},
    )
    monkeypatch.setattr(
        acquisition, "LinuxBuildHostSampler", lambda *a, **k: SimpleNamespace(sample=lambda: sample)
    )
    # Unit-only child response. The standalone offline driver exercises the
    # actual read-only child without weakening conftest's subprocess sandbox.
    monkeypatch.setattr(
        acquisition.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout=json.dumps(acquisition.restore(Path(scope["execution_root"])))
        ),
    )
    return scope, source


def test_offline_transport_full_lifecycle_audit_independent_restore_and_no_token_leak(
    monkeypatch, tmp_path
):
    scope, source = fixture_execution(monkeypatch, tmp_path)
    calls = []
    token = "OFFLINE-SECRET-TOKEN"

    def fake(url, headers, limit, timeout, target, check, ca):
        calls.append((url, dict(headers)))
        check()
        if url == acquisition.TOKEN:
            return 200, {}, json.dumps({"token": token}).encode()
        if url.endswith("/config"):
            value = next(row for row in scope["items"] if row["name"] == "config")
            return (
                307,
                {
                    "location": "https://production.cloudflare.docker.com/registry-v2/docker/registry/v2/blobs/sha256/aa/"
                    + value["sha256"]
                    + "/data?signature=secret"
                },
                b"",
            )
        name = "config" if "cloudflare" in url else url.rsplit("/", 1)[1]
        target.write_bytes((source / name).read_bytes())
        return 200, {}, b""

    result = acquisition.execute(tmp_path / "unused.json", "a" * 64, [], transport=fake)
    assert result["status"] == "COMPLETED_STATIC_ACQUISITION_ONLY"
    assert result["requests_used"] == 7 and result["restored"]["audit"]["chain_verified"]
    assert next(headers for url, headers in calls if "cloudflare" in url) == {}
    root = Path(scope["execution_root"])
    assert json.loads((root / "ledger.json").read_text())["status"] == "PENDING_INDEPENDENT_RESTORE"
    assert not any(token.encode() in p.read_bytes() for p in root.iterdir() if p.is_file())
    with pytest.raises(FileExistsError):
        acquisition.execute(tmp_path / "unused.json", "a" * 64, [], transport=fake)


def test_first_failure_halts_and_preserves_evidence_without_retry(monkeypatch, tmp_path):
    scope, _ = fixture_execution(monkeypatch, tmp_path)
    calls = []

    def fake(url, headers, limit, timeout, target, check, ca):
        calls.append(url)
        if target is None:
            return 200, {}, b'{"token":"fixture"}'
        target.write_bytes(b"invalid")
        return 200, {}, b""

    result = acquisition.execute(tmp_path / "unused.json", "a" * 64, [], transport=fake)
    assert result["status"] == "HALTED" and len(calls) == 2
    assert (Path(scope["execution_root"]) / "manifest.partial").read_bytes() == b"invalid"
    assert result["restored"]["audit"]["chain_verified"]


def test_exact_review_grants_required_before_session_or_network(tmp_path):
    path = tmp_path / "review.json"
    scope = {
        "operation": acquisition.OPERATION,
        "mode": "DEV_TEST",
        "execution_root": str(tmp_path / "execution"),
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "implementation_sha256": acquisition.implementation_hash(),
        "maximum_requests": 13,
        "maximum_seconds": 600,
        "token_url": acquisition.TOKEN,
        "token_body_limit": 65536,
        "redirect_hosts": sorted(acquisition.CDN),
        "base": {
            "manifest": {
                "digest": "sha256:16bf2b5c59a08523519d3c8589deca849285dee1d62a3653e124c3dba340f15e"
            },
            "manifest_url": "unused",
            "blobs": [],
        },
        "qemu": {
            "url": "unused",
            "sha256": "5bb397f66063efa349f6fd5cb3b68cd96f29edd0994e4ba5115cf0859a716bf0",
            "size_bytes": 2,
        },
        "bound_files": {},
    }
    scope["base"]["manifest"]["size_bytes"] = 1
    scope["items"] = acquisition.requests(scope["base"], scope["qemu"])
    scope["artifact_bytes"] = 3
    scope["command"] = acquisition.execution_command(path)
    scope["command_sha256"] = content_hash(scope["command"])
    save(tmp_path, path.name, {"scope": scope, "scope_sha256": content_hash(scope)})
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=content_hash(scope),
            expires_at=scope["expires_at"],
            approved_by="OFFLINE_FIXTURE_ONLY",
        ).model_dump(mode="json")
        for a in ACTIONS
    ]
    with pytest.raises(ValueError, match="APPROVAL_BINDING"):
        acquisition.execute(path, sha(path), grants)
    assert not (tmp_path / "execution").exists()


def test_standalone_python_without_default_ca_still_requires_system_tls(monkeypatch):
    monkeypatch.setattr(
        acquisition.ssl, "get_default_verify_paths", lambda: SimpleNamespace(cafile=None)
    )
    path = acquisition.system_ca_file()
    assert path == Path("/etc/ssl/certs/ca-certificates.crt").resolve()
    context = acquisition.ssl.create_default_context(cafile=str(path))
    assert context.check_hostname and context.verify_mode == acquisition.ssl.CERT_REQUIRED


def test_empty_ca_bundle_is_rejected_offline(monkeypatch, tmp_path):
    monkeypatch.setattr(
        acquisition.ssl, "get_default_verify_paths", lambda: SimpleNamespace(cafile=None)
    )
    path = tmp_path / "ca.pem"
    path.write_bytes(b"")
    with pytest.raises(acquisition.ssl.SSLError):
        acquisition.system_ca_file(path)


def test_resource_failure_halts_before_first_request(monkeypatch, tmp_path):
    scope, _ = fixture_execution(monkeypatch, tmp_path)
    bad = SimpleNamespace(
        available_bytes=10**12,
        memory_full_avg10=11,
        swap_used_bytes=0,
        oom_kill_count=0,
        model_dump=lambda **k: {"memory_full_avg10": 11},
    )
    monkeypatch.setattr(
        acquisition, "LinuxBuildHostSampler", lambda *a, **k: SimpleNamespace(sample=lambda: bad)
    )

    def forbidden(*args):
        pytest.fail("Resource protection must run before transport")

    result = acquisition.execute(tmp_path / "unused.json", "a" * 64, [], transport=forbidden)
    assert result["status"] == "HALTED" and result["requests_used"] == 0
    assert result["failure"]["reason"] == "FOUNDATION_RESOURCE_PROTECTION"
    assert result["restored"]["audit"]["chain_verified"]


def test_tls_failure_counted_once_with_audit_and_no_retry(monkeypatch, tmp_path):
    fixture_execution(monkeypatch, tmp_path)

    def broken(*args):
        raise acquisition.ssl.SSLError("OFFLINE_TLS_FIXTURE")

    result = acquisition.execute(tmp_path / "unused.json", "a" * 64, [], transport=broken)
    assert result["status"] == "HALTED" and result["requests_used"] == 1
    assert result["failure"]["type"] == "SSLError"


def test_https_reader_bounds_body_and_closes_connection(monkeypatch, tmp_path):
    closed = []
    response = SimpleNamespace(
        status=200, getheaders=lambda: [], read=io.BytesIO(b"too-large").read
    )
    connection = SimpleNamespace(
        request=lambda *a, **k: None,
        getresponse=lambda: response,
        close=lambda: closed.append(True),
    )
    monkeypatch.setattr(acquisition.http.client, "HTTPSConnection", lambda *a, **k: connection)
    with pytest.raises(ValueError, match="RESPONSE_SIZE"):
        acquisition.https(
            "https://registry-1.docker.io/v2/library/python/blobs/fixture",
            {},
            2,
            5,
            tmp_path / "partial",
            lambda: None,
            str(acquisition.system_ca_file()),
        )
    assert closed == [True]
    assert (tmp_path / "partial").read_bytes() == b""


def test_zstd_deb_uses_bounded_host_static_parser(monkeypatch, tmp_path):
    # Opaque zstd fixture bodies; emulate only host decompression, not ELF checks.
    control = b"Package: qemu-user-static\nVersion: 1:test\nArchitecture: amd64\n"
    decoded = {
        "control.tar": tar_bytes([("control", control, "regular")]),
        "data.tar": tar_bytes([("usr/bin/qemu-aarch64-static", elf(), "regular")]),
    }
    raw = b"!<arch>\n"
    for name, body in [
        ("debian-binary", b"2.0\n"),
        ("control.tar.zst", b"opaque"),
        ("data.tar.zst", b"opaque"),
    ]:
        raw += f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(body):<10}`\n".encode() + body
        if len(body) % 2:
            raw += b"\n"
    path = tmp_path / "qemu.deb"
    path.write_bytes(raw)
    seen = []

    def decompressed(path, prefix):
        seen.append(prefix)
        return io.BytesIO(decoded[prefix])

    monkeypatch.setattr(foundation_artifacts, "host_deb_tar", decompressed)
    result = inspect_qemu_deb(
        path, {"sha256": digest(raw), "size_bytes": len(raw), "version": "1:test"}
    )
    assert seen == ["control.tar", "data.tar"]
    assert result["binary"]["sha256"] == digest(elf())
    assert not result["executed"]


def test_host_static_parser_is_reaped_on_consumer_failure(monkeypatch, tmp_path):
    state = {"exit": None, "terminated": False}

    class Child:
        stdout = io.BytesIO(b"inert archive")

        def poll(self):
            return state["exit"]

        def wait(self, timeout):
            state["exit"] = 0
            return 0

        def terminate(self):
            state["terminated"] = True

    calls = []

    def spawn(argv, **kwargs):
        calls.append(argv)
        return Child()

    monkeypatch.setattr(foundation_artifacts.subprocess, "Popen", spawn)
    with pytest.raises(ValueError, match="fixture consumer"):
        with foundation_artifacts.host_deb_tar(tmp_path / "inert.deb", "data.tar"):
            raise ValueError("fixture consumer")
    assert state["terminated"] and state["exit"] == 0
    assert calls[0][0:2] == ["/usr/bin/dpkg-deb", "--fsys-tarfile"]


def static_pie(needed=False):
    strings = b"libc.so.6\0" if needed else b"\0"
    dynsize = 64 if needed else 48
    string_offset = 176 + dynsize
    raw = bytearray(string_offset + len(strings))
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<HH", raw, 16, 3, 62)
    struct.pack_into("<Q", raw, 32, 64)
    struct.pack_into("<HH", raw, 54, 56, 2)
    struct.pack_into("<IIQQQQQQ", raw, 64, 1, 5, 0, 0, 0, len(raw), len(raw), 4096)
    struct.pack_into("<IIQQQQQQ", raw, 120, 2, 6, 176, 176, 176, dynsize, dynsize, 8)
    struct.pack_into("<qQqQ", raw, 176, 5, string_offset, 10, len(strings))
    if needed:
        struct.pack_into("<qQ", raw, 208, 1, 0)
    raw[string_offset:] = strings
    return bytes(raw)


def test_static_pie_self_relocation_is_not_an_external_loader(tmp_path):
    candidate = deb_fixture(tmp_path, binary=static_pie())
    result = inspect_qemu_deb(tmp_path / "qemu.deb", candidate)
    assert result["linkage"] == "STATIC_PIE_NO_NEEDED_NO_INTERP"
    assert result["binary"]["elf"]["needed"] == []
    assert result["binary"]["elf"]["interpreter"] is None


def test_pie_with_external_dt_needed_is_still_rejected(tmp_path):
    candidate = deb_fixture(tmp_path, binary=static_pie(needed=True))
    with pytest.raises(ValueError, match="HOST_ELF_REQUIRED"):
        inspect_qemu_deb(tmp_path / "qemu.deb", candidate)
