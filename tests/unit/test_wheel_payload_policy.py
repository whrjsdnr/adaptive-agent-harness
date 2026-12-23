"""Synthetic Wheels/contracts only; never authorize real Artifact placement."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts import prepare_wheel_payload_policy_review as prep
from scripts import run_wheel_payload_materialization as runner
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.wheel_policy import (
    InertPayloadContentGate,
    credential_scanner_hash,
)
from adaptive_agent_harness.runtime.vision_standalone import (
    VisionStandaloneAuthority,
    WheelPayloadAuthority,
    WheelPayloadSessionPolicy,
)


def grant(role, subject, digest, expires):
    return IntegrationApproval(
        action="INVOKE_TOOL" if role.endswith("TOOL") else role,
        subject_sha256=subject,
        approved_by="SYNTHETIC_OFFLINE_FIXTURE_ONLY",
        expires_at=expires,
        status="APPROVED",
        review_sha256=digest,
    )


@pytest.fixture
def review(bundle, tmp_path):
    _, plan, *_ = bundle
    result = prep.prepare(tmp_path / "review", source_plan=plan, synthetic=True)
    path = tmp_path / "review/review-final/execution-approval-request.json"
    packet = runner.load(path)
    authorization = {
        "grants": [
            grant(k, v, result["review_sha256"], packet["scope"]["expires_at"]).model_dump(
                mode="json"
            )
            for k, v in packet["approval_subjects"].items()
        ]
    }
    return path, result["review_sha256"], authorization


def test_exact_grants_expiry_revision_and_output_scope(review, monkeypatch):
    path, digest, auth = review
    parsed, plan, content, grants = runner.validate(path, digest, auth)
    assert len(grants) == 4 and parsed["scope"]["runtime_execution"] is False
    assert len(content["files"]) == 0
    with pytest.raises(ValueError, match="GRANTS_REQUIRED"):
        runner.validate(path, digest, {"grants": auth["grants"][:-1]})
    with pytest.raises(ValueError, match="REVIEW_NOT_EXECUTABLE"):
        runner.validate(path, digest, auth, now=datetime.now(UTC) + timedelta(days=2))
    monkeypatch.setattr(runner, "implementation_hash", lambda: "0" * 64)
    with pytest.raises(ValueError, match="REVIEW_NOT_EXECUTABLE"):
        runner.validate(path, digest, auth)


def test_source_preflight_is_read_only_and_hash_bound(review):
    path, digest, auth = review
    source = path.parent / "source-preflight.json"
    result = json.loads(source.read_text())
    assert result["source_integrity_verified"] and result["source_members_verified"] == 6
    assert not result["materialized"] and not result["exceptions_active"]
    assert not (path.parent / "execution").exists()
    with source.open("a") as stream:
        stream.write(" ")
    with pytest.raises(ValueError, match="FILE_SHA_CHANGED"):
        runner.validate(path, digest, auth)


@pytest.mark.parametrize("fault", ["source_fsync", "observer_control"])
@pytest.mark.rootfs_observer_fixture
def test_real_synthetic_failure_preserves_observer_before_cleanup(review, tmp_path, fault):
    import subprocess
    import sys

    path, digest, auth = review
    authpath = path.parent / "authorization.json"
    authpath.write_text(json.dumps(auth))
    program = r"""
import json,os,sys,time
from pathlib import Path
from scripts import run_wheel_payload_materialization as runner
path=Path(sys.argv[1]); digest=sys.argv[2]; fault=sys.argv[3]
original_observer=runner.PrestartedObserver
captured=None
class CapturingObserver(original_observer):
    def __init__(self,*args,**kwargs):
        global captured
        super().__init__(*args,**kwargs)
        captured=self
runner.PrestartedObserver=CapturingObserver
original_sync=os.fsync
triggered=False
def fail(fd):
    global triggered
    target=os.readlink('/proc/self/fd/'+str(fd))
    if target.endswith('/payload/demo/__init__.py') and not triggered:
        triggered=True
        if fault=='source_fsync':
            raise ValueError('SYNTHETIC_FILE_FSYNC_FAILURE')
        os.write(captured.control_write,b'X')
        time.sleep(1)
    return original_sync(fd)
os.fsync=fail
runner.execute(path,digest,json.loads((path.parent/'authorization.json').read_text()))
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(path), digest, fault],
        capture_output=True,
        text=True,
        timeout=90,
        start_new_session=True,
    )
    assert result.returncode != 0
    execution = path.parent / "execution"
    failure = json.loads((execution / "failure.json").read_text())
    observer = json.loads((execution / "failure-observer.json").read_text())
    resources = json.loads((execution / "failure-resources.json").read_text())
    assert failure["status"] == "HALTED" and failure["reason"]
    assert observer["records"] and resources["independent_observer"]["records"]
    assert not (execution / "completion.json").exists()
    if fault == "observer_control":
        assert any(
            row["payload"]["kind"] == "FAILURE"
            and row["payload"]["reason"] == "ROOTFS_OBSERVER_CONTROL"
            for row in observer["records"]
        )
    else:
        assert failure["reason"] == "SYNTHETIC_FILE_FSYNC_FAILURE"
    pf = json.loads((execution / "process-preflight.json").read_text())
    assert not Path(f"/proc/{pf['observer']['identity']['pid']}").exists()
    assert not Path(f"/proc/{pf['restorer']['pid']}").exists()
    with pytest.raises(FileExistsError, match="NO_RESUME"):
        runner.execute(path, digest, auth)


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_integrity_verified", False),
        ("plan_sha256", "0" * 64),
        ("materialized", True),
        ("runtime_verified", True),
        ("execution_authority", True),
        ("exceptions_active", True),
    ],
)
def test_resealed_preflight_cannot_grant_execution_or_hide_invalid_sources(review, field, value):
    import hashlib

    path, _, _ = review
    source = path.parent / "source-preflight.json"
    result = json.loads(source.read_text())
    result[field] = value
    source.write_text(json.dumps(result))
    packet = json.loads(path.read_text())
    packet["scope"]["source_preflight_file_sha256"] = hashlib.sha256(
        source.read_bytes()
    ).hexdigest()
    path.write_text(json.dumps(packet))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="SOURCE_PREFLIGHT_BINDING"):
        runner.validate(path, digest)
    assert not (path.parent / "execution").exists()


def test_policy_gate_is_inert_and_exact_not_legacy_static_or_runtime_approval():
    import hashlib

    raw = b"Public documentation only"
    row = dict(
        package="fixture",
        version="1",
        wheel_sha256="a" * 64,
        path="fixture/readme.txt",
        sha256=hashlib.sha256(raw).hexdigest(),
        bytes=len(raw),
        source_mode=0o100644,
        classification="DOCUMENTATION_EXAMPLE",
    )
    contract = dict(
        protocol="EXACT_INERT_PAYLOAD_CONTENT_V1",
        plan_sha256="b" * 64,
        environment_sha256="c" * 64,
        scanner_sha256=credential_scanner_hash(),
        files=[row],
        runtime_authorized=False,
    )
    g = grant(
        "CONTENT_TOOL", content_hash(contract), "d" * 64, datetime.now(UTC) + timedelta(minutes=10)
    )
    gate = InertPayloadContentGate(contract, g, review_sha256="d" * 64)
    gate.require_plan(dict(plan_sha256="b" * 64, environment_sha256="c" * 64))
    file = dict(
        path=row["path"], bytes=len(raw), sha256=row["sha256"], source_mode=row["source_mode"]
    )
    artifact = dict(sha256="a" * 64, name="fixture", version="1")
    assert gate.authorize(file, artifact, raw) == dict(
        retention_approved=True, runtime_authorized=False
    )
    for change in [dict(path="other.txt"), dict(sha256="0" * 64), dict(source_mode=0o100755)]:
        with pytest.raises(ValueError, match="FILE_CHANGED"):
            gate.authorize({**file, **change}, artifact, raw)
    with pytest.raises(ValueError, match="PLAN_CHANGED"):
        gate.require_plan(dict(plan_sha256="e" * 64, environment_sha256="c" * 64))
    with pytest.raises(ValueError):
        InertPayloadContentGate({**contract, "runtime_authorized": True}, g, review_sha256="d" * 64)


def test_policy_authority_cannot_be_used_as_agent_authority(tmp_path):
    now = datetime.now(UTC)
    p = WheelPayloadSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
        materialization_plan_sha256="c" * 64,
        environment_sha256="d" * 64,
    )
    with pytest.raises(ValueError, match="DEDICATED_AUTHORITY"):
        VisionStandaloneAuthority(tmp_path / "wrong.sqlite", p, create=True)
    assert not (tmp_path / "wrong.sqlite").exists()
    a = WheelPayloadAuthority(tmp_path / "ledger.sqlite", p, create=True)
    try:
        with pytest.raises(ValueError):
            a.reserve_phase("agent", rationale="forbidden", revision_sha256="e" * 64)
        r = a.reserve_phase("materialization", rationale="synthetic only", revision_sha256="e" * 64)
        a.settle_phase(r, "f" * 64, accepted=False, safety_failure="SYNTHETIC_FAILURE")
        with pytest.raises(ValueError, match="STOPPED"):
            a.reserve_phase("materialization", rationale="no reset", revision_sha256="e" * 64)
        assert a.snapshot()["halted"]
    finally:
        a.close()


@pytest.mark.rootfs_observer_fixture
def test_full_fixture_execution_in_separate_process_preserves_parent_limits(review, tmp_path):
    import resource
    import subprocess
    import sys

    path, digest, auth = review
    authpath = path.parent / "authorization.json"
    authpath.write_text(json.dumps(auth))
    before = resource.getrlimit(resource.RLIMIT_NPROC)
    command = [
        sys.executable,
        "-m",
        "scripts.run_wheel_payload_materialization",
        "--review",
        str(path),
        "--sha256",
        digest,
        "--authorization",
        str(authpath),
    ]
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=90, start_new_session=True
    )
    assert result.returncode == 0, result.stderr[-6000:]
    proof = json.loads(result.stdout)
    assert proof["status"] == "COMPLETE" and proof["runtime_verified"] is False
    assert proof["independent_restore"]["result"]["files_verified"] == 5
    assert proof["independent_restore"]["separate_process"] and proof["ledger"]["completed"]
    assert resource.getrlimit(resource.RLIMIT_NPROC) == before
    repeat = subprocess.run(
        command, capture_output=True, text=True, timeout=15, start_new_session=True
    )
    assert repeat.returncode != 0 and "NO_RESUME" in repeat.stderr


def test_exact_public_ca_retention_never_changes_default_scanner_or_tls_trust():
    import hashlib

    from adaptive_agent_harness.contracts.harness import reject_packaging_content

    raw = b"-----BEGIN CERTIFICATE-----\nMAMCAQE=\n-----END CERTIFICATE-----\n"
    row = dict(
        package="fixture",
        version="1",
        wheel_sha256="a" * 64,
        path="fixture/public.pem",
        sha256=hashlib.sha256(raw).hexdigest(),
        bytes=len(raw),
        source_mode=0o100644,
        classification="PUBLIC_CA_BUNDLE",
        certificate_blocks=1,
    )
    contract = dict(
        protocol="EXACT_INERT_PAYLOAD_CONTENT_V1",
        plan_sha256="b" * 64,
        environment_sha256="c" * 64,
        scanner_sha256=credential_scanner_hash(),
        files=[row],
        runtime_authorized=False,
    )
    g = grant(
        "CONTENT_TOOL", content_hash(contract), "d" * 64, datetime.now(UTC) + timedelta(minutes=10)
    )
    with pytest.raises(ValueError):
        reject_packaging_content(row["path"], raw)
    gate = InertPayloadContentGate(contract, g, review_sha256="d" * 64)
    file = dict(
        path=row["path"], bytes=len(raw), sha256=row["sha256"], source_mode=row["source_mode"]
    )
    assert (
        gate.authorize(file, dict(sha256="a" * 64, name="fixture", version="1"), raw)[
            "runtime_authorized"
        ]
        is False
    )
    with pytest.raises(ValueError):
        reject_packaging_content(row["path"], raw)
    expired = g.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    with pytest.raises(ValueError, match="EXPIRED"):
        InertPayloadContentGate(contract, expired, review_sha256="d" * 64)


def test_tool_audit_failure_consumes_one_attempt_and_halts(bundle, tmp_path):
    from adaptive_agent_harness.porting.vision_packaging import wheel_runtime_payload_subject
    from adaptive_agent_harness.runtime.wheel_payload import invoke_wheel_payload_tool

    output, plan, *_ = bundle
    now = datetime.now(UTC)
    p = WheelPayloadSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
        materialization_plan_sha256=plan["plan_sha256"],
        environment_sha256=plan["environment_sha256"],
    )
    contract = dict(
        protocol="EXACT_INERT_PAYLOAD_CONTENT_V1",
        plan_sha256=plan["plan_sha256"],
        environment_sha256=plan["environment_sha256"],
        scanner_sha256=credential_scanner_hash(),
        files=[],
        runtime_authorized=False,
    )
    tool = grant(
        "PAYLOAD_TOOL", wheel_runtime_payload_subject(plan, output), "a" * 64, p.expires_at
    )
    content = grant("CONTENT_TOOL", content_hash(contract), "a" * 64, p.expires_at)

    class FailingAudit:
        def __call__(self, rows):
            return {"committed": 0}

        def finish_storage(self):
            return {"verified": True}

    a = WheelPayloadAuthority(tmp_path / "failure.sqlite", p, create=True)
    try:
        with pytest.raises(ValueError, match="AUDIT_COMMIT"):
            invoke_wheel_payload_tool(
                a,
                plan,
                output,
                tool,
                content_contract=contract,
                content_approval=content,
                audit=FailingAudit(),
                check=lambda: None,
            )
        state = a.snapshot()
        assert state["used"] == 1 and state["halted"] and not state["pending"]
        assert not output.exists()
    finally:
        a.close()


def test_first_deep_member_keeps_every_directory_private(bundle):
    import base64
    import hashlib
    import stat
    import zipfile

    from adaptive_agent_harness.porting.vision_packaging import (
        materialize_wheel_runtime_payload,
        plan_wheel_runtime_payload,
        verify_wheel_runtime_payload,
    )

    output, _, sources, _, exclusions = bundle
    path = Path(sources[0]["path"])
    with zipfile.ZipFile(path) as archive:
        bodies = {
            ("deep/first/nested/module.py" if n == "demo/__init__.py" else n): archive.read(n)
            for n in archive.namelist()
        }
    record = "demo-1.0.dist-info/RECORD"
    lines = []
    for name, body in bodies.items():
        if name != record:
            encoded = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=").decode()
            lines.append(f"{name},sha256={encoded},{len(body)}\n")
    bodies[record] = ("".join(lines) + record + ",,\n").encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, body in bodies.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, body)
    sources[0]["artifact"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    sources[0]["artifact"]["size_bytes"] = path.stat().st_size
    members = [
        dict(
            package="demo",
            path=name,
            sha256=hashlib.sha256(body).hexdigest(),
            bytes=len(body),
            mode=stat.S_IFREG | 0o644,
        )
        for name, body in bodies.items()
    ]
    plan = plan_wheel_runtime_payload(sources, members, exclusions, environment_sha256="a" * 64)
    result = materialize_wheel_runtime_payload(
        output, plan, authorize=lambda _: True, observe=lambda *_: None
    )
    assert (
        verify_wheel_runtime_payload(output, plan, result, observe=lambda *_: None)[
            "files_verified"
        ]
        == 5
    )
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o700 for p in output.rglob("*") if p.is_dir())
