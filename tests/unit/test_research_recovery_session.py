"""A new recovery authority cannot reset or write its halted parent."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from tests.unit.test_research_development import review as review

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.research_session import ResearchRecoverySessionRequest
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.research_development import activate_research_session


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def recovery(review):
    path, sha, approvals, _ = review
    old = json.loads(path.read_bytes())["policy"]
    project = path.parent / "aah"
    root = project / "artifacts"
    parent = root / "old"
    parent.mkdir(parents=True)
    old_review = parent / "review.json"
    old_review.write_bytes(path.read_bytes())
    old_ledger = parent / "authority.sqlite"
    authority = activate_research_session(old_review, sha, approvals, old_ledger)
    run, _ = authority.reserve("BUILD", rationale="unit parent failure")
    authority.settle(run, receipt_sha256="1" * 64, verified=False, safety_failure="AUDIT_FAILURE")
    authority.close()
    before = digest(old_ledger)
    evidence = root / "recovery-evidence.json"
    evidence.write_text('{"offline_only":true}')
    new = root / "new"
    new.mkdir()
    scope = ResearchRecoverySessionRequest(
        project_root=str(project),
        source_root=old["source_root"],
        package_sha256="a" * 64,
        lock_sha256="b" * 64,
        implementation_sha256=implementation_hash(),
        environment_manifest_sha256="c" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=2),
        parent_session_id=old["session_id"],
        parent_ledger=str(old_ledger),
        parent_ledger_sha256=before,
        recovery_evidence_path=str(evidence),
        recovery_evidence_sha256=digest(evidence),
        agent_source_sha256="d" * 64,
    )
    request = {"policy": scope.model_dump(mode="json")}
    review_path = new / "review.json"
    review_path.write_text(json.dumps(request))
    review_sha = digest(review_path)
    grants = tuple(
        IntegrationApproval(
            action=action,
            subject_sha256=content_hash(request),
            approved_by="UNIT_TEST_ONLY",
            status="APPROVED",
            review_sha256=review_sha,
            expires_at=scope.expires_at,
        )
        for action in ("SESSION_OPEN", "BUILD_IMAGE", "EXECUTE_AGENT", "TERMINATE_AGENT")
    )
    return review_path, review_sha, grants, new / "authority.sqlite", old_ledger, before


def retry_proof(**changes):
    return {
        "reason": "PYTHON_IMPORT",
        "cleanup_verified": True,
        "audit_complete": True,
        "integrity_verified": True,
        "evidence_sha256": "f" * 64,
        **changes,
    }


def test_independent_3_2_5_budget_keeps_parent_byte_identical(recovery):
    path, sha, grants, ledger, parent, before = recovery
    a = activate_research_session(path, sha, grants, ledger)
    assert isinstance(a.policy.scope, ResearchRecoverySessionRequest)
    assert (a.policy.deadline - a.policy.activated_at).total_seconds() == 3600
    image = "sha256:" + "e" * 64
    for n in range(3):
        run, _ = a.reserve("BUILD", rationale=f"new analyzed cause {n}")
        a.settle(
            run,
            receipt_sha256="2" * 64,
            verified=n == 2,
            image_id=image if n == 2 else None,
            retry_evidence=retry_proof(),
        )
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        a.reserve("BUILD", rationale="fourth")
    for n in range(2):
        run, _ = a.reserve("PROBE", rationale=f"import analysis {n}", image_id=image)
        a.settle(
            run,
            receipt_sha256="3" * 64,
            verified=n == 1,
            image_id=image,
            retry_evidence=retry_proof(),
        )
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        a.reserve("PROBE", rationale="third", image_id=image)
    for n in range(5):
        run, _ = a.reserve("AGENT", rationale=f"execution {n}", image_id=image)
        a.settle(run, receipt_sha256="4" * 64, verified=n == 4, image_id=image)
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        a.reserve("AGENT", rationale="sixth", image_id=image)
    assert a.snapshot()["used"] == 10 and not a.snapshot()["halted"]
    a.close()
    assert digest(parent) == before


@pytest.mark.parametrize(
    "fault", ["cleanup_verified", "audit_complete", "integrity_verified", "safety"]
)
def test_retry_never_bypasses_safety_stop(recovery, fault):
    path, sha, grants, ledger, parent, before = recovery
    a = activate_research_session(path, sha, grants, ledger)
    run, _ = a.reserve("BUILD", rationale="unit attempt")
    a.settle(
        run,
        receipt_sha256="5" * 64,
        retry_evidence=retry_proof(**({fault: False} if fault != "safety" else {})),
        safety_failure="OOM" if fault == "safety" else None,
    )
    assert a.snapshot()["halted"]
    with pytest.raises(ValueError, match="STOPPED"):
        a.reserve("BUILD", rationale="must not restart")
    a.close()
    assert digest(parent) == before


def test_changed_parent_blocks_new_activation(recovery):
    path, sha, grants, ledger, parent, _ = recovery
    with parent.open("ab") as stream:
        stream.write(b"unit tamper")
    with pytest.raises(ValueError, match="PARENT_OR_EVIDENCE_CHANGED"):
        activate_research_session(path, sha, grants, ledger)
    assert not ledger.exists()


def test_proposed_request_is_not_execution_authority(recovery):
    path, _, _, ledger, _, _ = recovery
    scope = ResearchRecoverySessionRequest.model_validate(json.loads(path.read_bytes())["policy"])
    assert scope.execution_authority is False and scope.status == "REQUESTED"
    with pytest.raises(ValueError):
        ResearchRecoverySessionRequest.model_validate(
            {**scope.model_dump(), "max_copy_only_builds": 4}
        )
    assert not ledger.exists()


def test_changed_cli_helper_requires_revision_fingerprints(recovery, monkeypatch):
    from adaptive_agent_harness.runtime import research_development

    path, sha, grants, ledger, parent, before = recovery
    a = activate_research_session(path, sha, grants, ledger)
    monkeypatch.setattr(research_development, "implementation_hash", lambda: "e" * 64)
    with pytest.raises(ValueError, match="REVISION_EVIDENCE_REQUIRED"):
        a.reserve("BUILD", rationale="helper correction without evidence")
    values = {
        key: "f" * 64
        for key in (
            "package_sha256",
            "environment_manifest_sha256",
            "context_inventory_sha256",
            "commands_sha256",
            "regression_evidence_sha256",
        )
    }
    values.update(
        implementation_sha256="e" * 64,
        agent_source_sha256=a.policy.scope.agent_source_sha256,
        lock_sha256=a.policy.scope.lock_sha256,
    )
    run, _ = a.reserve(
        "BUILD",
        rationale="helper correction with regression and material fingerprints",
        execution_revision=values,
    )
    assert a.snapshot()["events"][-1]["execution_revision"] == values
    a.settle(run, receipt_sha256="1" * 64, safety_failure="unit cleanup halt")
    a.close()
    assert digest(parent) == before


def test_critical_policy_change_cannot_be_delegated(recovery, monkeypatch):
    from adaptive_agent_harness.runtime import research_development

    path, sha, grants, ledger, _, _ = recovery
    a = activate_research_session(path, sha, grants, ledger)
    monkeypatch.setattr(research_development, "recovery_invariants_hash", lambda: "0" * 64)
    with pytest.raises(ValueError, match="SAFETY_IMPLEMENTATION_CHANGED"):
        a.reserve("BUILD", rationale="cannot revise authority or Managed policy")
    assert a.snapshot()["used"] == 0
    a.close()


def test_old_probe_cannot_qualify_a_new_build(recovery):
    path, sha, grants, ledger, _, _ = recovery
    a = activate_research_session(path, sha, grants, ledger)
    images = ["sha256:" + "a" * 64, "sha256:" + "b" * 64]
    for n, image in enumerate(images):
        run, _ = a.reserve("BUILD", rationale=f"build revision {n}")
        a.settle(run, receipt_sha256="a" * 64, verified=True, image_id=image)
        if n:
            for old_image in images:
                with pytest.raises(ValueError, match="NOT_QUALIFIED|PREDATES_CURRENT_BUILD"):
                    a.reserve("AGENT", rationale="stale probe", image_id=old_image)
        probe, _ = a.reserve("PROBE", rationale=f"current image imports {n}", image_id=image)
        a.settle(probe, receipt_sha256="b" * 64, verified=True, image_id=image)
    a.close()


def test_policy_file_change_blocks_activation(recovery):
    path, _, grants, ledger, _, _ = recovery
    value = json.loads(path.read_bytes())
    policy = path.parents[2] / "policy.txt"
    policy.write_text("reviewed")
    value["policy_files_sha256"] = {str(policy): digest(policy)}
    path.write_text(json.dumps(value))
    sha = digest(path)
    grants = tuple(
        g.model_copy(update={"review_sha256": sha, "subject_sha256": content_hash(value)})
        for g in grants
    )
    policy.write_text("changed")
    with pytest.raises(ValueError, match="POLICY_FILE_CHANGED"):
        activate_research_session(path, sha, grants, ledger)
    assert not ledger.exists()
