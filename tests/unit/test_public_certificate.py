"""Exact static certifi admission; no installation, HTTP or trust-store updates."""

import base64
import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from scripts import drone_wheel_review as dr
from scripts import vision_wheel_acquisition as controller

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.harness import reject_credentials, relative_source_path
from adaptive_agent_harness.contracts.wheel_policy import PublicCertificateStaticApproval
from adaptive_agent_harness.porting.build_backends import verify_record_stream
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.public_certificate import (
    inspect_pem_structure,
    require_member,
    require_test_marker,
)

ENVIRONMENT = "d" * 64


def approval(**changes):
    values = {
        "decision": "APPROVED",
        "approved_by": "OFFLINE_TEST_FIXTURE_ONLY_NOT_REAL_OPERATOR_APPROVAL",
        "expires_at": datetime.now(UTC) + timedelta(hours=1),
        "review_sha256": "e" * 64,
        "environment_sha256": ENVIRONMENT,
    }
    return PublicCertificateStaticApproval(**{**values, **changes})


@pytest.fixture
def archive():
    project = Path(__file__).resolve().parents[2]
    path = (
        project
        / "artifacts/phase20d-vision-runtime-20261102/review-acquisition/execution/quarantine/certifi-2026.10.23-py3-none-any.whl"
    )
    if not path.exists():
        pytest.skip("Exact certifi acquisition evidence unavailable; do not download in tests")
    with zipfile.ZipFile(path) as z:
        body = z.read("certifi/cacert.pem")
        metadata = z.read("certifi-2026.10.23.dist-info/METADATA")
    row = {
        "name": "certifi",
        "version": "2026.10.23",
        "filename": path.name,
        "sha256": controller.sha(path),
        "size_bytes": path.stat().st_size,
        "metadata_sha256": hashlib.sha256(metadata).hexdigest(),
    }
    assert row["sha256"] == approval().wheel_sha256
    return path, row, body


def test_default_policy_and_installer_are_unchanged(archive):
    path, row, body = archive
    with pytest.raises(ValueError, match="safe relative source"):
        relative_source_path("certifi/cacert.pem")
    with pytest.raises(ValueError, match="credential"):
        reject_credentials(body.decode())
    # RECORD consistency is independent of the private-source path policy.
    assert verify_record_stream(path.parent, WheelArtifact(**row))["members_verified"] == 12
    with pytest.raises(ValueError, match="safe relative source"):
        controller.inspect(path.parent, row)
    with pytest.raises(ValueError, match="safe relative source"):
        inspect_wheel(path.parent, path.name, expected=WheelArtifact(**row))
    with pytest.raises(TypeError):
        inspect_wheel(path.parent, path.name, certificate_approval=approval())


def test_fixture_exact_static_admission_never_claims_ca_trust_or_runtime(archive):
    path, row, body = archive
    before = controller.sha(path)
    report = controller.inspect(
        path.parent, row, certificate_approval=approval(), static_environment_sha256=ENVIRONMENT
    )
    assert report["record"]["members_verified"] == 12
    assert report["static_artifact_verified"]
    assert not report["installation_authorized"] and not report["runtime_ABI_verified"]
    pem = inspect_pem_structure(body)
    assert pem["certificate_blocks"] == 118
    assert not pem["x509_signatures_or_chain_trust_verified"]
    assert not pem["trust_store_modified"]
    assert controller.sha(path) == before


@pytest.mark.parametrize(
    "change", ["environment", "expiry", "wheel-sha", "version", "architecture"]
)
def test_exact_approval_cannot_cross_scope(archive, change):
    path, row, _ = archive
    opts = {"certificate_approval": approval(), "static_environment_sha256": ENVIRONMENT}
    if change == "environment":
        opts["static_environment_sha256"] = "a" * 64
    if change == "expiry":
        opts["certificate_approval"] = approval(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    if change == "wheel-sha":
        row = {**row, "sha256": "a" * 64}
    if change == "version":
        row = {
            **row,
            "name": "certifi",
            "version": "2025.1.1",
            "filename": "certifi-2025.1.1-py3-none-any.whl",
        }
    if change == "architecture":
        opts["architecture"] = "aarch64"
    with pytest.raises(ValueError):
        controller.inspect(path.parent, row, **opts)


@pytest.mark.parametrize("change", ["sha", "path", "escape", "symlink", "writable", "executable"])
def test_member_hash_path_and_mode_must_match(archive, change):
    _, _, body = archive
    path, mode = "certifi/cacert.pem", 0o100644
    if change == "sha":
        body = body[:-1] + b"x"
    if change == "path":
        path = "other/cacert.pem"
    if change == "escape":
        path = "../certifi/cacert.pem"
    if change == "symlink":
        mode = 0o120777
    if change == "writable":
        mode = 0o100666
    if change == "executable":
        mode = 0o100755
    with pytest.raises(ValueError):
        require_member(approval(), path, body, mode=mode)


def test_approval_contract_rejects_generalization():
    for change in (
        {"version": "2025.1.1"},
        {"member_path": "*.pem"},
        {"wheel_sha256": "a" * 64},
        {"decision": "REQUESTED"},
        {"trust_store_modification_authorized": True},
        {"installation_authorized": True},
    ):
        with pytest.raises(ValueError):
            approval(**change)


def test_test_marker_is_a_separate_exact_static_scope(archive):
    path, _, _ = archive
    with zipfile.ZipFile(path) as z:
        raw = z.read("certifi/tests/test_certify.py")
    with pytest.raises(ValueError, match="credential"):
        from adaptive_agent_harness.contracts.harness import reject_packaging_content

        reject_packaging_content("certifi/tests/test_certify.py", raw)
    require_test_marker(approval(), "certifi/tests/test_certify.py", raw, mode=0o100755)
    for target, body, mode in (
        ("other/test_certify.py", raw, 0o100755),
        ("certifi/tests/test_certify.py", raw + b"# extra\n", 0o100755),
        ("certifi/tests/test_certify.py", raw, 0o100777),
    ):
        with pytest.raises(ValueError, match="TEST_MARKER_CHANGED"):
            require_test_marker(approval(), target, body, mode=mode)


def pem(der=b"\x30\x03\x02\x01\x01"):
    return (
        b"-----BEGIN CERTIFICATE-----\n" + base64.b64encode(der) + b"\n-----END CERTIFICATE-----\n"
    )


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"-----BEGIN PRIVATE KEY-----\nAA==\n-----END PRIVATE KEY-----",
        b"-----BEGIN CERTIFICATE-----\n!bad\n-----END CERTIFICATE-----",
        pem() + b"unapproved trailing content\n",
        pem().replace(b"-----END CERTIFICATE-----", b""),
        pem(b"not der"),
        pem(b"\x30\x03\x02\x01"),
    ],
)
def test_malformed_private_or_trailing_content_rejected(body):
    with pytest.raises(ValueError):
        inspect_pem_structure(body)


def test_structural_parse_is_explicitly_not_x509_trust():
    report = inspect_pem_structure(pem())
    assert report["certificate_blocks"] == 1
    assert report["x509_signatures_or_chain_trust_verified"] is False


def test_record_tampering_is_not_an_exception(archive, tmp_path):
    path, row, _ = archive
    copied = tmp_path / path.name
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(copied, "w") as target:
        for i in source.infolist():
            data = source.read(i)
            if i.filename == "certifi/cacert.pem":
                data += b"# changed\n"
            target.writestr(i, data)
    changed = {**row, "sha256": controller.sha(copied), "size_bytes": copied.stat().st_size}
    with pytest.raises(ValueError, match="RECORD_HASH"):
        verify_record_stream(tmp_path, WheelArtifact(**changed))
    with pytest.raises(ValueError):
        controller.inspect(
            tmp_path,
            changed,
            certificate_approval=approval(),
            static_environment_sha256=ENVIRONMENT,
        )


@pytest.fixture
def recovery_review(tmp_path, monkeypatch):
    import importlib.util

    path = Path(__file__).with_name("test_drone_wheel_review.py")
    spec = importlib.util.spec_from_file_location("inert_wheel_builder", path)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    fixture_wheel = builder.fixture_wheel

    monkeypatch.chdir(tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("drone_wheel_review.py", "vision_dependency_metadata.py"):
        (scripts / name).write_text("# bound inert fixture\n")
    payload = tmp_path / "payload"
    payload.mkdir()
    source, row = fixture_wheel(payload)
    reused = [{"path": str(source), "artifact": row}] * 14
    monkeypatch.setattr(dr, "recovery_inputs", lambda: ([row] * 34, reused, {}))
    monkeypatch.setattr(dr, "preflight", lambda root: {"host_oom_kill": 0})
    monkeypatch.setattr(dr, "verify_publisher_binding", lambda report: None)
    prepared = controller.prepare(tmp_path / "artifacts/recovery", drone_recovery=True)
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
    return p, prepared["sha256"], grants, source


def test_recovery_request_is_not_self_approval(recovery_review):
    p, digest, _, _ = recovery_review
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(p, digest, [], transport=lambda *a: pytest.fail("network"))
    assert not (p.parent / "execution").exists()
    with pytest.raises(ValueError, match="EXPLICIT_REVIEW"):
        dr.authorized_certificate(json.loads(p.read_bytes())["scope"], digest, [])


def test_review_environment_change_blocks_dispatch(recovery_review):
    p, _, grants, _ = recovery_review
    data = json.loads(p.read_bytes())
    data["scope"]["certificate_static_review"]["environment"]["uid"] += 1
    data["scope_sha256"] = content_hash(data["scope"])
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="REVIEW_ENVIRONMENT_CHANGED"):
        controller.execute(
            p, controller.sha(p), grants, transport=lambda *a: pytest.fail("network")
        )


def test_factory_requires_exact_real_grant_fields_even_without_dispatch(recovery_review):
    p, digest, grants, _ = recovery_review
    scope = json.loads(p.read_bytes())["scope"]
    accepted = dr.authorized_certificate(scope, digest, grants)
    assert accepted.review_sha256 == digest
    assert accepted.environment_sha256 == scope["certificate_static_review"]["environment_sha256"]
    assert accepted.installation_authorized is False
    changed = [{**g, "review_sha256": "a" * 64} for g in grants]
    with pytest.raises(ValueError, match="REVIEW_SHA_MISMATCH"):
        dr.authorized_certificate(scope, digest, changed)
    requested = [{**g, "status": "REQUESTED"} for g in grants]
    with pytest.raises(ValueError):
        dr.authorized_certificate(scope, digest, requested)


def test_recovery_failure_budget_and_restore_remain_protected(recovery_review, monkeypatch):
    from types import SimpleNamespace

    p, digest, grants, source = recovery_review
    calls = []

    def transport(row, target, timeout):
        calls.append(row)
        target.write_bytes(source.read_bytes())
        return {"exit_code": 60, "http_status": None, "effective_url": row["source_url"]}

    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(p, digest, grants, transport=transport)
    assert result["status"] == "HALTED" and len(calls) == 1
    assert result["restore"]["requests_used"] == 1 and not result["secondary_errors"]
    with pytest.raises(FileExistsError):
        controller.execute(p, digest, grants, transport=transport)
