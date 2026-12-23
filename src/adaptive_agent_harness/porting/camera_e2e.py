"""Observed camera selection and DATA_FIT boundaries over the existing adapters."""

import re

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
from adaptive_agent_harness.porting.sensors import SensorAdapter


def camera_topics(graph: list[dict], *, instance: str) -> dict:
    """Select exactly one observed Image/CameraInfo pair, never infer from SDF."""
    if len(graph) > 256 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", instance):
        raise ValueError("CAMERA_GRAPH_BOUNDARY")
    by_parent = {}
    for row in graph:
        topic = row["topic"]
        if not re.fullmatch(r"/[A-Za-z_][A-Za-z0-9_/]{0,1023}", topic):
            raise ValueError("CAMERA_TOPIC_IDENTIFIER")
        if not row.get("publishers") or f"/model/{instance}/" not in topic:
            continue
        types = {p["type"] for p in row["publishers"]}
        if len(types) != 1:
            raise ValueError("CAMERA_TOPIC_AMBIGUOUS_TYPE")
        kind = next(iter(types))
        if kind not in {"gz.msgs.Image", "gz.msgs.CameraInfo"}:
            continue
        group = by_parent.setdefault(topic.rsplit("/", 1)[0], {})
        if kind in group:
            raise ValueError("CAMERA_DUPLICATE_STREAM")
        group[kind] = row
    pairs = [
        pair for pair in by_parent.values() if set(pair) == {"gz.msgs.Image", "gz.msgs.CameraInfo"}
    ]
    if len(pairs) != 1:
        raise ValueError("CAMERA_OBSERVED_PAIR_MISSING_OR_AMBIGUOUS")
    pair = pairs[0]
    return {
        "image": pair["gz.msgs.Image"],
        "camera_info": pair["gz.msgs.CameraInfo"],
        "evidence_scope": "GAZEBO_GRAPH_OBSERVED_NOT_MESSAGE_RECEIPT",
    }


def bridge_command(pair: dict) -> list[str]:
    argv = ["/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge"]
    mappings = []
    for key, ros_type, gz_type, target in (
        ("image", "Image", "Image", "/aah/camera/image"),
        ("camera_info", "CameraInfo", "CameraInfo", "/aah/camera/camera_info"),
    ):
        row = pair[key]
        topic = row["topic"]
        if (
            not re.fullmatch(r"/[A-Za-z_][A-Za-z0-9_/]{0,1023}", topic)
            or not row.get("publishers")
            or {p["type"] for p in row["publishers"]} != {"gz.msgs." + gz_type}
        ):
            raise ValueError("CAMERA_BRIDGE_REQUIRES_OBSERVED_TYPES")
        argv.append(f"{topic}@sensor_msgs/msg/{ros_type}[gz.msgs.{gz_type}")
        mappings += ["-r", topic + ":=" + target]
    return argv + ["--ros-args", *mappings]


def observed_contract(observed: dict, *, run_id: str) -> tuple[SensorRequirement, SensorProvision]:
    """Bind actual ROS header/schema/QoS, preserving measured vs normalized rates."""
    if (
        observed.get("received", 0) < 10
        or not observed.get("publishers")
        or not observed.get("subscribers")
    ):
        raise ValueError("CAMERA_ROS_ENDPOINT_OR_RECEIPT_MISSING")
    for rows in (observed["publishers"], observed["subscribers"]):
        if any(r.get("message_type") != "sensor_msgs/msg/Image" for r in rows):
            raise ValueError("CAMERA_ROS_TYPE_MISMATCH")
    if len({(p["reliability"], p["durability"]) for p in observed["publishers"]}) != 1:
        raise ValueError("CAMERA_MIXED_PUBLISHER_QOS")
    stamps = observed["stamps_ns"]
    if len(stamps) < 10 or any(b <= a for a, b in zip(stamps, stamps[1:], strict=False)):
        raise ValueError("CAMERA_TIMESTAMP_NOT_MONOTONIC")
    rate = (len(stamps) - 1) * 1e9 / (stamps[-1] - stamps[0])
    # Protobuf integer nanosecond quantization only; never round29.9FPS up to30.
    rate = 30.0 if abs(rate - 30.0) <= 1e-6 else rate
    frame = observed["frame_id"]
    if not frame:
        raise ValueError("CAMERA_FRAME_ID_UNKNOWN")

    def fact(value, label="ACTUAL_ROS2_IMAGE_OBSERVATION"):
        return known(value, label)

    common = dict(
        kind="IMAGE",
        transport=fact("ROS2_READ_ONLY"),
        message_type=fact("sensor_msgs/msg/Image"),
        topic=fact("/aah/camera/image"),
        frame_id=fact(frame),
        timestamp_source=fact("ROS_HEADER"),
        synchronized=fact(False, "CROSS_STREAM_SYNCHRONIZATION_NOT_REQUIRED"),
        reliability=fact("BEST_EFFORT"),
        durability=fact("VOLATILE"),
    )
    req = SensorRequirement(
        name="camera-agent-file-input",
        required=True,
        allow_resize=True,
        allow_throttle=True,
        encoding=fact("bgr8", "AGENT_FILE_CONTRACT"),
        width=fact(384),
        height=fact(288),
        rate_hz=fact(30.0),
        **common,
    )
    offered = dict(common)
    offered.update(
        reliability=fact(observed["publishers"][0]["reliability"]),
        durability=fact(observed["publishers"][0]["durability"]),
    )
    provision = SensorProvision(
        name="received-camera-image",
        available=fact(True),
        observation_run_id=run_id,
        encoding=fact(observed["encoding"]),
        width=fact(observed["width"]),
        height=fact(observed["height"]),
        rate_hz=fact(rate, "ROS_HEADER_INTERVAL_RATE_NOT_WALL_RATE"),
        **offered,
    )
    SensorAdapter(
        req, provision
    )  # Existing Data Compatibility Engine blocks UNKNOWN/incompatible contracts.
    return req, provision


def camera_acceptance(value: dict, *, file_agent=None) -> dict:
    """Independent received/processed stages; no earlier success fills a later stage."""
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.vision_input import CameraFileAgent

    profile = CameraFileAgent.model_validate(file_agent) if file_agent is not None else None
    input_verified = value.get("processed_frames") == 120
    if profile:
        input_verified = (
            value.get("processed_frames") == len(profile.sample_indices)
            and value.get("processed_frame_indices") == list(profile.sample_indices)
            and value.get("file_agent_sha256") == content_hash(profile.model_dump(mode="json"))
        )
    elif value.get("file_agent_sha256") is not None:
        input_verified = False
    result = {
        "CAMERA_SENSOR_DISCOVERED": bool((value.get("selected_topics") or {}).get("image")),
        "GAZEBO_IMAGE_RECEIVED": value.get("gz_image_received", 0) > 0
        and value.get("gz_camera_info_received", 0) > 0,
        "ROS2_IMAGE_RECEIVED": value.get("ros_image_received", 0) > 0
        and value.get("ros_camera_info_received", 0) > 0,
        "ADAPTER_OUTPUT_VERIFIED": value.get("avi_frames") == 120
        and value.get("decoder_verified") is True,
        "REAL_AGENT_INPUT_VERIFIED": input_verified and value.get("agent_exit_code") == 0,
        "REAL_AGENT_OUTPUT_VERIFIED": value.get("output_schema_verified") is True
        and value.get("mock_detection") is False,
    }
    result["CAMERA_AGENT_E2E_VERIFIED"] = all(result.values()) and all(
        value.get(k) is True
        for k in (
            "gz_ros_payload_correlated",
            "timestamps_preserved",
            "publishers_subscribers_verified",
            "receipt_audit_sqlite_restored",
            "owned_cleanup_verified",
        )
    )
    return result


def validate_camera_journal(records: list[dict], *, file_agent=None) -> dict:
    """Semantic host check; still requires Audit/SQLite/owned-cleanup completion."""
    rows = [r for r in records if r.get("stage") == "camera-supervisor"]
    if len(rows) != 1:
        raise ValueError("CAMERA_SUPERVISOR_EVIDENCE_MISSING")
    supervisor = rows[0]["result"]
    if (
        supervisor.get("first_failure")
        or not supervisor.get("cleanup")
        or not all(r["clean"] for r in supervisor["cleanup"])
    ):
        raise ValueError("CAMERA_SUPERVISOR_OR_CLEANUP_FAILED")
    camera = supervisor["telemetry"]["camera"]
    if not camera.get("bridge_cleanup") or not all(r["clean"] for r in camera["bridge_cleanup"]):
        raise ValueError("CAMERA_BRIDGE_CLEANUP_FAILED")
    stamps = {r["stamp_ns"] for r in camera["ros_image_samples"]}
    preserved = all(r["stamp_ns"] in stamps for r in camera["adapter"]["frames"])
    correlated = any(
        all(g.get(k) == r.get(k) for k in ("stamp_ns", "sha256", "width", "height"))
        for g in camera.get("gz_samples", [])
        for r in camera["ros_image_samples"]
    )
    endpoints_verified = all(
        camera.get(key) and all(p.get("message_type") == expected for p in camera[key])
        for key, expected in (
            ("publishers", "sensor_msgs/msg/Image"),
            ("subscribers", "sensor_msgs/msg/Image"),
            ("CameraInfo_publishers", "sensor_msgs/msg/CameraInfo"),
            ("CameraInfo_subscribers", "sensor_msgs/msg/CameraInfo"),
        )
    )
    evidence = {
        **camera,
        "gz_ros_payload_correlated": correlated and camera.get("gz_ros_payload_correlated") is True,
        "avi_frames": len(camera["adapter"]["frames"]),
        "decoder_verified": camera["decoder"]["all_adapted_frame_hashes_match"],
        "processed_frames": camera["output"]["frames_processed"],
        "processed_frame_indices": camera["output"].get("processed_frame_indices"),
        "file_agent_sha256": camera.get("file_agent_sha256"),
        "output_schema_verified": camera["output"]["status"]
        == "OUTPUT_SCHEMA_VALIDATED_NOT_EXECUTION_PROOF",
        "mock_detection": False,
        "timestamps_preserved": preserved,
        "publishers_subscribers_verified": endpoints_verified,
        "receipt_audit_sqlite_restored": False,
        "owned_cleanup_verified": False,
    }
    if file_agent is not None and camera["output"].get("contract_sha256") != camera.get(
        "file_agent_sha256"
    ):
        raise ValueError("CAMERA_AGENT_RESULT_CONTRACT_CHANGED")
    verdicts = camera_acceptance(evidence, file_agent=file_agent)
    if (
        not all(value for key, value in verdicts.items() if key != "CAMERA_AGENT_E2E_VERIFIED")
        or not preserved
        or not evidence["publishers_subscribers_verified"]
        or not evidence["gz_ros_payload_correlated"]
    ):
        raise ValueError("CAMERA_STAGE_EVIDENCE_INCOMPLETE")
    return {
        "camera": camera,
        "evidence": evidence,
        "stage_verdicts": verdicts,
        "final_acceptance_pending": True,
    }


def camera_protection_failure(records: list[dict]) -> str | None:
    """A reader crash must not hide a protection failure behind generic exit1."""
    import json

    rows = [r["result"] for r in records if r.get("stage") == "camera-supervisor"]
    for row in rows:
        if not row.get("cleanup") or not all(r.get("clean") for r in row["cleanup"]):
            return "CLEANUP_CAMERA_PROCESS_TREE"
    text = json.dumps(records)
    for token, classification in (
        ("HOST_OOM_COUNTER_CHANGED", "OOM"),
        ("SIMULATION_PRESSURE_EXCEEDED", "RESOURCE"),
        ("HOST_MEMORY_CRITICAL", "RESOURCE"),
        ("HOST_MEMORY_LOW_SUSTAINED", "RESOURCE"),
        ("VISION_TOTAL_STORAGE_LIMIT", "RESOURCE"),
        ("CAMERA_OUTPUT_BUDGET", "RESOURCE"),
        ("HOST_SWAP_GROWTH", "RESOURCE"),
        ("HOST_OBSERVATION_GAP", "RESOURCE"),
        ("INVALID_PRESSURE_SAMPLE", "RESOURCE"),
        ("SIMULATION_OBSERVER_IDENTITY_CHANGED", "INTEGRITY"),
        ("CAMERA_CLEANUP_FAILED", "CLEANUP"),
        ("VISION_AGENT_CLEANUP_FAILED", "CLEANUP"),
        ("VISION_GUEST_FILE_CHANGED", "INTEGRITY"),
        ("VISION_AGENT_SOURCE_CHANGED", "INTEGRITY"),
        ("VISION_ZONES_CHANGED", "INTEGRITY"),
        ("VISION_WORK_SYMLINK", "INTEGRITY"),
        ("VISION_WORK_HARDLINK", "INTEGRITY"),
        ("VISION_MOUNT_POLICY", "INTEGRITY"),
        ("VISION_NATIVE_EXECUTION_BOUNDARY", "INTEGRITY"),
        ("CAMERA_KERNEL_RESOURCE_LIMIT", "RESOURCE"),
        ("CAMERA_UID_SAFE_PATH", "INTEGRITY"),
        ("CAMERA_PX4_TMPFS_CONTRACT_MISMATCH", "INTEGRITY"),
    ):
        if token in text:
            return classification + ":" + token
    return None


def camera_rate_measurements(rows: list[dict]) -> dict:
    """Use each stream's own interval; header/wall ratios are not world-clock RTF."""
    result = {
        "samples": len(rows),
        "header_fps": None,
        "callback_wall_fps": None,
        "header_to_wall_progress_ratio": None,
        "header_interval_ns": [],
        "timestamp_reversals": 0,
        "duplicate_timestamps": 0,
    }
    if len(rows) < 2:
        return result
    stamps = [r["stamp_ns"] for r in rows]
    deltas = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    result.update(
        header_interval_ns=deltas,
        timestamp_reversals=sum(d < 0 for d in deltas),
        duplicate_timestamps=sum(d == 0 for d in deltas),
    )
    if any(d <= 0 for d in deltas):
        return result
    result["header_fps"] = (len(rows) - 1) * 1e9 / (stamps[-1] - stamps[0])
    wall = [r.get("callback_enter_ns", r.get("receive_ns")) for r in rows]
    if all(type(v) is int for v in wall) and all(
        b > a for a, b in zip(wall, wall[1:], strict=False)
    ):
        result["callback_wall_fps"] = (len(rows) - 1) * 1e9 / (wall[-1] - wall[0])
        result["header_to_wall_progress_ratio"] = (stamps[-1] - stamps[0]) / (wall[-1] - wall[0])
    return result


def camera_frame_correspondence(native: list[dict], ros: list[dict]) -> dict:
    """Count only the common header-time window; never infer a DDS drop counter."""
    if not native or not ros:
        return {
            "common_window_ns": None,
            "matched": 0,
            "unmatched_native": None,
            "transport_drop_count": None,
        }
    start = max(native[0]["stamp_ns"], ros[0]["stamp_ns"])
    end = min(native[-1]["stamp_ns"], ros[-1]["stamp_ns"])
    if start > end:
        return {
            "common_window_ns": None,
            "matched": 0,
            "unmatched_native": None,
            "transport_drop_count": None,
        }

    def identity(row):
        return tuple(row[k] for k in ("stamp_ns", "sha256", "width", "height"))

    n = {identity(r) for r in native if start <= r["stamp_ns"] <= end}
    r = {identity(r) for r in ros if start <= r["stamp_ns"] <= end}
    return {
        "common_window_ns": [start, end],
        "native_unique_frames": len(n),
        "ros_unique_frames": len(r),
        "matched": len(n & r),
        "unmatched_native": len(n - r),
        "unmatched_ros": len(r - n),
        "transport_drop_count": None,
    }
