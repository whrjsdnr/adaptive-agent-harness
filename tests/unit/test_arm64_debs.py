"""Offline byte fixtures only; no network, package install, Docker or ARM execution."""

import hashlib
import io
import json
import struct
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from scripts import arm64_system_debs as adapter
from scripts import vision_dependency_metadata as session

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.arm64_debs import inspect_system_deb, merge_system_files
from adaptive_agent_harness.runtime.managed import implementation_hash


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("NETWORK_FORBIDDEN_IN_OFFLINE_TEST")

    monkeypatch.setattr("http.client.HTTPSConnection", forbidden)


def deb_fixture(
    tmp_path,
    *,
    name="usr/lib/libfixture.so",
    body=None,
    mode=0o644,
    kind="regular",
    target="",
    architecture="arm64",
    control_version="1",
    extra=(),
):
    elf = bytearray(64)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, 183)
    struct.pack_into("<HH", elf, 54, 56, 0)
    body = bytes(elf) if body is None else body

    def archive(files):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            for path, data, entry_kind in files:
                item = tarfile.TarInfo(path)
                item.mode = mode
                if entry_kind == "regular":
                    item.size = len(data)
                    tar.addfile(item, io.BytesIO(data))
                else:
                    item.type = tarfile.SYMTYPE if entry_kind == "symlink" else tarfile.LNKTYPE
                    item.linkname = target
                    tar.addfile(item)
        return out.getvalue()

    control = (
        f"Package: fixture\nVersion: {control_version}\nArchitecture: {architecture}\n".encode()
    )
    parts = [
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", archive([("control", control, "regular")])),
        ("data.tar.gz", archive([(name, body, kind), *extra])),
    ]
    raw = b"!<arch>\n"
    for filename, data in parts:
        header = f"{filename + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode()
        assert len(header) == 60
        raw += header + data + (b"\n" if len(data) % 2 else b"")
    path = tmp_path / "fixture_1_arm64.deb"
    path.write_bytes(raw)
    pin = {
        "package": "fixture",
        "version": "1",
        "architecture": architecture,
        "filename": path.name,
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    return path, pin


def test_authenticated_ar_control_data_and_native_bytes_are_inert(tmp_path):
    path, pin = deb_fixture(tmp_path)
    before = path.read_bytes()
    result = inspect_system_deb(path, pin)
    assert result["native_files"][0]["machine"] == 183
    assert result["symbol_closure"] == "UNKNOWN"
    assert not result["installed"] and not result["runtime_verified"]
    assert not result["maintainer_scripts_executed"]
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("change", ["sha", "size", "version", "architecture", "relation"])
def test_sha_control_abi_and_signed_relations_cannot_drift(tmp_path, change):
    path, pin = deb_fixture(tmp_path)
    if change == "sha":
        pin["sha256"] = "0" * 64
    if change == "size":
        pin["size_bytes"] += 1
    if change == "version":
        pin["version"] = "2"
    if change == "architecture":
        pin["architecture"] = "all"
    if change == "relation":
        pin["Depends"] = "unapproved-dependency"
    with pytest.raises(ValueError):
        inspect_system_deb(path, pin)


@pytest.mark.parametrize("name", ["../escape", "/etc/escape", "usr/../escape", "usr/.wh.lib"])
def test_path_traversal_and_oci_whiteouts_never_apply_to_debs(tmp_path, name):
    path, pin = deb_fixture(tmp_path, name=name, body=b"inert")
    with pytest.raises(ValueError):
        inspect_system_deb(path, pin)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_links_cannot_escape_virtual_package_root(tmp_path, kind):
    path, pin = deb_fixture(tmp_path, kind=kind, target="../../../../../escape")
    with pytest.raises(ValueError):
        inspect_system_deb(path, pin)


@pytest.mark.parametrize("mode", [0o666, 0o777, 0o4755, 0o2755])
def test_writable_and_setid_members_are_rejected(tmp_path, mode):
    path, pin = deb_fixture(tmp_path, mode=mode)
    with pytest.raises(ValueError, match="PERMISSIONS"):
        inspect_system_deb(path, pin)


def test_content_block_and_wrong_elf_are_not_approval_exceptions(tmp_path):
    path, pin = deb_fixture(tmp_path, body=("sk-" + "x" * 40).encode())
    with pytest.raises(ValueError):
        inspect_system_deb(path, pin)


@pytest.mark.parametrize("tag,value", [(15, "$ORIGIN"), (15, "$ORIGIN/libs"), (29, "/tmp")])
def test_system_rpath_never_inherits_pillow_or_opencv_approval(tmp_path, tag, value):
    raw = bytearray(1024)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, 183)
    struct.pack_into("<Q", raw, 32, 64)
    struct.pack_into("<HH", raw, 54, 56, 2)
    struct.pack_into("<IIQQQQQQ", raw, 64, 1, 0, 0, 0, 0, 1024, 1024, 1)
    struct.pack_into("<IIQQQQQQ", raw, 120, 2, 0, 512, 512, 0, 64, 64, 1)
    text = b"\0" + value.encode() + b"\0"
    raw[768 : 768 + len(text)] = text
    for index, pair in enumerate(((5, 768), (10, len(text)), (tag, 1), (0, 0))):
        struct.pack_into("<qQ", raw, 512 + 16 * index, *pair)
    path, pin = deb_fixture(tmp_path, body=bytes(raw))
    with pytest.raises(ValueError, match="ELF_POLICY|RPATH_APPROVAL_REQUIRED"):
        inspect_system_deb(path, pin)


def test_runpath_beyond_small_prefix_never_escapes_system_deb_policy(tmp_path):
    # A real layout failure: LLVM's string table extends beyond4MiB. The whole
    # native file must remain inert while the larger bounded prefix reveals it.
    size, strings = 6 * 1024**2, 5 * 1024**2
    raw = bytearray(size)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, 183)
    struct.pack_into("<Q", raw, 32, 64)
    struct.pack_into("<HH", raw, 54, 56, 2)
    struct.pack_into("<IIQQQQQQ", raw, 64, 1, 0, 0, 0, 0, size, size, 1)
    struct.pack_into("<IIQQQQQQ", raw, 120, 2, 0, 512, 512, 0, 64, 64, 1)
    text = b"\0$ORIGIN/../lib\0"
    raw[strings : strings + len(text)] = text
    for index, pair in enumerate(((5, strings), (10, len(text)), (29, 1), (0, 0))):
        struct.pack_into("<qQ", raw, 512 + 16 * index, *pair)
    path, pin = deb_fixture(tmp_path, body=bytes(raw))
    with pytest.raises(ValueError, match="RPATH_APPROVAL_REQUIRED"):
        inspect_system_deb(path, pin)


@pytest.mark.parametrize(
    "status",
    ["UNKNOWN_STRING_PREFIX_LIMIT", "UNKNOWN_PROGRAM_HEADER_LIMIT", "UNKNOWN_DYNAMIC_STRINGS"],
)
def test_incomplete_dynamic_inspection_blocks_static_acceptance(tmp_path, monkeypatch, status):
    from adaptive_agent_harness.porting.oci_rootfs import FileInspection

    original = FileInspection.result

    def incomplete(inspection):
        result = original(inspection)
        if "elf" in result:
            result["elf"] = {"status": status, "machine": 183}
        return result

    monkeypatch.setattr(FileInspection, "result", incomplete)
    path, pin = deb_fixture(tmp_path)
    with pytest.raises(ValueError, match="ELF_DYNAMIC_UNVERIFIED"):
        inspect_system_deb(path, pin)


def test_duplicate_normalized_members_and_expansion_are_bounded(tmp_path, monkeypatch):
    path, pin = deb_fixture(tmp_path, extra=(("./usr/lib/libfixture.so", b"different", "regular"),))
    with pytest.raises(ValueError, match="DUPLICATE_PATH"):
        inspect_system_deb(path, pin)
    from adaptive_agent_harness.porting import arm64_debs

    monkeypatch.setattr(arm64_debs, "MAX_EXPANDED", 32)
    path, pin = deb_fixture(tmp_path)
    with pytest.raises(ValueError, match="EXPANSION_LIMIT"):
        inspect_system_deb(path, pin)


def test_x86_elf_is_never_accepted_as_arm64(tmp_path):
    raw = bytearray(64)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, 62)
    path, pin = deb_fixture(tmp_path, body=bytes(raw))
    with pytest.raises(ValueError, match="ARCHITECTURE"):
        inspect_system_deb(path, pin)


def test_virtual_overlay_rejects_conflict_but_records_identical_shared_file():
    item = {"kind": "regular", "mode": 0o644, "uid": 0, "gid": 0, "sha256": "a" * 64, "size": 1}
    base = {"usr": {"kind": "directory"}, "usr/file": item}
    package = {"package": "fixture", "files": {"usr/file": dict(item)}}
    result = merge_system_files(base, [package])
    assert result["shared_identical"] and not result["dependency_lock_verified"]
    package["files"]["usr/file"]["sha256"] = "b" * 64
    with pytest.raises(ValueError, match="FILE_CONFLICT"):
        merge_system_files(base, [package])
    assert base["usr/file"]["sha256"] == "a" * 64


@pytest.fixture
def review_fixture(tmp_path, monkeypatch):
    plan = adapter.pinned_plan()
    ca = tmp_path / "ca.pem"
    ca.write_text("not used for fixture TLS")
    scope = {
        **adapter.LIMITS,
        "operation": adapter.OPERATION,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "implementation_sha256": implementation_hash(),
        "artifacts": plan["artifacts"],
        "execution_root": str(tmp_path / "execution"),
        "ca_file": str(ca),
        "bound_files": {str(ca): session.sha(ca)},
        "freshness_accepted": False,
        "metadata_freshness": "UNKNOWN_NO_SIGNED_EXPIRY",
        "installations": 0,
        "Docker_runs": 0,
        "QEMU_runs": 0,
    }
    scope["requests"] = [adapter.request_for(scope, tmp_path, i) for i in range(41)]
    for p in (
        adapter.PLAN,
        adapter.R13 / "execution/metadata-0.partial",
        adapter.R13 / "execution/metadata-1.partial",
        adapter.R13 / "execution/receipt.json",
        adapter.metadata.TRUST / "base-debian-archive-keyring.pgp",
    ):
        scope["bound_files"][str(p.absolute())] = session.sha(p)
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "scope_sha256": content_hash(scope),
    }
    path = tmp_path / "review.json"
    session.save(tmp_path, path.name, review)
    digest = session.sha(path)
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=review["scope_sha256"],
            approved_by="OFFLINE_FIXTURE_ONLY",
            status="APPROVED",
            review_sha256=digest,
            expires_at=datetime.fromisoformat(scope["expires_at"]),
        ).model_dump(mode="json")
        for a in session.ACTIONS
    ]
    return path, digest, grants, review


def test_request_grants_and_historical_freshness_do_not_activate_runtime(review_fixture):
    path, digest, grants, review = review_fixture
    with pytest.raises(ValueError, match="EXACT_GRANTS"):
        session.execute(path, digest, [])
    assert not Path(review["scope"]["execution_root"]).exists()
    valid = adapter.validate(review, path, digest, grants)
    assert valid["scope"]["freshness_accepted"] is False


@pytest.mark.parametrize("change", ["url", "freshness", "revision", "expiry", "provenance"])
def test_modified_scope_or_missing_provenance_requires_new_review(review_fixture, change):
    path, digest, grants, review = review_fixture
    s = review["scope"]
    if change == "url":
        s["requests"][0]["url"] = "https://unapproved.example/archive.deb"
    if change == "freshness":
        s["freshness_accepted"] = True
    if change == "revision":
        s["implementation_sha256"] = "0" * 64
    if change == "expiry":
        s["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    if change == "provenance":
        s["bound_files"].pop(str(adapter.PLAN.absolute()))
    review["scope_sha256"] = content_hash(s)
    with pytest.raises(ValueError):
        adapter.validate(review, path, digest, grants)
    assert not Path(s["execution_root"]).exists()


def test_first_failed_request_counts_once_halts_and_calls_restore_hook(review_fixture, monkeypatch):
    path, digest, grants, review = review_fixture
    calls = []
    monkeypatch.setattr(
        session.subprocess,
        "run",
        lambda argv, **_: SimpleNamespace(
            stdout=json.dumps(session.restore(Path(argv[-1]))).encode()
        ),
    )

    def fail(url, target, timeout):
        calls.append(url)
        target.write_bytes(b"preserved TLS failure prefix")
        raise RuntimeError("TLS_FIXTURE_FAILURE")

    result = session.execute(path, digest, grants, transport=fail)
    assert result["status"] == "HALTED" and result["requests_used"] == len(calls) == 1
    root = Path(review["scope"]["execution_root"])
    assert session.restore(root)["verified"]
    assert json.loads((root / "separate-process-restore.json").read_bytes())["independent_process"]
    assert (root / "metadata-0.partial").read_bytes() == b"preserved TLS failure prefix"
    with pytest.raises(FileExistsError):
        session.execute(path, digest, grants, transport=fail)
    assert len(calls) == 1


def test_failed_artifact_is_quarantined_without_changing_original(tmp_path):
    path, pin = deb_fixture(tmp_path)
    original = path.read_bytes()
    raw = tmp_path / "metadata-0.partial"
    raw.write_bytes(original)
    pin["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        adapter.process({"artifacts": [pin]}, tmp_path, 0)
    assert json.loads((tmp_path / "quarantined-0.json").read_bytes())["reusable"] is False
    assert raw.read_bytes() == path.read_bytes() == original
