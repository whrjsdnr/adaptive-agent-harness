"""Pre-bootstrap validation must observe work without granting a Live attempt."""

import json

import pytest
from scripts import run_arm64_materialization as runner
from tests.unit import test_arm64_materialization_review as review_tests

from adaptive_agent_harness.porting.arm64_materialization import validate_materialization_plan


@pytest.fixture
def fixture_review(tmp_path, monkeypatch):
    return review_tests.fixture_review.__wrapped__(tmp_path, monkeypatch)


def test_validation_observes_separate_slow_preflight_operations(fixture_review, monkeypatch):
    path, digest, authorization = fixture_review
    clock = [0.0]
    observed = [0.0]
    gaps = []
    for name in ("load_json", "implementation_hash", "script_inventory", "content_hash"):
        original = getattr(runner, name)

        def slow(*args, _original=original, **kwargs):
            clock[0] += 0.8
            return _original(*args, **kwargs)

        monkeypatch.setattr(runner, name, slow)

    def check():
        gap = clock[0] - observed[0]
        gaps.append(gap)
        if gap > 3:
            raise ValueError("ROOTFS_OBSERVATION_GAP")
        observed[0] = clock[0]

    runner.validate(path, digest, authorization, check=check)
    assert clock[0] > 3
    assert max(gaps) < 3
    assert not (path.parent / "execution").exists()


def test_single_blocking_preflight_operation_still_halts():
    clock = [0.0]

    def check():
        if clock[0] > 3:
            raise ValueError("ROOTFS_OBSERVATION_GAP")

    def blocking():
        clock[0] = 3.01

    with pytest.raises(ValueError, match="ROOTFS_OBSERVATION_GAP"):
        runner.observed_preflight(check, blocking)


def test_plan_validation_propagates_observer_failure(fixture_review):
    path, _, _ = fixture_review
    plan = json.loads((path.parent / "materialization-plan.json").read_text())
    calls = []

    def failed_observation():
        calls.append(True)
        if len(calls) == 3:
            raise ValueError("ROOTFS_OBSERVER_FAILURE")

    with pytest.raises(ValueError, match="ROOTFS_OBSERVER_FAILURE"):
        validate_materialization_plan(plan, check=failed_observation)
    assert len(calls) == 3
