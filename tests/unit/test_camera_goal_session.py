"""Offline SQLite reservation fixtures, never live attempts or execution grants."""

from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.runtime.camera_live_session import (
    CameraGoalSessionPolicy,
    CameraLiveAuthority,
    CameraLiveSessionPolicy,
    camera_session_policy_type,
)


def policy(root):
    now = datetime.now(UTC)
    return CameraGoalSessionPolicy(
        project_root=str(root),
        created_at=now,
        expires_at=now + timedelta(hours=6),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
    )


def test_only_exact_explicit_goal_budget_selects_extended_policy():
    assert (
        camera_session_policy_type({"session_seconds": 1800, "camera_attempts": 3})
        is CameraLiveSessionPolicy
    )
    assert (
        camera_session_policy_type(
            {
                "session_seconds": 21600,
                "camera_attempts": 15,
                "goal_delegation": "CAMERA_E2E_6H_15_V1",
            }
        )
        is CameraGoalSessionPolicy
    )
    for bad in [
        {"session_seconds": 21600, "camera_attempts": 15},
        {"session_seconds": 21601, "camera_attempts": 15, "goal_delegation": "CAMERA_E2E_6H_15_V1"},
        {"session_seconds": 1800, "camera_attempts": 15},
    ]:
        with pytest.raises(ValueError, match="EXACT_SESSION_BUDGET"):
            camera_session_policy_type(bad)


def test_failed_fixture_attempts_consume15_and_restart_cannot_reset(tmp_path):
    p = policy(tmp_path)
    path = tmp_path / "fixture-ledger.sqlite"
    a = CameraLiveAuthority(path, p, create=True)
    for index in range(15):
        run = a.reserve_camera(
            rationale="OFFLINE budget fixture only",
            revision_sha256=f"{index:064x}",
            now=p.created_at,
        )
        a.settle_phase(run, "c" * 64, accepted=False)
        if index == 4:
            a.close()
            a = CameraLiveAuthority(path, p)
    assert a.snapshot()["used"] == 15
    with pytest.raises(ValueError, match="EXHAUSTED"):
        a.reserve_camera(
            rationale="OFFLINE rejected16th", revision_sha256="d" * 64, now=p.created_at
        )
    a.close()


def test_pending_halt_and_expiry_are_not_recoverable_by_goal_budget(tmp_path):
    p = policy(tmp_path)
    a = CameraLiveAuthority(tmp_path / "fixture.sqlite", p, create=True)
    run = a.reserve_camera(rationale="OFFLINE fixture", revision_sha256="c" * 64, now=p.created_at)
    with pytest.raises(ValueError, match="STOPPED"):
        a.reserve_camera(
            rationale="OFFLINE concurrent rejected", revision_sha256="d" * 64, now=p.created_at
        )
    a.settle_phase(run, "e" * 64, accepted=False, safety_failure="OFFLINE_OOM_FIXTURE")
    before = a.snapshot()["head"]
    with pytest.raises(ValueError, match="STOPPED"):
        a.reserve_camera(
            rationale="OFFLINE halted rejected", revision_sha256="d" * 64, now=p.created_at
        )
    assert a.snapshot()["head"] == before
    a.close()
    b = CameraLiveAuthority(tmp_path / "expiry.sqlite", p, create=True)
    with pytest.raises(ValueError, match="EXPIRED"):
        b.reserve_camera(rationale="OFFLINE late", revision_sha256="f" * 64, now=p.expires_at)
    b.close()


def test_continuation_requires_prior_attempt_offset_and_original_deadline():
    from adaptive_agent_harness.runtime.camera_live_session import CameraContinuationSessionPolicy

    scope = {
        "session_seconds": 21600,
        "camera_attempts": 13,
        "goal_delegation": "CAMERA_E2E_6H_CONTINUATION_13_V1",
        "prior_used_attempts": 2,
        "goal_deadline": "2026-10-29T05:32:01.433143Z",
    }
    assert camera_session_policy_type(scope) is CameraContinuationSessionPolicy
    assert CameraContinuationSessionPolicy.model_fields["max_runs"].default == 13
    for change in ({"prior_used_attempts": 0}, {"goal_deadline": None}, {"camera_attempts": 15}):
        with pytest.raises(ValueError, match="EXACT_SESSION_BUDGET"):
            camera_session_policy_type({**scope, **change})
