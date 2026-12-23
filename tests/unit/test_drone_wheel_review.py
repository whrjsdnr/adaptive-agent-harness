"""Phase20D offline review boundaries; transport is always a local fixture."""

import base64
import csv
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from scripts import drone_wheel_review as dr
from scripts import vision_wheel_acquisition as controller


def fixture_wheel(root, *, vendored=False, startup=False, requires_python=">=3.9"):
    files = {
        "tiny/__init__.py": b"# fixture, never imported\n",
        "tiny-1.0.dist-info/METADATA": (
            "Name: tiny\nVersion: 1.0\n"
            + (f"Requires-Python: {requires_python}\n" if requires_python else "")
        ).encode(),
        "tiny-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
    }
    if vendored:
        files["tiny/_vendor/other-2.0.dist-info/METADATA"] = b"Name: other\nVersion: 2.0\n"
    if startup:
        files["tiny.pth"] = b"import tiny\n"
    record = io.StringIO()
    writer = csv.writer(record)
    for name, raw in files.items():
        writer.writerow(
            [
                name,
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="),
                len(raw),
            ]
        )
    writer.writerow(["tiny-1.0.dist-info/RECORD", "", ""])
    files["tiny-1.0.dist-info/RECORD"] = record.getvalue().encode()
    p = root / "tiny-1.0-py3-none-any.whl"
    with zipfile.ZipFile(p, "w") as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    return p, {
        "name": "tiny",
        "version": "1.0",
        "filename": p.name,
        "sha256": controller.sha(p),
        "size_bytes": p.stat().st_size,
        "source_url": "https://files.pythonhosted.org/packages/test/" + p.name,
    }


def test_vendored_metadata_does_not_grant_startup_authority(tmp_path):
    _, row = fixture_wheel(tmp_path, vendored=True, startup=True)
    report = controller.inspect(tmp_path, row)
    assert report["record"]["members_verified"] == 6
    assert report["policy_findings"] == ["STARTUP_HOOK_REVIEW_REQUIRED"]
    assert not report["installation_authorized"]
    assert not report["static_artifact_verified"]


def test_missing_python_declaration_is_unknown_not_incompatible(tmp_path):
    _, row = fixture_wheel(tmp_path, requires_python=None)
    report = controller.inspect(tmp_path, row)
    assert report["policy_findings"] == ["PYTHON_REQUIREMENT_UNKNOWN"]
    assert not report["static_artifact_verified"]
    assert not report["runtime_ABI_verified"]


def test_explicit_python_patch_target_matches_the_review_context(tmp_path):
    _, row = fixture_wheel(tmp_path, requires_python=">=3.12.10")
    assert controller.inspect(tmp_path, row)["policy_findings"] == [
        "PYTHON_REQUIREMENT_UNSATISFIED"
    ]
    report = controller.inspect(tmp_path, row, python_version="3.12.14")
    assert not report["policy_findings"]
    assert not report["runtime_ABI_verified"]


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for filename in ("drone_wheel_review.py", "vision_dependency_metadata.py"):
        (scripts / filename).write_text("# bound offline fixture\n")
    payload = tmp_path / "payload"
    payload.mkdir()
    source, row = fixture_wheel(payload)
    monkeypatch.setattr(dr, "inputs", lambda: ([row] * 37, [], {}))
    monkeypatch.setattr(dr, "preflight", lambda root: {"host_oom_kill": 0})
    monkeypatch.setattr(dr, "verify_publisher_binding", lambda report: None)
    result = controller.prepare(tmp_path / "artifacts/review", drone=True)
    path = Path(result["review"])
    data = json.loads(path.read_bytes())
    grants = [
        {
            **a,
            "status": "APPROVED",
            "approved_by": "OFFLINE_FIXTURE_ONLY",
            "review_sha256": result["sha256"],
            "approval_id": str(uuid4()),
        }
        for a in data["approvals"]
    ]
    return path, result["sha256"], grants, source


def test_requested_review_cannot_dispatch_and_runtime_is_excluded(review):
    path, digest, _, _ = review
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(path, digest, [], transport=lambda *a: pytest.fail("network"))
    scope = json.loads(path.read_bytes())["scope"]
    assert scope["runtime"]["status"] == "BLOCKED_NOT_REQUESTED"
    assert scope["runtime"]["Agent_runs"] == 0
    assert not (path.parent / "execution").exists()


@pytest.mark.parametrize("field", ["commands", "runtime", "maximum_requests", "expires_at"])
def test_changed_contract_or_expiry_never_dispatches(review, field):
    path, _, grants, _ = review
    data = json.loads(path.read_bytes())
    data["scope"][field] = "MUTATED"
    path.write_text(json.dumps(data))
    digest = controller.sha(path)
    with pytest.raises(ValueError):
        controller.execute(path, digest, grants, transport=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


def test_failed_attempt_is_consumed_quarantined_and_cannot_restart(review, monkeypatch):
    path, digest, grants, source = review
    calls = []

    def transport(row, target, timeout):
        calls.append(row)
        target.write_bytes(source.read_bytes())
        return {"exit_code": 60, "http_status": None, "effective_url": row["source_url"]}

    # Unit tests forbid subprocesses. The real read-only restore is exercised
    # synchronously here; independent restoration is a separate offline check.
    from types import SimpleNamespace

    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, digest, grants, transport=transport)
    assert result["status"] == "HALTED"
    assert result["requests_used"] == len(calls) == 1
    assert result["restore"]["requests_used"] == 1
    assert (path.parent / "execution/quarantine" / source.name).read_bytes() == source.read_bytes()
    with pytest.raises(FileExistsError):
        controller.execute(path, digest, grants, transport=transport)
    assert len(calls) == 1


def test_cpu_source_still_requires_exact_grants():
    from adaptive_agent_harness.contracts.environment import WheelArtifact

    row = {
        "name": "torch",
        "version": "2.14.0+cpu",
        "filename": "torch-2.14.0+cpu-cp312-cp312-manylinux_2_28_x86_64.whl",
        "source_url": "https://download-r2.pytorch.org/whl/cpu/torch-2.14.0%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl",
        "sha256": "a" * 64,
        "metadata_sha256": "b" * 64,
        "size_bytes": 123,
    }
    with pytest.raises(ValueError, match="EXACT_DISTRIBUTION_SOURCE_APPROVAL_REQUIRED"):
        WheelArtifact(**row)
    with pytest.raises(ValueError, match="EXPLICIT_GRANTS_REQUIRED"):
        dr.authorized_artifact(row, [], datetime.now(UTC).isoformat())
    accepted = dr.authorized_artifact(
        row,
        [{"approved_by": "OFFLINE_FIXTURE_ONLY"}],
        (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    WheelArtifact(**accepted)
    accepted["sha256"] = "c" * 64
    with pytest.raises(ValueError, match="SOURCE_APPROVAL_MISMATCH"):
        WheelArtifact(**accepted)


def test_host_protection_prevents_claim_or_dispatch(review, monkeypatch):
    path, digest, grants, _ = review

    def pressure(root):
        raise ValueError("DRONE_HOST_MEMORY_PROTECTION")

    monkeypatch.setattr(dr, "preflight", pressure)
    with pytest.raises(ValueError, match="HOST_MEMORY_PROTECTION"):
        controller.execute(path, digest, grants, transport=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


def test_approved_sidecar_metadata_mismatch_cannot_be_rebound(tmp_path):
    from adaptive_agent_harness.contracts.wheel_policy import DistributionSourceApproval

    _, row = fixture_wheel(tmp_path)
    row["metadata_sha256"] = "a" * 64
    row["source_approval"] = DistributionSourceApproval(
        approved_by="OFFLINE_FIXTURE_ONLY",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        url=row["source_url"],
        filename=row["filename"],
        size_bytes=row["size_bytes"],
        sha256=row["sha256"],
        metadata_sha256=row["metadata_sha256"],
        tags=("py3-none-any",),
    ).model_dump(mode="json")
    with pytest.raises(ValueError, match="ACQUISITION_APPROVED_METADATA_CHANGED"):
        controller.inspect(tmp_path, row)


def test_original_metadata_graph_mismatch_is_not_a_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "PRIOR", tmp_path)
    (tmp_path / "all-candidates.json").write_text(
        json.dumps(
            {
                "packages": [
                    {"name": "tiny", "requires_dist": ["numpy<2"], "requires_python": ">=3.12"}
                ]
            }
        )
    )
    report = {
        "artifact": {"name": "tiny"},
        "requirements": ["numpy>=2"],
        "requires_python": ">=3.12",
    }
    with pytest.raises(ValueError, match="METADATA_GRAPH_CHANGED"):
        dr.verify_publisher_binding(report)
