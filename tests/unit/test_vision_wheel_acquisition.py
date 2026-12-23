"""Offline acquisition authority, archive quarantine and preservation boundaries."""

import base64
import csv
import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from scripts import vision_wheel_acquisition as controller


def wheel(root, mutation=None, name="tiny"):
    prefix = name + "-1.0.dist-info/"
    files = {
        "tiny/__init__.py": b"# inert fixture\n",
        prefix + "METADATA": (
            "Name: " + name + "\nVersion: 1.0\nRequires-Python: >=3.9\nRequires-Dist: numpy>=1.26\n"
        ).encode(),
        prefix + "WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
    }
    if mutation == "content":
        files["tiny/start.py"] = b"import os\nTOKEN = 'sk-' + 'x' * 40\n"
        # A startup hook is independently blocked even without credential matching.
        files["tiny-start.pth"] = b"import tiny\n"
    if mutation == "escape":
        files["../outside"] = b"never extracted"
    if mutation == "ELF":
        elf = bytearray(64)
        elf[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<H", elf, 18, 183)  # AArch64 contradicts target x86_64.
        struct.pack_into("<HH", elf, 54, 56, 0)
        files["tiny/native.so"] = bytes(elf)
    rows = [
        [
            n,
            "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b).digest()).decode().rstrip("="),
            str(len(b)),
        ]
        for n, b in files.items()
    ]
    rows.append([prefix + "RECORD", "", ""])
    stream = io.StringIO()
    csv.writer(stream).writerows(rows)
    files[prefix + "RECORD"] = stream.getvalue().encode()
    if mutation == "RECORD":
        files["tiny/__init__.py"] = b"tampered"
    p = root / (name + "-1.0-py3-none-any.whl")
    with zipfile.ZipFile(p, "w") as archive:
        for n, b in files.items():
            archive.writestr(n, b)
    return p, {
        "name": name,
        "version": "1.0",
        "filename": p.name,
        "size_bytes": p.stat().st_size,
        "sha256": controller.sha(p),
    }


@pytest.mark.parametrize("mutation", ["SHA", "RECORD", "escape", "ELF"])
def test_bad_archive_cannot_become_verified_or_extract(tmp_path, mutation):
    p, row = wheel(tmp_path, mutation)
    if mutation == "SHA":
        row["sha256"] = "0" * 64
    before = p.read_bytes()
    with pytest.raises(ValueError):
        controller.inspect(tmp_path, row)
    assert p.read_bytes() == before
    assert not (tmp_path.parent / "outside").exists()


def test_record_success_is_separate_from_runtime_and_dependency_lock(tmp_path):
    _, row = wheel(tmp_path)
    result = controller.inspect(tmp_path, row)
    assert result["record"]["record_valid"]
    assert result["requirements"] == ["numpy>=1.26"]
    assert result["static_artifact_verified"]
    assert not result["runtime_ABI_verified"] and not result["installation_authorized"]


def test_policy_block_does_not_become_implicit_content_approval(tmp_path):
    _, row = wheel(tmp_path, "content")
    result = controller.inspect(tmp_path, row)
    assert result["record"]["record_valid"]
    assert not result["static_artifact_verified"]
    assert "STARTUP_HOOK_REVIEW_REQUIRED" in result["policy_findings"]


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    monkeypatch.setattr(controller, "EVIDENCE", evidence)
    for name in (
        "next-wheel-acquisition-plan.json",
        "metadata-live-evidence-index.json",
        "review-final/execution/metadata-0.json",
        "review-final/execution/metadata-1.json",
    ):
        path = evidence / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("offline test input")
    script = tmp_path / "scripts/vision_dependency_metadata.py"
    script.parent.mkdir()
    script.write_text("fixture bound input")
    (evidence / "static-closure-candidates-r2.json").write_text('{"metadata": []}')
    (evidence / "candidate-versions-r2.NOT-INSTALLABLE.toml").write_text("fixture")
    manifest = (
        tmp_path / "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
    )
    manifest.parent.mkdir(parents=True)
    manifest.write_text("fixture")
    payload = tmp_path / "payload"
    payload.mkdir()
    source, row = wheel(payload)
    row["source_url"] = "https://files.pythonhosted.org/packages/test/" + row["filename"]
    _, second = wheel(payload, name="other")
    second["source_url"] = "https://files.pythonhosted.org/packages/test/" + second["filename"]
    monkeypatch.setattr(controller, "requests_from_evidence", lambda: [row, second])
    result = controller.prepare(tmp_path / "artifacts/review")
    path = Path(result["review"])
    raw = json.loads(path.read_bytes())
    grants = [
        {
            **g,
            "status": "APPROVED",
            "approved_by": "offline fixture only",
            "approval_id": str(uuid4()),
            "review_sha256": result["sha256"],
        }
        for g in raw["approvals"]
    ]
    return path, result["sha256"], grants, source


def test_no_download_authority_cannot_consume_claim(review):
    path, digest, _, _ = review
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(path, digest, [], transport=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


@pytest.mark.parametrize(
    "error", ["expired", "changed-command", "changed-bound", "wrong-sha", "requested"]
)
def test_contract_mismatch_never_dispatches(review, error):
    path, digest, grants, _ = review
    if error == "wrong-sha":
        digest = "0" * 64
    elif error == "requested":
        grants[0]["status"] = "REQUESTED"
    else:
        raw = json.loads(path.read_bytes())
        if error == "changed-bound":
            p = next(
                Path(n) for n in raw["scope"]["bound_files"] if n.endswith("prepared-ledger.json")
            )
            p.write_text("changed fixture")
        else:
            if error == "expired":
                raw["scope"]["expires_at"] = "2020-01-01T00:00:00+00:00"
            else:
                raw["scope"]["commands"][0].append("--insecure")
            path.write_text(json.dumps(raw))
            digest = controller.sha(path)
    with pytest.raises(ValueError):
        controller.execute(path, digest, grants, transport=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


def test_failed_dispatch_consumes_budget_and_restart_is_denied(review, monkeypatch):
    path, digest, grants, source = review
    calls = []

    def transport(row, target, timeout):
        calls.append(row)
        assert (target.parent.parent / "reservation-0.json").exists()
        target.write_bytes(source.read_bytes())
        return {"exit_code": 60, "http_status": None, "effective_url": row["source_url"]}

    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, digest, grants, transport=transport)
    assert result["status"] == "HALTED" and result["requests_used"] == len(calls) == 1
    assert (path.parent / "execution/quarantine" / source.name).exists()
    controller.restore(path.parent / "execution")
    with pytest.raises(FileExistsError):
        controller.execute(path, digest, grants, transport=transport)
    receipt = path.parent / "execution/receipt.json"
    raw = json.loads(receipt.read_bytes())
    raw["artifacts"]["quarantine/" + source.name] = {"size_bytes": 1, "sha256": "0" * 64}
    receipt.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        controller.restore(receipt.parent)


def test_completed_acquisition_restores_hashes_without_granting_installation(review, monkeypatch):
    path, digest, grants, source = review

    def transport(row, target, timeout):
        target.write_bytes((source.parent / row["filename"]).read_bytes())
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    monkeypatch.setattr(
        controller, "dependency_review", lambda reports: {"installable_lock_verified": False}
    )
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, digest, grants, transport=transport)
    assert result["status"] == "COMPLETED_WHEEL_STATIC_AUDIT_ONLY"
    assert result["requests_used"] == 2 and result["restore"]["artifact_hashes_verified"] == 2
    assert (
        not result["dependency_lock_verified"]
        and result["Docker_runs"] == result["Agent_runs"] == 0
    )
    saved = path.parent / "execution/quarantine" / source.name
    saved.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        controller.restore(path.parent / "execution")


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "expansion"])
def test_source_link_and_expansion_guards_preserve_original(tmp_path, monkeypatch, kind):
    p, row = wheel(tmp_path)
    expected = p.read_bytes()
    if kind in {"symlink", "hardlink"}:
        saved = tmp_path / "original.whl"
        p.rename(saved)
        if kind == "symlink":
            p.symlink_to(saved)
        else:
            import os

            os.link(saved, p)
    else:
        monkeypatch.setattr(controller, "EXPANDED_LIMIT", 1)
    with pytest.raises(ValueError):
        controller.inspect(tmp_path, row)
    assert p.read_bytes() == expected


def test_new_matplotlib_only_scope_never_requests_pandas(review, monkeypatch):
    old_path, _, _, source = review
    _, row = wheel(source.parent, name="matplotlib")
    row["source_url"] = "https://files.pythonhosted.org/packages/test/" + row["filename"]
    monkeypatch.setattr(
        controller,
        "requests_from_evidence",
        lambda: [
            {"name": "pandas"},
            row,
        ],
    )
    prepared = controller.prepare(old_path.parent.parent / "single-review", matplotlib_only=True)
    path = Path(prepared["review"])
    raw = json.loads(path.read_bytes())
    assert raw["scope"]["maximum_requests"] == 1
    assert raw["scope"]["total_download_bytes"] == row["size_bytes"]
    assert raw["scope"]["requests"] == [row]
    grants = [
        {
            **g,
            "status": "APPROVED",
            "approved_by": "offline fixture",
            "review_sha256": prepared["sha256"],
        }
        for g in raw["approvals"]
    ]
    calls = []

    def transport(request, target, timeout):
        calls.append(request["name"])
        target.write_bytes((source.parent / request["filename"]).read_bytes())
        return {"exit_code": 0, "http_status": "200", "effective_url": request["source_url"]}

    monkeypatch.setattr(controller, "dependency_review", lambda reports: {})
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, prepared["sha256"], grants, transport=transport)
    assert calls == ["matplotlib"]
    assert result["requests_used"] == 1 and result["status"] == "COMPLETED_WHEEL_STATIC_AUDIT_ONLY"
    assert json.loads((path.parent / "execution/ledger.json").read_bytes())["maximum_requests"] == 1
