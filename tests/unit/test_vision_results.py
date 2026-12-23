"""Offline storage and original Agent file contracts; never claim Agent execution."""

import hashlib
import json
import os

import pytest

from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.porting.vision_results import (
    collect_vision_result,
    native_zone_input_plan,
    vision_output_columns,
    vision_storage_plan,
)


def test_original_zone_dimensions_determine_native_file_contract(tmp_path):
    p = tmp_path / "zones.json"
    p.write_text(json.dumps({"schema_version": 1, "frame_size": [384, 288], "zones": []}))
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    args = dict(
        zones_path="zones.json",
        zones_sha256=digest,
        camera_width=1280,
        camera_height=960,
        policy=VisionFilePolicy(),
    )
    plan = native_zone_input_plan(tmp_path, **args)
    assert plan["storage"]["fits"] and plan["transform"] == "RESIZE_NEAREST"
    assert plan["zones_modified"] is False and plan["physical_zone_meaning"] == "UNKNOWN"
    with pytest.raises(ValueError, match="ASPECT_REVIEW"):
        native_zone_input_plan(tmp_path, **{**args, "camera_width": 1920, "camera_height": 1080})
    p.write_text("{}")
    with pytest.raises(ValueError, match="ZONES_CHANGED"):
        native_zone_input_plan(tmp_path, **args)


@pytest.fixture
def outputs(tmp_path):
    pipeline = tmp_path / "source/src/pipeline.py"
    pipeline.parent.mkdir(parents=True)
    pipeline.write_text("EVENT_FIELDS=['event_id']\nCLIP_FIELDS=['path']\n")
    columns = vision_output_columns(
        pipeline.parents[1], hashlib.sha256(pipeline.read_bytes()).hexdigest()
    )
    root = tmp_path / "run"
    root.mkdir()
    (root / "status.json").write_text(
        json.dumps(
            dict(
                status="completed",
                error=None,
                produced_frames=12,
                processed_frames=12,
                pending_at_stop=0,
                analyzed_queue_drops=0,
            )
        )
    )
    (root / "effective_config.json").write_text(
        json.dumps(dict(config=dict(mock_detection=False), source_sha256="a" * 64))
    )
    (root / "events.csv").write_text("event_id\n")
    (root / "clips.csv").write_text("path\n")
    return root, dict(expected_video_sha256="a" * 64, expected_frames=12, columns=columns)


def test_short_native_capture_fits_without_increasing_budget():
    assert not vision_storage_plan(1280, 960, VisionFilePolicy())["fits"]
    plan = vision_storage_plan(1280, 960, VisionFilePolicy(max_frames=12))
    assert plan["fits"] and plan["duration_seconds"] == 0.4
    assert plan["total_reserved_bytes"] < 64 * 1024**2
    assert plan["actual_encoding_and_source_rate_verified"] is False


@pytest.mark.parametrize("value", [0, -1, 9000, True])
def test_storage_dimensions_are_bounded(value):
    with pytest.raises(ValueError):
        vision_storage_plan(value, 960, VisionFilePolicy())


def test_optional_sync_does_not_require_unavailable_cross_stream_evidence():
    from tests.unit.test_sensor_data import endpoints

    from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
    from adaptive_agent_harness.contracts.base import Fact, known
    from adaptive_agent_harness.contracts.sensors import DroneDataProfile

    req, src = endpoints()
    src = src.model_copy(update={"synchronized": Fact()})
    report = CompatibilityEngine().assess_data(
        "a" * 64, (req,), DroneDataProfile(sources=(src,)), {req.name: src.name}
    )
    assert report.verdict == "DIRECT" and not report.execution_authority
    req = req.model_copy(update={"synchronized": known(True, "Required synchronization")})
    assert (
        CompatibilityEngine()
        .assess_data("a" * 64, (req,), DroneDataProfile(sources=(src,)), {req.name: src.name})
        .verdict
        == "UNKNOWN"
    )


def test_valid_empty_event_tables_are_not_fake_detection_or_execution(outputs):
    root, args = outputs
    result = collect_vision_result(root, **args)
    assert result["frames_processed"] == 12
    assert result["table_rows"] == {"events.csv": 0, "clips.csv": 0}
    assert not result["agent_execution_verified"] and not result["live_verified"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "failed"),
        ("error", "failure"),
        ("processed_frames", 0),
        ("analyzed_queue_drops", 1),
        ("processed_frames", True),
    ],
)
def test_failed_partial_or_invalid_agent_counts_are_rejected(outputs, field, value):
    root, args = outputs
    path = root / "status.json"
    status = json.loads(path.read_text())
    status[field] = value
    path.write_text(json.dumps(status))
    with pytest.raises(ValueError):
        collect_vision_result(root, **args)


@pytest.mark.parametrize(
    "fault", ["mock", "hash", "header", "row", "missing", "size", "link", "hardlink"]
)
def test_output_integrity_and_size_guards(outputs, fault):
    root, args = outputs
    if fault in {"mock", "hash"}:
        p = root / "effective_config.json"
        value = json.loads(p.read_text())
        if fault == "mock":
            value["config"]["mock_detection"] = True
        else:
            value["source_sha256"] = "b" * 64
        p.write_text(json.dumps(value))
    elif fault == "header":
        (root / "events.csv").write_text("bad\n")
    elif fault == "row":
        (root / "events.csv").write_text("event_id\na,b\n")
    elif fault == "missing":
        (root / "status.json").unlink()
    elif fault == "size":
        (root / "extra.bin").write_bytes(b"x" * (8 * 1024**2 + 1))
    else:
        p = root / "events.csv"
        other = root.parent / "foreign"
        p.rename(other)
        if fault == "link":
            p.symlink_to(other)
        else:
            os.link(other, p)
    with pytest.raises(ValueError):
        collect_vision_result(root, **args)


def test_clip_path_is_bounded_and_hashed(outputs):
    root, args = outputs
    p = root / "effective_config.json"
    value = json.loads(p.read_text())
    value["config"]["recording_dir"] = "/work/results/runs/run/clips"
    p.write_text(json.dumps(value))
    (root / "clips").mkdir()
    (root / "clips/clip.mp4").write_bytes(b"fixture-not-a-verified-codec")
    (root / "clips.csv").write_text("path\n/work/results/runs/run/clips/clip.mp4\n")
    report = collect_vision_result(root, **args)
    assert "clips/clip.mp4" in report["file_sha256"]
    assert "CODEC_UNKNOWN" in report["clip_payload_validation"]
    (root / "clips.csv").write_text("path\n/work/results/runs/run/clips/../../secret\n")
    with pytest.raises(ValueError, match="CLIP_PATH"):
        collect_vision_result(root, **args)


def test_source_schema_extraction_never_executes_and_requires_exact_hash(tmp_path):
    p = tmp_path / "src/pipeline.py"
    p.parent.mkdir()
    p.write_text("raise RuntimeError('never execute')\nEVENT_FIELDS=['id']\nCLIP_FIELDS=['path']\n")
    assert vision_output_columns(tmp_path, hashlib.sha256(p.read_bytes()).hexdigest())[
        "events.csv"
    ] == ("id",)
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        vision_output_columns(tmp_path, "f" * 64)
