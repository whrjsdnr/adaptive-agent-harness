from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.runtime.vision_standalone import (
    Arm64MaterializationAuthority,
    Arm64MaterializationSessionPolicy,
    Arm64RootfsAuthority,
)


def stage_policy(tmp_path):
    now = datetime.now(UTC)
    return Arm64MaterializationSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
        rootfs_manifest_sha256="c" * 64,
        materialization_plan_sha256="d" * 64,
        environment_sha256="e" * 64,
    )


def test_image_free_policy_cannot_be_used_to_reserve_runtime_or_expand_authority(tmp_path):
    policy = stage_policy(tmp_path)
    assert policy.image_id is None
    with pytest.raises(ValueError, match="MATERIALIZATION_ONLY"):
        Arm64RootfsAuthority(tmp_path / "invalid.sqlite", policy, create=True)
    assert not (tmp_path / "invalid.sqlite").exists()
    authority = Arm64MaterializationAuthority(tmp_path / "ledger.sqlite", policy, create=True)
    for phase in ["probe", "agent"]:
        with pytest.raises(ValueError, match="PHASE_REVISION"):
            authority.reserve_phase(phase, rationale="fixture", revision_sha256="f" * 64)
    run = authority.reserve_phase("rootfs", rationale="fixture", revision_sha256="f" * 64)
    authority.settle_phase(run, "1" * 64, accepted=True)
    authority.complete("1" * 64)
    authority.close()
    reopened = Arm64MaterializationAuthority(tmp_path / "ledger.sqlite", policy)
    assert reopened.snapshot()["completed"] and reopened.snapshot()["used"] == 1
    with pytest.raises(ValueError, match="STOPPED"):
        reopened.reserve_phase("rootfs", rationale="fixture", revision_sha256="f" * 64)
    reopened.close()
