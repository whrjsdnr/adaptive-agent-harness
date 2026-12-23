"""Verify actual Phase12 evidence when selected; never launch Docker on test collection."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.docker_trial import validate_guest
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


@pytest.fixture
def evidence():
    value = os.environ.get("AAH_PHASE12_EVIDENCE")
    if value is None:
        pytest.skip("Select preserved live evidence explicitly; this test does not execute Docker")
    root = Path(value)
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("LIVE_EVIDENCE_PATH_INVALID")
    return root


def test_real_buildkit_and_guest_three_worker_variants(evidence):
    report = json.loads((evidence / "attempt-3/live-results.json").read_bytes())
    rows = [
        v
        for v in report["outcomes"]
        if v["review"]["kind"] == "CONTAINER" and v["review"]["mode"] == "run"
    ]
    assert len(rows) == 33
    for row in rows:
        result = row["result"]
        assert (
            result["status"] == "PASS"
            and result["cleanup_verified"]
            and result["termination_confirmed"]
        )
        assert result["exit_code"] == 0 and not result["timeout"] and not result["oom_killed"]
        validate_guest(result["guest"], row["review"]["workers"])
    assert {v["review"]["workers"] for v in rows} == {1, 2, 4}
    build = json.loads((evidence / "attempt-3/build/receipt.json").read_bytes())
    assert build["status"] == "PASS" and build["buildkit"]["transport"] == "ENGINE_BUILDKIT_V2"
    assert build["buildkit"]["http_status"] == 200


def test_failures_and_unexecuted_oom_are_not_relabelled(evidence):
    earlier = json.loads((evidence / "attempt-2/live-results.json").read_bytes())
    assert earlier["status"] == "FAILED"
    data = json.loads((evidence / "attempt-3/live-results.json").read_bytes())
    timeout = data["outcomes"][-1]
    assert timeout["review"]["mode"] == "timeout" and timeout["result"]["status"] == "FAILED"
    assert timeout["result"]["timeout"] and timeout["result"]["termination_confirmed"]
    assert timeout["result"]["error"] == "LOGS_UNAVAILABLE"
    assert not any(v["review"]["mode"] == "oom" for v in data["outcomes"])
    assert all(
        v["result"]["cleanup_verified"]
        for v in data["outcomes"]
        if v["review"]["kind"] == "CONTAINER"
    )


def test_durable_audit_receipt_binding_and_no_budget_reset(evidence):
    path = evidence / "docker-dev-test.sqlite"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with SQLiteHarnessStateStore(path, read_only=True) as store:
        state = store.load()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sum(v.kind == "BUILD" for v in state.reservations) == 3
    assert sum(v.kind == "CONTAINER" for v in state.reservations) == 37
    assert sum(v.kind == "NATIVE" for v in state.reservations) == 34
    for receipt in (evidence / "attempt-3").glob("run-*/receipt.json"):
        value = json.loads(receipt.read_bytes())
        assert any(
            e.kind == "RESPONSE" and e.result_sha256 == content_hash(value)
            for e in state.reports.audit
        )


def test_metrics_preserve_noncomparability_and_cleanup(evidence):
    data = json.loads((evidence / "benchmark-summary.json").read_bytes())
    assert not data["direct_comparison_valid"] and data["native_docker_effect_size"] is None
    assert len(data["summary"]) == 6 and all(v["measured"] == 10 for v in data["summary"])
    verification = json.loads((evidence / "evidence-verification.json").read_bytes())
    assert verification["status"] == "PASS" and verification["remaining_owned_containers"] == []
    assert verification["read_only_restore_preserved_database"]
