"""Read-only replay of explicitly selected ROS Live evidence; never dispatch Docker."""

import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest

from adaptive_agent_harness.benchmark.ros2 import validate_topic_report
from adaptive_agent_harness.contracts.base import EvidenceKind
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.ros2 import ROS2RuntimeProfile
from adaptive_agent_harness.porting.ros2 import ros2_progress
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@pytest.fixture
def live():
    name = os.environ.get("AAH_PHASE12_ROS2_LIVE_EVIDENCE")
    if name is None:
        pytest.skip("Select recorded ROS Live evidence; this test grants no execution authority")
    root = Path(name)
    assert root.is_absolute() and not root.is_symlink()
    evidence = json.loads((root / "live-root-reference.json").read_bytes())
    review_path = Path(evidence["review_path"])
    assert digest(review_path) == evidence["approved_review_sha256"]
    review = json.loads(review_path.read_bytes())
    output = Path(review["output_root"])
    results = json.loads((output / "live-results-continuation.json").read_bytes())
    assert results["status"] == "PASS"
    return root, output, review, results


def test_acquired_platform_content_and_two_copy_only_builds(live):
    root, _, review, results = live
    assert len(results["pulls"]) == len(results["builds"]) == 2
    assert results["arm64_runs"] == 0
    for build, approved in zip(results["builds"], review["builds"], strict=True):
        assert build["status"] == "PASS" and not build["foreign_execution"]
        assert build["inspect"]["Architecture"] == approved["platform"].split("/")[1]
        assert build["buildkit"]["context_sha256"] == approved["context_sha256"]
        assert build["buildkit"]["transport"] == "ENGINE_BUILDKIT_V2"
    for file in ("local-content-verification.json", "arm64-local-content-verification.json"):
        assert json.loads((root / file).read_bytes())["status"] == "PASS"


@pytest.mark.parametrize("index", range(4))
def test_actual_topic_capture_policy_receipt_and_readonly_resume(live, index):
    _, output, review, results = live
    job = review["runs"][index]
    run = results["runs"][index]
    session = output / f"session-{index + 1}"
    capture = json.loads((session / "bounded-attach-output.json").read_bytes())
    raw = capture["stdout"].encode()
    assert hashlib.sha256(raw).hexdigest() == capture["stdout_sha256"]
    profile = ROS2RuntimeProfile.model_validate(job["profile"])
    measured = validate_topic_report(raw, profile, evidence=EvidenceKind.MEASURED)
    assert measured.topic_pass and measured.report_sha256 == run["stdout_sha256"]
    assert measured.unique_received == measured.published == 100
    assert measured.lost == measured.duplicates == measured.reordered == 0
    assert run["status"] == "PASS" and run["exit_code"] == 0
    assert run["termination_confirmed"] and run["attach_eof_verified"]
    assert run["cleanup_verified"] and not run["timeout"] and not run["oom_killed"]
    assert json.loads((Path(job["output"]) / "receipt.json").read_bytes()) == run
    db = session / "session.sqlite"
    before = digest(db)
    with SQLiteHarnessStateStore(db, read_only=True) as store:
        state = store.load()
        assert state.stage == "COMPLETED" and len(state.reports.audit) == 4
        assert state.metrics.evidence == EvidenceKind.MEASURED
    progress = ros2_progress(db)
    assert progress["recorded_pubsub_status"] == "TOPIC_VALIDATED"
    assert progress["current_liveness"] == "UNKNOWN" and not progress["execution_authority"]
    assert digest(db) == before


def test_scope_ledger_preserves_failed_validation_and_cumulative_reservations(live):
    root, output, review, results = live
    assert results["scope_reservations"] == {
        "PULL": 2,
        "BUILD": 2,
        "CONTAINER": 4,
        "CONTAINER_CLEANUP": 4,
        "IMAGE_CLEANUP": 2,
    }
    assert digest(Path(review["parent_ledger"])) == review["parent_ledger_sha256"]
    path = output / "scope-ledger.sqlite"
    before = digest(path)
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        previous = "0" * 64
        events = []
        for seq, raw, parent, current in db.execute("SELECT * FROM audit ORDER BY seq"):
            assert seq == len(events) + 1 and parent == previous
            assert hashlib.sha256((previous + raw).encode()).hexdigest() == current
            previous = current
            events.append(json.loads(raw))
        actions = db.execute("SELECT approval,result FROM actions").fetchall()
        assert len(actions) == 14
        grants = [IntegrationApproval.model_validate_json(a) for a, _ in actions]
        assert len({g.approval_id for g in grants}) == 14
        assert all(g.status == "APPROVED" for g in grants)
        assert all(g.review_sha256 == review_hash(root) for g in grants)
        # The original operator interpretation failure remains in the ledger;
        # content verification annotates it without a second amd64 pull.
        assert sum(json.loads(r)["status"] == "FAILED" for _, r in actions) == 1
        assert any(e["kind"] == "VALIDATION_CORRECTION" for e in events)
    assert digest(path) == before


def review_hash(root):
    return json.loads((root / "live-root-reference.json").read_bytes())["approved_review_sha256"]


def test_cleanup_record_is_limited_to_new_test_tags(live):
    _, _, review, results = live
    cleaned = results["image_cleanups"]
    assert len(cleaned) == 2 and all(c["status"] == "PASS" and c["absent"] for c in cleaned)
    assert {c["tag"] for c in cleaned} == {b["tag"] for b in review["builds"]}
    assert results["official_base_images_retained_as_verified_cache"]
