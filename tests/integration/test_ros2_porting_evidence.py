"""Explicit offline ROS readiness evidence replay; never pulls or starts an image."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.ros2 import ROS2SessionState
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.ros2 import ros2_progress
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


@pytest.fixture
def ros_evidence():
    value = os.environ.get("AAH_PHASE12_ROS2_EVIDENCE")
    if value is None:
        pytest.skip("Explicit ROS readiness evidence required; no live authority implied")
    root = Path(value)
    assert root.is_absolute() and not root.is_symlink()
    return root


def test_official_image_metadata_and_no_acquisition(ros_evidence):
    data = json.loads((ros_evidence / "ros-image-metadata.json").read_bytes())
    assert data["selected_tag"] == "jazzy-ros-core-noble"
    core = data["images"][0]
    assert {p["platform"]["architecture"] for p in core["platforms"]} == {"amd64", "arm64"}
    for platform in core["platforms"]:
        assert not platform["layers_downloaded"] and not platform["local_image_available"]
        assert platform["compressed_blob_bytes"] == sum(
            x["size"] for x in [platform["config"], *platform["layers"]]
        )
        assert platform["config_metadata"]["Entrypoint"] == ["/ros_entrypoint.sh"]
        assert platform["manifest_digest"].startswith("sha256:")


def test_both_architectures_have_verified_preview_contexts(ros_evidence):
    review = json.loads(
        (ros_evidence / "review-final/execution-readiness-review.json").read_bytes()
    )
    for build in review["builds"]:
        directory = Path(build["context_directory"])
        assert directory.is_relative_to(ros_evidence)
        ContainerHarnessBuilder().verify(directory)
        assert "RUN " not in (directory / "Dockerfile").read_text()
        assert (
            hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest()
            == build["manifest_sha256"]
        )
        assert "pull=0" in build["route"] and build["foreign_execution"] is False
    assert {b["platform"] for b in review["builds"]} == {"linux/amd64", "linux/arm64"}


def test_mock_ros_topics_and_sqlite_resume_are_not_live_evidence(ros_evidence):
    mock = json.loads((ros_evidence / "mock-e2e/completion-report.json").read_bytes())
    assert mock["status"] == "ROS2_OFFLINE_VERIFIED"
    assert mock["actual_docker_or_ros_executions"] == 0
    db = ros_evidence / "mock-e2e/session/session.sqlite"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with SQLiteHarnessStateStore(db, read_only=True) as store:
        state = store.load()
    assert isinstance(state, ROS2SessionState)
    assert state.metrics.evidence.value == "SIMULATED" and state.metrics.topic_pass
    assert len(state.reports.audit) == 4
    assert ros2_progress(db)["execution_authority"] is False
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_pending_unified_review_cannot_reuse_existing_scope(ros_evidence):
    review = json.loads(
        (ros_evidence / "review-final/execution-readiness-review.json").read_bytes()
    )
    assert review["status"] == "REQUESTED_NOT_EXECUTABLE" and not review["approval_issued"]
    assert not review["execution_authority"] and not review["arm64_runtime_allowed"]
    historical = json.loads((ros_evidence / "completion-report.json").read_bytes())
    assert review["implementation_sha256"] == historical["implementation_sha256"]
    assert review["parent_ledger_will_not_be_reset"]
    assert (
        hashlib.sha256(Path(review["parent_ledger"]).read_bytes()).hexdigest()
        == review["parent_ledger_sha256"]
    )
    # Historical readiness stays non-authoritative even after a separate user
    # approval creates the originally proposed output directory.
    assert historical["verdicts"]["docker_live"] == "BLOCKED"
    assert review["resource_policy"]["network"] == "none"
    assert review["dds"]["published_ports"] == []
