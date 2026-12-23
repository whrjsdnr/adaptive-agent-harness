"""Quarantine collection keeps policy blocks and still halts on integrity failure."""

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
from scripts import drone_wheel_review as dr
from scripts import vision_wheel_acquisition as controller

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.porting.dependencies import inspect_wheel


def wheel(root, name, mutation=None):
    prefix = name + "-1.0.dist-info/"
    files = {
        name + "/__init__.py": b"# inert fixture\n",
        prefix + "METADATA": f"Name: {name}\nVersion: 1.0\nRequires-Python: >=3.9\n".encode(),
        prefix + "WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
    }
    if mutation == "content":
        files[name + "/docs.py"] = b'"""https://placeholder:example@example.invalid/"""\n'
    if mutation == "pem":
        files[name + "/cacert.pem"] = b"inert fixture data; not an actual CA bundle"
    if mutation == "startup":
        files[name + ".pth"] = b"import fixture_never_run\n"
    if mutation == "module":
        files["sitecustomize.py"] = b"# never executed\n"
    if mutation == "escape":
        files["../outside"] = b"never extracted"
    if mutation == "arch":
        body = bytearray(64)
        body[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<H", body, 18, 183)
        files[name + "/native.so"] = bytes(body)
    if mutation == "non-elf":
        files[name + "/native.so"] = b"not an ELF"
    out = io.StringIO()
    writer = csv.writer(out)
    for path, raw in files.items():
        writer.writerow(
            [
                path,
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="),
                len(raw),
            ]
        )
    writer.writerow([prefix + "RECORD", "", ""])
    files[prefix + "RECORD"] = out.getvalue().encode()
    if mutation == "record":
        files[name + "/__init__.py"] += b"# unrecorded change\n"
    path = root / (name + "-1.0-py3-none-any.whl")
    with zipfile.ZipFile(path, "w") as z:
        for member, raw in files.items():
            z.writestr(member, raw)
    return path, {
        "name": name,
        "version": "1.0",
        "filename": path.name,
        "sha256": controller.sha(path),
        "size_bytes": path.stat().st_size,
        "source_url": "https://files.pythonhosted.org/packages/fixture/" + path.name,
    }


@pytest.mark.parametrize("mutation", ["content", "pem", "startup", "module", "arch", "non-elf"])
def test_collection_retains_blocks_and_does_not_enable_installation(tmp_path, mutation):
    p, row = wheel(tmp_path, "tiny", mutation)
    report = controller.inspect(tmp_path, row, collect_policy_blocks=True)
    assert report["record"]["record_valid"]
    assert report["policy_findings"] and not report["static_artifact_verified"]
    assert report["diagnostic_only"] and not report["installation_authorized"]
    assert report["disposition"] == "QUARANTINED_NOT_INSTALLABLE_NOT_RUNTIME_APPROVED"
    if mutation in {"arch", "non-elf"}:
        with pytest.raises(ValueError):
            controller.inspect(tmp_path, row)
        return
    with pytest.raises(ValueError):
        inspect_wheel(
            tmp_path,
            p.name,
            expected=WheelArtifact(
                **{**row, "metadata_sha256": report["artifact"]["metadata_sha256"]}
            ),
        )


@pytest.mark.parametrize("mutation", ["record", "escape", "SHA"])
def test_collection_does_not_downgrade_integrity_errors(tmp_path, mutation):
    p, row = wheel(tmp_path, "tiny", mutation)
    if mutation == "SHA":
        row["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        controller.inspect(tmp_path, row, collect_policy_blocks=True)
    assert not (tmp_path.parent / "outside").exists()


@pytest.fixture
def review(tmp_path, monkeypatch, request):
    recovery = getattr(request, "param", False)
    monkeypatch.chdir(tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("drone_wheel_review.py", "vision_dependency_metadata.py"):
        (scripts / name).write_text("# fixture source\n")
    payload = tmp_path / "payload"
    payload.mkdir()
    local, local_row = wheel(payload, "cached")
    rows = []
    sources = {}
    for i in range(15 if recovery else 26):
        p, row = wheel(
            payload, "tiny" + str(i), {0: "content", 1: "pem", 2: "startup", 3: "arch"}.get(i)
        )
        rows.append(row)
        sources[row["filename"]] = p
    monkeypatch.setattr(
        dr,
        "diagnostic_recovery_inputs" if recovery else "diagnostic_inputs",
        lambda: (
            rows,
            [{"path": str(local), "artifact": local_row}] * (33 if recovery else 22),
            {},
        ),
    )
    monkeypatch.setattr(dr, "preflight", lambda root: {"host_oom_kill": 0})
    monkeypatch.setattr(dr, "verify_publisher_binding", lambda r, **kw: None)
    monkeypatch.setattr(
        dr,
        "diagnostic_closure",
        lambda reports: {
            "status": "BLOCKED_NOT_INSTALLABLE",
            "reports": len(reports),
            "installation_authorized": False,
        },
    )
    prepared = controller.prepare(
        tmp_path / "artifacts/review",
        drone_diagnostics=not recovery,
        drone_diagnostics_recovery=recovery,
    )
    p = Path(prepared["review"])
    data = json.loads(p.read_bytes())
    grants = [
        {
            **a,
            "status": "APPROVED",
            "approved_by": "OFFLINE_FIXTURE_ONLY",
            "review_sha256": prepared["sha256"],
            "approval_id": str(uuid4()),
        }
        for a in data["approvals"]
    ]
    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    return p, prepared["sha256"], grants, rows, sources


def test_fixed_batch_continues_blocked_content_without_approving_it(review):
    p, digest, grants, rows, sources = review
    calls = []

    def transport(row, target, timeout):
        calls.append(row)
        target.write_bytes(sources[row["filename"]].read_bytes())
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    result = controller.execute(p, digest, grants, transport=transport)
    assert result["status"] == "COMPLETED_QUARANTINE_DIAGNOSTICS_ONLY"
    assert len(calls) == result["requests_used"] == 26
    assert len(result["reports"]) == 48 and len(result["blocked_archives"]) == 4
    assert not result["policy_exceptions_granted"] and not result["dependency_lock_verified"]
    assert result["restore"]["requests_used"] == 26 and not result["secondary_errors"]
    assert result["Docker_runs"] == result["Agent_runs"] == 0
    assert (
        json.loads((p.parent / "execution/dependency-candidates.json").read_bytes())["status"]
        == "BLOCKED_NOT_INSTALLABLE"
    )


def test_corrupt_transfer_halts_batch_and_preserves_failure_budget(review):
    p, digest, grants, _, sources = review
    calls = []

    def transport(row, target, timeout):
        calls.append(row)
        target.write_bytes(sources[row["filename"]].read_bytes() + b"wrong SHA")
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    result = controller.execute(p, digest, grants, transport=transport)
    assert result["status"] == "HALTED" and result["requests_used"] == len(calls) == 1
    assert result["restore"]["requests_used"] == 1
    with pytest.raises(FileExistsError):
        controller.execute(p, digest, grants, transport=transport)


def test_collection_requires_exact_new_approval_and_policy_contract(review):
    p, digest, grants, _, _ = review
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(p, digest, [], transport=lambda *a: pytest.fail("network"))
    data = json.loads(p.read_bytes())
    data["scope"]["policy_collection"]["installation_authorized"] = True
    data["scope_sha256"] = content_hash(data["scope"])
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="POLICY_CONTRACT_CHANGED"):
        controller.execute(
            p, controller.sha(p), grants, transport=lambda *a: pytest.fail("network")
        )
    assert not (p.parent / "execution").exists()


def test_critical_audit_failure_still_closes_storage_and_halts(review, monkeypatch):
    p, digest, grants, _, _ = review
    factory = controller.PersistentAttemptAudit
    state = {"closed": False}

    class FailedCommit:
        def __init__(self, *args, **kwargs):
            self.sink = factory(*args, **kwargs)

        def __call__(self, records):
            self.sink(records)
            return {"committed": 0}

        def finish_storage(self):
            state["closed"] = True
            return self.sink.finish_storage()

    monkeypatch.setattr(controller, "PersistentAttemptAudit", FailedCommit)
    result = controller.execute(p, digest, grants, transport=lambda *a: pytest.fail("network"))
    assert result["status"] == "HALTED" and result["requests_used"] == 0
    assert state["closed"]
    assert result["first_failure"]["reason"] == "WHEEL_CRITICAL_AUDIT"
    assert result["secondary_errors"]


def test_diagnostic_environment_change_blocks_before_claim(review):
    p, _, grants, _, _ = review
    data = json.loads(p.read_bytes())
    data["scope"]["diagnostic_environment"]["uid"] += 1
    data["scope_sha256"] = content_hash(data["scope"])
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="DIAGNOSTIC_ENVIRONMENT_CHANGED"):
        controller.execute(
            p, controller.sha(p), grants, transport=lambda *a: pytest.fail("network")
        )
    assert not (p.parent / "execution").exists()


@pytest.mark.parametrize("review", [True], indirect=True)
def test_recovery_fixed_fifteen_with_thirty_three_cached_never_reuses_authority(
    review, monkeypatch
):
    p, digest, grants, rows, sources = review
    seen = []

    def compare(report, *, diagnostic_only=False):
        assert diagnostic_only
        if report["artifact"]["name"] == "tiny4":
            report["policy_findings"].append("PUBLISHER_METADATA_GRAPH_DIFFERENCE")
            report["static_artifact_verified"] = False

    monkeypatch.setattr(dr, "verify_publisher_binding", compare)

    def transport(row, target, timeout):
        seen.append(row)
        target.write_bytes(sources[row["filename"]].read_bytes())
        return {"exit_code": 0, "http_status": "200", "effective_url": row["source_url"]}

    result = controller.execute(p, digest, grants, transport=transport)
    assert len(seen) == result["requests_used"] == 15
    assert len(result["reports"]) == 48
    assert len(result["blocked_archives"]) == 5
    assert result["status"] == "COMPLETED_QUARANTINE_DIAGNOSTICS_ONLY"
    assert result["restore"]["verified"] and not result["secondary_errors"]
    assert not result["policy_exceptions_granted"] and not result["dependency_lock_verified"]
    assert result["Docker_runs"] == result["Agent_runs"] == 0
    with pytest.raises(FileExistsError):
        controller.execute(p, digest, grants, transport=transport)
