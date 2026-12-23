"""Explicit offline PX4 evidence replay. Never starts ROS, Docker, or a simulator."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.px4 import telemetry_progress
from adaptive_agent_harness.runtime.managed import implementation_hash


@pytest.fixture
def evidence():
    name = os.environ.get("AAH_PHASE13_EVIDENCE")
    if name is None:
        pytest.skip("Select recorded PX4 preparation evidence explicitly; no execution authority")
    root = Path(name)
    assert root.is_absolute() and not root.is_symlink()
    return root


def test_stable_definitions_match_but_beta_is_a_separate_candidate(evidence):
    stable = json.loads((evidence / "message-definition-evidence.json").read_bytes())
    beta = json.loads((evidence / "prebuilt-message-comparison.json").read_bytes())
    assert all(row["definitions_match"] for row in stable["files"].values())
    assert not beta["files"]["VehicleStatus"]["definitions_match"]
    assert not beta["files"]["BatteryStatus"]["definitions_match"]
    upstream = json.loads((evidence / "upstream-metadata.json").read_bytes())
    assert any(
        e["source"] == "prebuilt_image" and e["http_status"] == 404 for e in upstream["errors"]
    )


def test_candidate_metadata_has_immutable_digest_without_local_acquisition(evidence):
    data = json.loads((evidence / "prebuilt-candidate-metadata.json").read_bytes())["image"]
    assert data["manifest_digest"].startswith("sha256:")
    assert not data["locally_acquired"]
    assert data["compressed_blob_bytes"] == sum(
        v["size"] for v in [data["config"], *data["layers"]]
    )
    assert data["compressed_blob_bytes"] == 1015034008


def test_core_builder_preview_reuses_verified_probe_and_cannot_install(evidence):
    root = evidence / "review-final"
    review = json.loads((root / "execution-approval-request.json").read_bytes())
    package = Path(review["build"]["context"])
    manifest = ContainerHarnessBuilder().verify(package)
    assert "RUN " not in (package / "Dockerfile").read_text()
    assert (
        manifest.specification_sha256
        == hashlib.sha256((package / "harness.yaml").read_bytes()).hexdigest()
    )
    source = Path(__file__).absolute().parents[1] / "fixtures/ros2_topic_agent/app.py"
    assert (package / "harness/ros2_policy_probe.py").read_bytes() == source.read_bytes()
    assert review["implementation_sha256"] == implementation_hash()
    assert review["resources"]["network"] == "none" and not review["resources"]["host_ports"]


def test_mock_metrics_resume_never_claims_actual_runtime_or_clock_sync(evidence):
    root = evidence / "review-final"
    mock = json.loads((root / "mock-e2e.json").read_bytes())
    assert mock["actual_px4_gazebo_ros_node_runs"] == 0
    assert (
        mock["result"]["evidence"] == "SIMULATED" and mock["result"]["status"] == "MOCK_VALIDATED"
    )
    for metrics in mock["result"]["topics"]:
        assert metrics["absolute_latency_ms"] is None and metrics["source_sequence_missing"] is None
    db = root / "mock-session/session.sqlite"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    progress = telemetry_progress(db)
    assert progress["recorded_stage"] == "COMPLETED"
    assert progress["current_liveness"] == "UNKNOWN" and not progress["execution_authority"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_new_scope_is_requested_not_self_approved_and_keeps_consumed_parent(evidence):
    review = json.loads((evidence / "review-final/execution-approval-request.json").read_bytes())
    assert review["status"] == "REQUESTED_NOT_EXECUTABLE"
    assert not review["approval_issued"] and not review["execution_authority"]
    assert review["requested_caps"] == {
        "image_acquisitions": 1,
        "builds": 1,
        "containers": 1,
        "container_cleanups": 1,
        "image_tag_cleanups": 1,
        "automatic_retries": 0,
    }
    assert review["experimental_beta_requires_explicit_user_consent"]
    assert review["profile_template"]["message_evidence"] == "EXPECTED_FROM_FIRMWARE"
    assert review["parent_ros2_scope_consumed_counts"]["CONTAINER"] == 4
    old = (
        Path(__file__).absolute().parents[2]
        / "artifacts/phase12-ros2-native-20261021/review-final/live-not-approved/scope-ledger.sqlite"
    )
    assert hashlib.sha256(old.read_bytes()).hexdigest() == review["parent_ros2_scope_ledger_sha256"]
