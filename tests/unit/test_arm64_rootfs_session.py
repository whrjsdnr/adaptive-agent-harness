from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.runtime.vision_standalone import (
    Arm64RootfsAuthority,
    Arm64RootfsSessionPolicy,
    VisionStandaloneAuthority,
)


def policy(tmp_path):
    now = datetime.now(UTC)
    return Arm64RootfsSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(hours=8),
        image_id="sha256:" + "a" * 64,
        review_sha256="b" * 64,
        scope_sha256="c" * 64,
        rootfs_manifest_sha256="d" * 64,
        materialization_plan_sha256="e" * 64,
    )


def reserve(authority, phase, revision="f" * 64):
    return authority.reserve_phase(phase, rationale="unit-fixture-only", revision_sha256=revision)


def test_rootfs_probe_agent_sequence_and_separate_budgets(tmp_path):
    ledger = tmp_path / "ledger.sqlite"
    authority = Arm64RootfsAuthority(ledger, policy(tmp_path), create=True)
    try:
        with pytest.raises(ValueError, match="ACCEPTED_ROOTFS"):
            reserve(authority, "probe")
        root = reserve(authority, "rootfs")
        authority.settle_phase(root, "1" * 64, accepted=True)
        with pytest.raises(ValueError, match="ACCEPTED_ROOTFS"):
            reserve(authority, "probe", revision="0" * 64)
        for _ in range(10):
            probe = reserve(authority, "probe")
            authority.settle_phase(probe, "2" * 64, accepted=True)
        with pytest.raises(ValueError, match="BUDGET"):
            reserve(authority, "probe")
        for _ in range(5):
            run = reserve(authority, "agent")
            authority.settle_phase(run, "3" * 64, accepted=True)
        assert authority.snapshot()["used"] == 16
        with pytest.raises(ValueError, match="BUDGET"):
            reserve(authority, "agent")
    finally:
        authority.close()


def test_failed_rootfs_spends_budget_and_halt_is_preserved(tmp_path):
    scope = policy(tmp_path)
    path = tmp_path / "ledger.sqlite"
    authority = Arm64RootfsAuthority(path, scope, create=True)
    for _ in range(3):
        run = reserve(authority, "rootfs")
        authority.settle_phase(run, "1" * 64, accepted=False)
    with pytest.raises(ValueError, match="BUDGET"):
        reserve(authority, "rootfs")
    authority.close()
    reopened = Arm64RootfsAuthority(path, scope)
    assert reopened.snapshot()["used"] == 3
    reopened.close()
    other = Arm64RootfsAuthority(tmp_path / "halt.sqlite", scope, create=True)
    run = reserve(other, "rootfs")
    other.settle_phase(run, "2" * 64, accepted=False, safety_failure="INTEGRITY_FAILURE")
    with pytest.raises(ValueError, match="STOPPED"):
        reserve(other, "rootfs")
    other.close()


def test_new_policy_cannot_enter_old_authority_or_revision_recovery(tmp_path):
    scope = policy(tmp_path)
    with pytest.raises(ValueError, match="DEDICATED_AUTHORITY"):
        VisionStandaloneAuthority(tmp_path / "forbidden.sqlite", scope, create=True)
    assert not (tmp_path / "forbidden.sqlite").exists()
    authority = Arm64RootfsAuthority(tmp_path / "ledger.sqlite", scope, create=True)
    with pytest.raises(ValueError, match="NEW_REVISION_REVIEW"):
        authority.reserve_cwd_recovery()
    authority.close()
