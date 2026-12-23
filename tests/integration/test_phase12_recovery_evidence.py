"""Explicit replay of new live recovery evidence; no implicit Docker execution."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from adaptive_agent_harness.porting.docker_trial import validate_oom_guest
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


@pytest.fixture
def recovery():
    selected = os.environ.get("AAH_PHASE12_RECOVERY_EVIDENCE")
    if selected is None:
        pytest.skip("Select the new recovery evidence explicitly")
    root = Path(selected)
    assert root.is_absolute() and not root.is_symlink()
    live = json.loads((root / "live-results.json").read_bytes())
    verification = json.loads((root / "evidence-verification.json").read_bytes())
    assert live["status"] == verification["status"] == "PASS"
    return root, {x["result"]["mode"]: x["result"] for x in live["outcomes"]}, verification


def test_timeout_attach_eof_and_signal_recovery(recovery):
    _, modes, verification = recovery
    result = modes["timeout"]
    assert result["timeout"] and result["exit_code"] == 137 and not result["oom_killed"]
    assert result["attach_eof_verified"] and result["cleanup_verified"]
    row = next(x for x in verification["containers"] if x["mode"] == "timeout")
    signals = {e["attributes"].get("signal") for e in row["events"] if e["action"] == "kill"}
    assert signals == {"15", "9"}
    assert [e["action"] for e in row["events"]][-1] == "destroy"


def test_child_and_container_init_oom_have_kernel_evidence(recovery):
    _, modes, verification = recovery
    validate_oom_guest(modes["oom"]["guest"], modes["oom"])
    init = modes["oom-init"]
    assert init["oom_killed"] is True and init["exit_code"] == 137 and not init["timeout"]
    for row in verification["containers"]:
        if row["mode"].startswith("oom"):
            assert "oom" in {e["action"] for e in row["events"]}
            assert row["engine_container_namespace_cleanup"] and row["container_absent"]


def test_additive_ledger_resume_and_receipt_hashes(recovery):
    root, _, verification = recovery
    ledger = root / "docker-dev-test.sqlite"
    before = hashlib.sha256(ledger.read_bytes()).hexdigest()
    with SQLiteHarnessStateStore(ledger, read_only=True) as store:
        state = store.load()
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == before
    assert len(state.reservations) == verification["parent_reservations_carried"] + 11
    assert verification["cumulative_reservations"]["BUILD"] == 4
    assert verification["cumulative_reservations"]["CONTAINER"] == 41
    assert verification["parent_unchanged"]
    for receipt in verification["receipts"]:
        assert (
            hashlib.sha256((root / receipt["path"]).read_bytes()).hexdigest() == receipt["sha256"]
        )
        assert any(e.result_sha256 == receipt["audit_result_sha256"] for e in state.reports.audit)


def test_arm64_is_not_promoted_without_local_acquisition(recovery):
    root, _, verification = recovery
    review = json.loads((root / "arm64-acquisition-review.json").read_bytes())
    assert review["status"] == "REQUESTED_NOT_EXECUTABLE"
    assert review["platform"]["architecture"] == "arm64"
    assert not review["downloads_authorized"]
    assert verification["image_tag_absent"]
    assert all(row["container_absent"] for row in verification["containers"])
