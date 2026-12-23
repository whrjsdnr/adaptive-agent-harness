"""Offline Debian adapter authority, signed discovery and failed-prefix durability."""

import hashlib
import json
import lzma
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from scripts import arm64_system_metadata as adapter
from scripts import vision_dependency_metadata as session

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.arm64_system import signed_index_descriptor


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    project = Path.cwd()
    for name in ("vision_dependency_metadata.py", "arm64_foundation_acquisition.py"):
        path = tmp_path / "scripts" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes((project / "scripts" / name).read_bytes())
    (tmp_path / "AGENTS.md").write_text("fixture policy")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/PHASE17_R13_ACCEPTANCE.md").write_text("fixture scope")
    evidence = tmp_path / adapter.R12
    evidence.mkdir(parents=True)
    source = project / adapter.R12
    for name in (
        "base-debian-archive-trixie-automatic.pgp",
        "base-metadata-trust.json",
        "final-evidence-index.json",
    ):
        (evidence / name).write_bytes((source / name).read_bytes())
    monkeypatch.setattr(
        session.subprocess,
        "run",
        lambda argv, **kwargs: SimpleNamespace(
            stdout=json.dumps(session.restore(Path(argv[-1]))).encode()
        ),
    )
    trust = tmp_path / adapter.TRUST
    trust.mkdir(parents=True)
    for name in ("base-debian-archive-keyring.pgp", "provenance.json"):
        (trust / name).write_bytes((project / adapter.TRUST / name).read_bytes())
    monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
    result = adapter.prepare(tmp_path / "artifacts/review")
    path = Path(result["review"])
    review = json.loads(path.read_bytes())
    grants = [
        {
            **g,
            "approval_id": str(uuid4()),
            "status": "APPROVED",
            "approved_by": "OFFLINE_FIXTURE_ONLY",
            "review_sha256": result["sha256"],
        }
        for g in review["approvals"]
    ]
    return path, result["sha256"], grants, review


def proof_for(raw, compressed, **fields):
    return {
        "signature_verified": True,
        "platform_scope": "DEBIAN_TRIXIE_ARM64",
        "inrelease_sha256": hashlib.sha256(b"fixture").hexdigest(),
        "release": {
            "Date": format_datetime(datetime.now(UTC)),
            "SHA256": f"{hashlib.sha256(compressed).hexdigest()} {len(compressed)} main/binary-arm64/Packages.xz\n{hashlib.sha256(raw).hexdigest()} {len(raw)} main/binary-arm64/Packages",
            **fields,
        },
    }


def test_no_exact_external_approval_never_opens_session(prepared):
    path, digest, _, review = prepared
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        session.execute(path, digest, [])
    assert not Path(review["scope"]["execution_root"]).exists()
    with pytest.raises(ValueError, match="REVIEW_SHA"):
        session.execute(path, "0" * 64, [])


@pytest.mark.parametrize("change", ["sha", "expiry", "requests", "tool"])
def test_review_revision_and_request_scope_are_not_automatically_reapproved(prepared, change):
    path, digest, grants, review = prepared
    if change == "sha":
        review["scope"]["implementation_sha256"] = "0" * 64
    elif change == "expiry":
        review["scope"]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    elif change == "requests":
        review["scope"]["maximum_requests"] = 3
    else:
        bound = Path(next(iter(review["scope"]["bound_files"])))
        # Do not mutate actual source files; change the asserted tool hash instead.
        review["scope"]["bound_files"][str(bound)] = "0" * 64
    review["scope_sha256"] = content_hash(review["scope"])
    with pytest.raises(ValueError):
        adapter.validate(review, path, digest, grants)


def test_signed_index_descriptor_rejects_unsigned_or_oversized_and_expired():
    proof = proof_for(b"a", lzma.compress(b"a"))
    assert signed_index_descriptor(proof)["freshness"] == "UNKNOWN_NO_SIGNED_EXPIRY"
    proof["signature_verified"] = False
    with pytest.raises(ValueError, match="AUTHENTICATED"):
        signed_index_descriptor(proof)
    proof["signature_verified"] = True
    proof["release"]["Valid-Until"] = format_datetime(datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(ValueError, match="EXPIRED"):
        signed_index_descriptor(proof)
    proof = proof_for(b"a", lzma.compress(b"a"))
    proof["release"]["SHA256"] = proof["release"]["SHA256"].replace(
        "1 main/binary-arm64/Packages", "999999999 main/binary-arm64/Packages"
    )
    with pytest.raises(ValueError, match="SIZE_LIMIT"):
        signed_index_descriptor(proof)


@pytest.mark.parametrize("fail_second", [False, True])
def test_two_stage_engine_preserves_prefix_audit_sqlite_and_raw_bytes(
    prepared, monkeypatch, fail_second
):
    path, digest, grants, review = prepared
    raw = b"Package: fixture\nVersion: 1\nArchitecture: arm64\n\n"
    compressed = lzma.compress(raw)
    proof = proof_for(raw, compressed)
    monkeypatch.setattr(adapter, "inspect_upstream_release_signature", lambda *a, **k: proof)
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.arm64_system.inspect_upstream_release_signature",
        lambda *a, **k: proof,
    )
    calls = []

    def transport(url, target, timeout):
        assert 0 < timeout <= 65
        calls.append(url)
        target.write_bytes(b"fixture" if len(calls) == 1 else compressed)
        return {
            "exit_code": 1 if fail_second and len(calls) == 2 else 0,
            "http_status": "200",
            "effective_url": url,
            "stdout": "",
            "stderr": "fixture failure" if fail_second else "",
        }

    result = session.execute(path, digest, grants, transport=transport)
    assert len(calls) == result["requests_used"] == 2
    assert calls[0] == adapter.RELEASE_URL and calls[1].endswith(
        hashlib.sha256(compressed).hexdigest()
    )
    assert result["status"] == ("HALTED" if fail_second else "COMPLETED_METADATA_ONLY")
    assert result["restore"]["verified"] and result["restore"]["independent_process"]
    root = Path(review["scope"]["execution_root"])
    assert session.restore(root)["verified"]
    (root / "metadata-0.partial").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="EVIDENCE_CHANGED"):
        session.restore(root)
    with pytest.raises(FileExistsError):
        session.execute(path, digest, grants, transport=transport)


def test_invalid_signature_stops_before_second_reservation(prepared, monkeypatch):
    path, digest, grants, _ = prepared

    def invalid(*a, **kw):
        raise ValueError("INVALID_SIGNATURE_FIXTURE")

    monkeypatch.setattr(adapter, "inspect_upstream_release_signature", invalid)

    def transport(url, target, timeout):
        target.write_bytes(b"bad signature")
        return {
            "exit_code": 0,
            "http_status": "200",
            "effective_url": url,
            "stdout": "",
            "stderr": "",
        }

    result = session.execute(path, digest, grants, transport=transport)
    assert result["status"] == "HALTED" and result["requests_used"] == 1
    assert (
        result["restore"]["verified"] and "INVALID_SIGNATURE" in result["first_failure"]["reason"]
    )


@pytest.mark.parametrize("metric", ["PSI", "RAM", "SWAP", "OOM", "UNKNOWN_OOM", "DISK"])
def test_metadata_protection_is_not_disabled_by_generic_overnight_intent(
    tmp_path, monkeypatch, metric
):
    from types import SimpleNamespace

    values = {
        "available_bytes": 4 * 1024**3,
        "memory_full_avg10": 0.0,
        "swap_used_bytes": 0,
        "oom_kill_count": 0,
    }
    sample = SimpleNamespace(**values, model_dump=lambda **kw: values)
    fake = SimpleNamespace(sample=lambda: sample)
    monkeypatch.setattr(adapter, "LinuxBuildHostSampler", lambda *a, **kw: fake)
    monkeypatch.setattr(adapter.shutil, "disk_usage", lambda p: SimpleNamespace(free=2 * 1024**3))
    observer = adapter.Transport({}, tmp_path)
    observer.check()
    altered = dict(values)
    field, value = {
        "PSI": ("memory_full_avg10", 10.02),
        "RAM": ("available_bytes", 1024),
        "SWAP": ("swap_used_bytes", 257 * 1024**2),
        "OOM": ("oom_kill_count", 1),
        "UNKNOWN_OOM": ("oom_kill_count", None),
        "DISK": ("memory_full_avg10", 0.0),
    }[metric]
    altered[field] = value
    fake.sample = lambda: SimpleNamespace(**altered, model_dump=lambda **kw: altered)
    if metric == "DISK":
        monkeypatch.setattr(adapter.shutil, "disk_usage", lambda p: SimpleNamespace(free=1))
    with pytest.raises(ValueError, match="RESOURCE_PROTECTION"):
        observer.check()


def test_transport_exception_preserves_prefix_and_has_no_fabricated_exit_code(prepared):
    path, digest, grants, review = prepared

    def transport(url, target, timeout):
        target.write_bytes(b"truncated")
        raise TimeoutError("FIXTURE_TIMEOUT")

    result = session.execute(path, digest, grants, transport=transport)
    root = Path(review["scope"]["execution_root"])
    evidence = json.loads((root / "transport-0.json").read_bytes())
    assert evidence["exit_code"] is None and evidence["exception"]["type"] == "TimeoutError"
    assert result["requests_used"] == 1 and result["status"] == "HALTED"
    assert (
        result["restore"]["verified"] and (root / "metadata-0.partial").read_bytes() == b"truncated"
    )
