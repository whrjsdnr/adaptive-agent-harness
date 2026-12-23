"""R6 byte/architecture and bounded acquisition fixtures, without network."""

import base64
import csv
import hashlib
import io
import json
import shutil
import struct
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from scripts import vision_wheel_acquisition as controller
from tests.unit.test_vision_wheel_acquisition import wheel

from adaptive_agent_harness.porting import arm64_artifacts as arm
from adaptive_agent_harness.porting.oci_rootfs import FileInspection, elf_dynamic


def static_report(verified, *findings, **extra):
    """Offline stand-in matching controller.inspect(): blockers drive quarantine decisions."""
    if not verified and not findings:
        findings = ("NATIVE_STATIC_CONTRACT_UNKNOWN",)
    return {**extra, "static_artifact_verified": verified, "policy_findings": list(findings)}


def test_late_dynamic_string_table_is_read_as_bounded_data():
    position = 4 * 1024**2 + 128
    raw = bytearray(position + 32)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, 183)
    struct.pack_into("<Q", raw, 32, 64)
    struct.pack_into("<HH", raw, 54, 56, 2)
    struct.pack_into("<IIQQQQQQ", raw, 64, 1, 0, 0, 0, 0, len(raw), len(raw), 4096)
    struct.pack_into("<IIQQQQQQ", raw, 120, 2, 0, 512, 512, 0, 64, 64, 8)
    strings = b"libm.so.6\0"
    for i, (tag, value) in enumerate([(5, position), (10, len(strings)), (1, 0), (0, 0)]):
        struct.pack_into("<qQ", raw, 512 + i * 16, tag, value)
    raw[position : position + len(strings)] = strings
    inspection = FileInspection()
    for start in range(0, len(raw), 1024**2):
        inspection.consume(raw[start : start + 1024**2])
    unknown = inspection.result()["elf"]
    assert unknown["status"] == "UNKNOWN_STRING_PREFIX_LIMIT"
    assert unknown["string_table_offset"] == position
    result = elf_dynamic(
        bytes(inspection.prefix), bytes(inspection.dynamic), external_strings=(position, strings)
    )
    assert result["needed"] == ["libm.so.6"] and result["machine"] == 183
    assert result["actual_loading"] == "NOT_RUN"
    with pytest.raises(ValueError, match="EXTERNAL_STRING_RANGE"):
        elf_dynamic(
            bytes(inspection.prefix),
            bytes(inspection.dynamic),
            external_strings=(position + 1, strings),
        )


def test_x86_or_universal_file_is_not_an_arm_native_artifact(tmp_path):
    _, row = wheel(tmp_path)
    with pytest.raises(ValueError, match="ARM64_TAG_REQUIRED"):
        controller.inspect(tmp_path, row, architecture="aarch64")


@pytest.mark.parametrize("machine", [62, 183])
@pytest.mark.parametrize("unsafe_rpath", [0, 768, 4 * 1024**2 + 128])
def test_arm_tag_does_not_substitute_for_native_elf(tmp_path, machine, unsafe_rpath):
    path, _ = wheel(tmp_path, "ELF")
    with zipfile.ZipFile(path) as archive:
        files = {n: archive.read(n) for n in archive.namelist() if not n.endswith("/RECORD")}
    elf = bytearray(files["tiny/native.so"])
    struct.pack_into("<H", elf, 18, machine)
    if unsafe_rpath:
        elf.extend(bytes(unsafe_rpath + 32 - len(elf)))
        struct.pack_into("<Q", elf, 32, 64)
        struct.pack_into("<HH", elf, 54, 56, 2)
        struct.pack_into("<IIQQQQQQ", elf, 64, 1, 0, 0, 0, 0, len(elf), len(elf), 4096)
        struct.pack_into("<IIQQQQQQ", elf, 120, 2, 0, 512, 512, 0, 64, 64, 8)
        strings = b"$ORIGIN\0"
        elf[unsafe_rpath : unsafe_rpath + len(strings)] = strings
        for i, (tag, value) in enumerate([(5, unsafe_rpath), (10, len(strings)), (15, 0), (0, 0)]):
            struct.pack_into("<qQ", elf, 512 + i * 16, tag, value)
    files["tiny/native.so"] = bytes(elf)
    files["tiny-1.0.dist-info/WHEEL"] = (
        b"Wheel-Version: 1.0\nTag: cp312-cp312-manylinux_2_17_aarch64\n"
    )
    rows = [
        [
            n,
            "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b).digest()).decode().rstrip("="),
            str(len(b)),
        ]
        for n, b in files.items()
    ]
    rows.append(["tiny-1.0.dist-info/RECORD", "", ""])
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    files["tiny-1.0.dist-info/RECORD"] = buf.getvalue().encode()
    target = tmp_path / "tiny-1.0-cp312-cp312-manylinux_2_17_aarch64.whl"
    with zipfile.ZipFile(target, "w") as archive:
        for n, b in files.items():
            archive.writestr(n, b)
    row = {
        "name": "tiny",
        "version": "1.0",
        "filename": target.name,
        "size_bytes": target.stat().st_size,
        "sha256": controller.sha(target),
    }
    if machine == 62:
        with pytest.raises(ValueError, match="NATIVE_ARCHITECTURE"):
            controller.inspect(tmp_path, row, architecture="aarch64")
    else:
        result = controller.inspect(tmp_path, row, architecture="aarch64")
        assert result["native_files"][0]["elf"]["machine"] == 183
        assert result["record"]["record_valid"] and not result["runtime_ABI_verified"]
        if unsafe_rpath:
            assert not result["static_artifact_verified"]
            assert "NATIVE_STATIC_CONTRACT_UNKNOWN" in result["policy_findings"]
            assert result["native_files"][0]["elf"]["reason"] == "PX4_DYNAMIC_UNSAFE_SEARCH_PATH"


@pytest.fixture
def review(tmp_path, monkeypatch):
    # These tests exercise metadata/TLS/quarantine, not host filesystem latency.
    # Keep real SQLite COMMIT/checkpoint/hash-chain checks with a fixture clock;
    # test_audit_durability_barrier covers actual deadline/protection semantics.
    writer = controller.PersistentAttemptAudit
    monkeypatch.setattr(
        controller, "PersistentAttemptAudit", lambda *a, **kw: writer(*a, clock=lambda: 0.0, **kw)
    )
    monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
    script = tmp_path / "scripts/vision_dependency_metadata.py"
    script.parent.mkdir()
    script.write_text("offline fixture")
    payload = tmp_path / "payload"
    payload.mkdir()
    rows = []
    for i in range(9):
        _, row = wheel(payload, name=f"fixture{i}")
        row["source_url"] = "https://files.pythonhosted.org/packages/test/" + row["filename"]
        rows.append(row)
    monkeypatch.setattr(arm, "requests_from_evidence", lambda: rows)
    monkeypatch.setattr(arm, "evidence_files", lambda: [])
    monkeypatch.setattr(arm, "reuse_inventory", lambda: {"new_environment_reuse_approved": False})
    monkeypatch.setattr(
        arm, "dependency_review", lambda reports: {"installable_lock_verified": False}
    )
    result = controller.prepare(tmp_path / "artifacts/review", arm64=True)
    path = Path(result["review"])
    data = json.loads(path.read_bytes())
    grants = [
        {
            **g,
            "approval_id": str(uuid4()),
            "status": "APPROVED",
            "approved_by": "offline fixture only",
            "review_sha256": result["sha256"],
        }
        for g in data["approvals"]
    ]
    return path, result["sha256"], grants, payload


def test_no_grants_never_claims_or_downloads(review):
    path, sha, _, _ = review
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(path, sha, [], transport=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


@pytest.mark.parametrize("failure", [None, "TLS", "content", "disk"])
def test_nine_requests_reservation_failure_quarantine_restore(review, monkeypatch, failure):
    path, sha, grants, payload = review
    calls = []

    def transport(row, target, timeout):
        index = len(calls)
        assert (target.parent.parent / f"reservation-{index}.json").exists()
        calls.append(row)
        shutil.copyfile(payload / row["filename"], target)
        return {
            "exit_code": 60 if failure == "TLS" else 0,
            "http_status": "200",
            "effective_url": row["source_url"],
        }

    def inspect(root, row, *, architecture):
        assert architecture == "aarch64"
        assert controller.sha(root / row["filename"]) == row["sha256"]
        return static_report(failure != "content", runtime_ABI_verified=False)

    monkeypatch.setattr(controller, "inspect", inspect)
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    if failure == "disk":
        monkeypatch.setattr(controller.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    result = controller.execute(path, sha, grants, transport=transport)
    assert (
        result["requests_used"] == len(calls) == (0 if failure == "disk" else 1 if failure else 9)
    )
    assert result["status"] == ("HALTED" if failure else "COMPLETED_WHEEL_STATIC_AUDIT_ONLY")
    assert result["ARM64_WHEEL_ARTIFACTS_VERIFIED"] is (failure is None)
    # Each failure must halt for its own reason, not an incidental fixture/contract error.
    assert (result.get("first_failure") or {}).get("reason") == {
        None: None,
        "TLS": "WHEEL_HTTPS_FAILURE",
        "content": "WHEEL_CONTENT_OR_STATIC_ABI_BLOCKED_QUARANTINED",
        "disk": "RESOURCE_DISK_SPACE_INSUFFICIENT",
    }[failure]
    assert not result["ARM64_DEPENDENCY_LOCK_VERIFIED"]
    proof = controller.restore(path.parent / "execution")
    assert proof["verified"] and not result["dependency_lock_verified"]
    receipt = json.loads((path.parent / "execution/receipt.json").read_bytes())
    assert len(receipt["quarantined_files"]) == len(calls)
    with pytest.raises(FileExistsError):
        controller.execute(path, sha, grants, transport=transport)


@pytest.mark.parametrize("field", ["maximum_requests", "maximum_seconds", "total_download_bytes"])
def test_budget_change_never_dispatches(review, field):
    path, _, grants, _ = review
    data = json.loads(path.read_bytes())
    data["scope"][field] += 1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        controller.execute(
            path, controller.sha(path), grants, transport=lambda *a: pytest.fail("network")
        )
    assert not (path.parent / "execution").exists()


def test_recovery_reuses_five_and_only_fetches_four_in_fresh_root(review, monkeypatch):
    original, _, _, payload = review
    rows = arm.requests_from_evidence()
    cached = [{"path": str(payload / r["filename"]), "artifact": r} for r in rows[:5]]
    monkeypatch.setattr(arm, "recovery_inputs", lambda: (rows[5:], cached, []))
    prepared = controller.prepare(original.parent.parent / "recovery", arm64_recovery=True)
    path = Path(prepared["review"])
    data = json.loads(path.read_bytes())
    assert data["scope"]["maximum_requests"] == 4
    assert len(data["scope"]["reused_artifacts"]) == 5
    grants = [
        {
            **g,
            "approval_id": str(uuid4()),
            "status": "APPROVED",
            "approved_by": "offline fixture",
            "review_sha256": prepared["sha256"],
        }
        for g in data["approvals"]
    ]
    calls, reads = [], []

    def inspect(root, row, *, architecture):
        assert architecture == "aarch64"
        reads.append(row["filename"])
        return static_report(True)

    def transport(row, target, timeout):
        assert len(reads) >= 5
        calls.append(row["filename"])
        shutil.copyfile(payload / row["filename"], target)
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    monkeypatch.setattr(controller, "inspect", inspect)
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, prepared["sha256"], grants, transport=transport)
    assert len(calls) == 4 and len(reads) == 9
    assert result["ARM64_WHEEL_ARTIFACTS_VERIFIED"] and not result["dependency_lock_verified"]
    assert controller.restore(path.parent / "execution")["requests_used"] == 4
    source = Path(cached[0]["path"])
    source.write_bytes(source.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="REUSED_BYTES_CHANGED"):
        controller.restore(path.parent / "execution")


@pytest.mark.parametrize("bad_reuse", [False, True])
def test_origin_session_reuses_six_and_only_requests_three(review, monkeypatch, bad_reuse):
    original, _, _, payload = review
    rows = arm.requests_from_evidence()
    rows[5]["name"] = "opencv-contrib-python"
    cached = [{"path": str(payload / r["filename"]), "artifact": r} for r in rows[:6]]
    scope = {"environment": "fixture archive static only", "runtime_loading_authorized": False}
    monkeypatch.setattr(arm, "origin_recovery_inputs", lambda: (rows[6:], cached, [], scope))
    prepared = controller.prepare(original.parent.parent / "origin", arm64_origin=True)
    path = Path(prepared["review"])
    data = json.loads(path.read_bytes())
    assert data["scope"]["maximum_requests"] == 3
    assert len(data["scope"]["reused_artifacts"]) == 6
    assert data["scope"]["opencv_static_origin_approval"] == scope
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(
            path, prepared["sha256"], [], transport=lambda *a: pytest.fail("network")
        )
    grants = [
        {
            **g,
            "approval_id": str(uuid4()),
            "status": "APPROVED",
            "approved_by": "offline fixture",
            "review_sha256": prepared["sha256"],
        }
        for g in data["approvals"]
    ]
    reads, calls = [], []

    def inspect(root, row, *, architecture, origin_approval=None):
        reads.append(row["filename"])
        if row["name"] == "opencv-contrib-python":
            assert origin_approval == scope
            return static_report(not bad_reuse)
        assert origin_approval is None
        return static_report(True)

    def transport(row, target, timeout):
        assert len(reads) >= 6
        calls.append(row["filename"])
        shutil.copyfile(payload / row["filename"], target)
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    monkeypatch.setattr(controller, "inspect", inspect)
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, prepared["sha256"], grants, transport=transport)
    assert len(calls) == (0 if bad_reuse else 3)
    assert result["requests_used"] == len(calls)
    assert result["ARM64_WHEEL_ARTIFACTS_VERIFIED"] is not bad_reuse
    assert not result["ARM64_DEPENDENCY_LOCK_VERIFIED"]
    assert controller.restore(path.parent / "execution")["requests_used"] == len(calls)
    assert (
        len(json.loads((path.parent / "execution/receipt.json").read_bytes())["reused_artifacts"])
        == 6
    )
    with pytest.raises(FileExistsError):
        controller.execute(path, prepared["sha256"], grants, transport=transport)


@pytest.mark.parametrize("scope_mismatch", [False, True])
@pytest.mark.parametrize("final_pillow", [False, True])
def test_pandas_projection_separate_from_blocked_wheel_and_two_requests(
    review, monkeypatch, scope_mismatch, final_pillow
):
    from adaptive_agent_harness.porting import arm64_pandas

    original, _, _, payload = review
    rows = arm.requests_from_evidence()
    rows[6]["name"] = "pandas"
    if final_pillow:
        rows[7]["name"] = "pillow"
    cached = [
        {"path": str(payload / r["filename"]), "artifact": r}
        for r in rows[: 8 if final_pillow else 7]
    ]
    sources = []
    for name in ("manifest.json", "runtime.zip", "original-RECORD.csv"):
        source = payload / name
        source.write_text("inert projection fixture")
        source.chmod(0o444)
        s = source.stat()
        sources.append(
            {
                "path": str(source),
                "sha256": controller.sha(source),
                "size_bytes": s.st_size,
                "inode": s.st_ino,
                "device": s.st_dev,
                "uid": s.st_uid,
                "gid": s.st_gid,
            }
        )
    scope = {"environment": "fixture static projection", "source_files": sources}
    monkeypatch.setattr(arm, "pandas_recovery_inputs", lambda: (rows[7:], cached, [], {}, scope))
    pillow_scope = {"environment": "fixture pillow static only"}
    monkeypatch.setattr(
        arm, "pillow_recovery_inputs", lambda: (rows[8:], cached, [], {}, scope, pillow_scope)
    )
    prepared = controller.prepare(
        original.parent.parent / "pandas", arm64_pandas=not final_pillow, arm64_pillow=final_pillow
    )
    path = Path(prepared["review"])
    data = json.loads(path.read_bytes())
    expected_requests = 1 if final_pillow else 2
    assert data["scope"]["maximum_requests"] == expected_requests
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(
            path, prepared["sha256"], [], transport=lambda *a: pytest.fail("network")
        )
    grants = [
        {
            **g,
            "approval_id": str(uuid4()),
            "status": "APPROVED",
            "approved_by": "fixture",
            "review_sha256": prepared["sha256"],
        }
        for g in data["approvals"]
    ]
    reads, calls = [], []

    def inspect(root, row, *, architecture, pillow_origin_approval=None):
        reads.append(row["filename"])
        if row["name"] == "pillow":
            assert pillow_origin_approval == pillow_scope
        if row["name"] == "pandas":
            return static_report(False, arm64_pandas.BLOCKER, artifact=row)
        return static_report(True, artifact=row)

    def project(root, report):
        assert report["static_artifact_verified"] is False
        return ({**scope, "environment": "wrong"} if scope_mismatch else scope), {
            "static_artifact_verified": True,
            "artifact_form": "PANDAS_RUNTIME_PROJECTION",
        }

    def transport(row, target, timeout):
        assert len(reads) >= len(cached)
        calls.append(row["filename"])
        shutil.copyfile(payload / row["filename"], target)
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    monkeypatch.setattr(controller, "inspect", inspect)
    monkeypatch.setattr(arm64_pandas, "inspect_projection", project)
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, prepared["sha256"], grants, transport=transport)
    assert len(calls) == (0 if scope_mismatch else expected_requests)
    assert result["ARM64_WHEEL_ARTIFACTS_VERIFIED"] is not scope_mismatch
    assert result["pandas_original_wheel_content"] == "BLOCKED"
    assert result["all_original_wheels_content_verified"] is False
    if final_pillow:
        assert result["ARM64_PILLOW_RPATH_STATIC_VERIFIED"] is not scope_mismatch
    assert (
        json.loads((path.parent / "execution/pandas-original-wheel-blocked.json").read_bytes())[
            "static_artifact_verified"
        ]
        is False
    )
    assert controller.restore(path.parent / "execution")["requests_used"] == len(calls)
    with pytest.raises(FileExistsError):
        controller.execute(path, prepared["sha256"], grants, transport=transport)
    changed = Path(sources[0]["path"])
    changed.chmod(0o644)
    changed.write_text("tampered projection")
    with pytest.raises(ValueError, match="PROJECTION_RESTORE_CHANGED"):
        controller.restore(path.parent / "execution")
