"""Exact approval and durable Research delegation; no runtime is executed."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.research_session import ResearchSessionRequest
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.research_development import (
    ResearchDevelopmentAuthority,
    activate_research_session,
)

IMAGE = "sha256:" + "e" * 64


@pytest.fixture
def review(tmp_path):
    scope = ResearchSessionRequest(
        project_root=str(tmp_path / "aah"),
        source_root=str(tmp_path / "Agent"),
        package_sha256="a" * 64,
        lock_sha256="b" * 64,
        implementation_sha256=implementation_hash(),
        environment_manifest_sha256="c" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    value = {"policy": scope.model_dump(mode="json")}
    path = tmp_path / "review.json"
    path.write_text(json.dumps(value))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    approvals = tuple(
        IntegrationApproval(
            action=action,
            subject_sha256=content_hash(value),
            approved_by="UNIT_TEST_ONLY",
            expires_at=scope.expires_at,
            status="APPROVED",
            review_sha256=sha,
        )
        for action in ("SESSION_OPEN", "BUILD_IMAGE", "EXECUTE_AGENT", "TERMINATE_AGENT")
    )
    return path, sha, approvals, tmp_path / "authority.sqlite"


@pytest.mark.parametrize("failure", ["none", "requested", "hash", "expired"])
def test_no_activation_without_exact_valid_grants(review, failure):
    path, sha, approvals, ledger = review
    if failure == "none":
        approvals = ()
    elif failure == "requested":
        approvals = tuple(a.model_copy(update={"status": "REQUESTED"}) for a in approvals)
    elif failure == "hash":
        sha = "0" * 64
    else:
        approvals = tuple(
            a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
            for a in approvals
        )
    with pytest.raises(ValueError):
        activate_research_session(path, sha, approvals, ledger)
    assert not ledger.exists()


def test_restarts_keep_pending_budget_and_qualification(review):
    path, sha, approvals, ledger = review
    authority = activate_research_session(path, sha, approvals, ledger)
    with pytest.raises(ValueError, match="NOT_QUALIFIED"):
        authority.reserve("AGENT", rationale="not built", image_id=IMAGE)
    build, grants = authority.reserve("BUILD", rationale="exact sealed COPY context")
    assert len(grants) == 2
    policy = authority.policy
    authority.close()
    authority = ResearchDevelopmentAuthority(ledger, policy)
    with pytest.raises(ValueError, match="PENDING"):
        authority.reserve("BUILD", rationale="must not reset")
    authority.settle(build, receipt_sha256="1" * 64, verified=True, image_id=IMAGE)
    probe, _ = authority.reserve("PROBE", rationale="imports and ABI", image_id=IMAGE)
    authority.settle(probe, receipt_sha256="2" * 64, verified=True, image_id=IMAGE)
    for index in range(5):
        run, _ = authority.reserve("AGENT", rationale=f"analysis {index}", image_id=IMAGE)
        authority.settle(run, receipt_sha256="3" * 64, verified=index == 4, image_id=IMAGE)
    with pytest.raises(ValueError, match="EXHAUSTED"):
        authority.reserve("AGENT", rationale="sixth is forbidden", image_id=IMAGE)
    authority.complete("3" * 64)
    authority.close()
    authority = ResearchDevelopmentAuthority(ledger, policy)
    assert authority.snapshot()["used"] == 7
    assert authority.snapshot()["completed"]
    authority.close()


@pytest.mark.parametrize("failure", ["probe", "safety", "image", "expiry", "integrity"])
def test_stop_boundaries(review, failure):
    path, sha, approvals, ledger = review
    authority = activate_research_session(path, sha, approvals, ledger)
    build, _ = authority.reserve("BUILD", rationale="initial build")
    if failure == "integrity":
        authority.db.execute("UPDATE events SET digest='bad' WHERE seq=1")
        with pytest.raises(ValueError, match="INTEGRITY"):
            authority.snapshot()
    else:
        authority.settle(build, receipt_sha256="1" * 64, verified=True, image_id=IMAGE)
        if failure == "image":
            with pytest.raises(ValueError, match="NOT_QUALIFIED"):
                authority.reserve("PROBE", rationale="wrong image", image_id="sha256:" + "f" * 64)
        elif failure == "expiry":
            with pytest.raises(ValueError, match="EXPIRED"):
                authority.reserve(
                    "PROBE", rationale="too late", image_id=IMAGE, now=authority.policy.deadline
                )
        else:
            probe, _ = authority.reserve("PROBE", rationale="qualify", image_id=IMAGE)
            authority.settle(
                probe,
                receipt_sha256="2" * 64,
                image_id=IMAGE,
                verified=failure != "probe",
                safety_failure="AUDIT_FAILURE" if failure == "safety" else None,
            )
            assert authority.snapshot()["halted"]
            with pytest.raises(ValueError, match="STOPPED"):
                authority.reserve("AGENT", rationale="cannot continue", image_id=IMAGE)
    authority.close()
