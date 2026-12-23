"""Bounded native Agent output validation and storage planning; never execute Agent code."""

import ast
import csv
import hashlib
import io
import json
import os
from pathlib import Path

from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular


def collect_image_file_result(run_root: Path, input_root: Path, contract) -> dict:
    """Verify one source image and native JSON. Process/inference proof stays separate."""
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.vision_input import ImageFileResultContract
    from adaptive_agent_harness.data.local import strict_json, validate_record

    contract = ImageFileResultContract.model_validate(contract)
    image, _ = read_regular(
        input_root, contract.input_filename, contract.input_bytes, reject_hardlinks=True
    )
    if (
        len(image) != contract.input_bytes
        or hashlib.sha256(image).hexdigest() != contract.input_sha256
    ):
        raise ValueError("IMAGE_INPUT_CHANGED")
    raw, _ = read_regular(
        run_root, contract.output_file, contract.maximum_result_bytes, reject_hardlinks=True
    )
    document = validate_record(strict_json(raw.decode()), contract.document_schema, csv_input=False)
    rows = document[contract.records_field]
    if len(rows) != 1:
        raise ValueError("IMAGE_EXACTLY_ONE_RESULT_REQUIRED")
    row = validate_record(rows[0], contract.record_schema, csv_input=False)
    if row[contract.filename_field] != contract.input_filename:
        raise ValueError("IMAGE_RESULT_FILENAME_MISMATCH")
    for name, schema in contract.array_schemas.items():
        for item in row[name]:
            validate_record(item, schema, csv_input=False)
    latency = {name: row[name] for name in contract.latency_fields}
    if any(value < 0 for value in latency.values()):
        raise ValueError("IMAGE_RESULT_LATENCY_INVALID")
    expected = dict(contract.required_values)
    for name, pointer in contract.model_sha256_pointers.items():
        if pointer in expected and expected[pointer] != contract.binding.model_files[name]:
            raise ValueError("IMAGE_OUTPUT_POINTER_CONFLICT")
        expected[pointer] = contract.binding.model_files[name]
    for pointer, wanted in expected.items():
        value = document
        for part in pointer.split("/")[1:]:
            if not isinstance(value, dict) or part not in value:
                raise ValueError("IMAGE_OUTPUT_POINTER_MISSING")
            value = value[part]
        if value != wanted:
            raise ValueError("IMAGE_OUTPUT_VALUE_MISMATCH")
    return {
        "status": "OUTPUT_SCHEMA_VALIDATED_NOT_EXECUTION_PROOF",
        "contract_sha256": content_hash(contract.model_dump(mode="json")),
        "input_sha256": contract.input_sha256,
        "result_sha256": hashlib.sha256(raw).hexdigest(),
        "result_bytes": len(raw),
        "records": 1,
        "reported_latency_ms": latency,
        "latency_scope": "AGENT_REPORTED_NOT_HOST_E2E",
        "cpu_inference_verified": False,
        "live_verified": False,
        "host_latency_ms": None,
        "peak_rss_bytes": None,
    }


def collect_camera_file_result(run_root: Path, contract, *, captured_frames: list[dict]) -> dict:
    """Validate an explicitly bound JSON FILE_CLI against independently captured pixels.

    Schema success is not inference proof. The host still checks original source,
    model/payload pins, owned process execution, Audit, SQLite and Cleanup.
    """
    from itertools import product

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.vision_input import CameraFileAgent
    from adaptive_agent_harness.data.local import strict_json, validate_record

    contract = CameraFileAgent.model_validate(contract)
    if len(captured_frames) != 120:
        raise ValueError("CAMERA_AGENT_CAPTURE_COUNT")
    raw, _ = read_regular(
        run_root, contract.output_file, contract.maximum_result_bytes, reject_hardlinks=True
    )
    document = validate_record(strict_json(raw.decode()), contract.document_schema, csv_input=False)
    rows = document[contract.records_field]
    identities = contract.expected_identities or ((),)
    expected = set(product(contract.sample_indices, identities))
    if len(rows) != len(expected):
        raise ValueError("CAMERA_AGENT_RESULT_RECORD_COUNT")
    seen = set()
    latency = []
    for row in rows:
        row = validate_record(row, contract.record_schema, csv_input=False)
        for field, schema in contract.record_array_schemas.items():
            for item in row[field]:
                validate_record(item, schema, csv_input=False)
        index = row[contract.frame_index_field]
        if type(index) is not int or index not in contract.sample_indices:
            raise ValueError("CAMERA_AGENT_RESULT_FRAME_INDEX")
        key = (index, tuple(row[name] for name in contract.identity_fields))
        if key not in expected or key in seen:
            raise ValueError("CAMERA_AGENT_RESULT_IDENTITY")
        seen.add(key)
        if row[contract.frame_sha256_field] != captured_frames[index]["sha256"]:
            raise ValueError("CAMERA_AGENT_RESULT_INPUT_HASH")
        if contract.latency_ms_field is not None:
            if row[contract.latency_ms_field] < 0:
                raise ValueError("CAMERA_AGENT_RESULT_LATENCY")
            latency.append(
                {
                    "frame": index,
                    "identity": list(key[1]),
                    "wall_ms": row[contract.latency_ms_field],
                }
            )
    if seen != expected:
        raise ValueError("CAMERA_AGENT_RESULT_COVERAGE")
    for name, pointer in contract.model_sha256_pointers.items():
        value = document
        for part in pointer.split("/")[1:]:
            if not isinstance(value, dict) or part not in value:
                raise ValueError("CAMERA_AGENT_RESULT_MODEL_POINTER")
            value = value[part]
        if value != contract.binding.model_files[name]:
            raise ValueError("CAMERA_AGENT_RESULT_MODEL_HASH")
    return {
        "status": "OUTPUT_SCHEMA_VALIDATED_NOT_EXECUTION_PROOF",
        "contract": contract.protocol,
        "contract_sha256": content_hash(contract.model_dump(mode="json")),
        "frames_processed": len(contract.sample_indices),
        "processed_frame_indices": list(contract.sample_indices),
        "records": len(rows),
        "result_sha256": hashlib.sha256(raw).hexdigest(),
        "result_file": contract.output_file,
        "result_bytes": len(raw),
        "model_sha256": dict(contract.binding.model_files),
        "agent_execution_verified": False,
        "live_verified": False,
        "inference_fps": None,
        "inference_latency": None,
        "latency_samples": latency,
        "latency_scope": "AGENT_REPORTED_PER_RECORD_WALL_MS_NOT_HOST_E2E_OR_POOLED_BENCHMARK",
    }


def native_zone_input_plan(
    source_root: Path,
    *,
    zones_path: str,
    zones_sha256: str,
    camera_width: int,
    camera_height: int,
    policy: VisionFilePolicy,
) -> dict:
    """Respect the original Agent's saved frame-size contract without editing zones."""
    raw, _ = read_regular(source_root, zones_path, 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != zones_sha256:
        raise ValueError("VISION_ZONES_CHANGED")
    data = json.loads(raw)
    size = data.get("frame_size") if isinstance(data, dict) else None
    if not isinstance(size, list) or len(size) != 2 or data.get("schema_version") != 1:
        raise ValueError("VISION_ZONES_FRAME_SCHEMA_INVALID")
    storage = vision_storage_plan(size[0], size[1], policy)
    if (
        type(camera_width) is not int
        or type(camera_height) is not int
        or min(camera_width, camera_height) <= 0
    ):
        raise ValueError("VISION_CAMERA_DIMENSIONS_UNKNOWN")
    if camera_width * size[1] != camera_height * size[0]:
        raise ValueError("VISION_ZONE_ASPECT_REVIEW_REQUIRED")
    return {
        "zones_sha256": zones_sha256,
        "source_dimensions_declared": [camera_width, camera_height],
        "agent_file_dimensions": size,
        "transform": "RESIZE_NEAREST" if size != [camera_width, camera_height] else "IDENTITY",
        "zones_modified": False,
        "calibrated_resize_supported": False,
        "camera_info_policy": "Retain native CameraInfo separately; do not label unchanged intrinsics as resized calibration",
        "storage": storage,
        "pixel_frame_contract": "DECLARED_MATCH_NOT_PHYSICAL_ZONE_VALIDATION",
        "physical_zone_meaning": "UNKNOWN",
        "agent_quality": "UNKNOWN",
        "execution_authority": False,
    }


def vision_storage_plan(
    width: int,
    height: int,
    policy: VisionFilePolicy,
    *,
    output_reserve_bytes: int = 8 * 1024**2,
    runtime_reserve_bytes: int = 8 * 1024**2,
) -> dict:
    policy = VisionFilePolicy.model_validate_json(policy.model_dump_json())
    if (
        any(
            type(n) is not int for n in (width, height, output_reserve_bytes, runtime_reserve_bytes)
        )
        or not 1 <= width <= 8192
        or not 1 <= height <= 8192
        or min(output_reserve_bytes, runtime_reserve_bytes) < 0
    ):
        raise ValueError("VISION_STORAGE_INPUT_INVALID")
    frame_bytes = ((width * 3 + 3) // 4 * 4) * height
    # Same conservative sidecar reservation used by VisionFileInputAdapter.
    overhead = 4096 + policy.max_frames * (1024 + 24)
    total = (
        frame_bytes * policy.max_frames + overhead + output_reserve_bytes + runtime_reserve_bytes
    )
    return {
        "width": width,
        "height": height,
        "encoding": "UNCOMPRESSED_BGR24",
        "fps": policy.fps,
        "frames": policy.max_frames,
        "duration_seconds": policy.max_frames / policy.fps,
        "frame_bytes": frame_bytes,
        "header_index_sidecar_reserve_bytes": overhead,
        "output_reserve_bytes": output_reserve_bytes,
        "runtime_reserve_bytes": runtime_reserve_bytes,
        "total_reserved_bytes": total,
        "storage_limit_bytes": policy.max_storage_bytes,
        "fits": total <= policy.max_storage_bytes
        and frame_bytes <= policy.max_queue_bytes
        and width * height * 3 <= 16 * 1024**2,
        "actual_encoding_and_source_rate_verified": False,
    }


def vision_output_columns(source_root: Path, source_sha256: str) -> dict[str, tuple[str, ...]]:
    """Read pinned Python literal schemas without importing the original Agent."""
    raw, _ = read_regular(source_root, "src/pipeline.py", 4 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != source_sha256:
        raise ValueError("VISION_OUTPUT_SOURCE_CHANGED")
    result = {}
    for node in ast.parse(raw).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"EVENT_FIELDS", "CLIP_FIELDS"}:
                    columns = ast.literal_eval(node.value)
                    if (
                        not isinstance(columns, list)
                        or not 1 <= len(columns) <= 64
                        or any(not isinstance(v, str) or not v.isidentifier() for v in columns)
                        or len(set(columns)) != len(columns)
                    ):
                        raise ValueError("VISION_OUTPUT_SCHEMA_INVALID")
                    result["events.csv" if target.id == "EVENT_FIELDS" else "clips.csv"] = tuple(
                        columns
                    )
    if set(result) != {"events.csv", "clips.csv"}:
        raise ValueError("VISION_OUTPUT_SCHEMA_MISSING")
    return result


def collect_vision_result(
    run_root: Path,
    *,
    expected_video_sha256: str,
    expected_frames: int,
    columns: dict[str, tuple[str, ...]],
    max_bytes: int = 8 * 1024**2,
) -> dict:
    """Validate a known owned run directory; schema success alone is never Live proof.

    Runner receipt, original source/argv, resource enforcement and Cleanup evidence
    must be joined by the executor. This function cannot assert that an Agent ran.
    """
    no_symlink_ancestors(run_root)
    if (
        type(expected_frames) is not int
        or not 1 <= expected_frames <= 1800
        or not 1 <= max_bytes <= 16 * 1024**2
    ):
        raise ValueError("VISION_OUTPUT_LIMIT_INVALID")
    required = {"status.json", "effective_config.json", "events.csv", "clips.csv"}
    payload, hashes, total = {}, {}, 0
    names, stack, entries = [], [run_root], 0
    while stack:
        folder = stack.pop()
        if len(folder.relative_to(run_root).parts) > 8:
            raise ValueError("VISION_OUTPUT_DIRECTORY_LIMIT")
        with os.scandir(folder) as directory:
            for entry in directory:
                entries += 1
                if entries > 256:
                    raise ValueError("VISION_OUTPUT_DIRECTORY_LIMIT")
                if entry.is_dir(follow_symlinks=False):
                    no_symlink_ancestors(Path(entry.path))
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    names.append(Path(entry.path).relative_to(run_root).as_posix())
                else:
                    raise ValueError("VISION_OUTPUT_UNSAFE_ENTRY")
    if not required <= set(names):
        raise ValueError("VISION_OUTPUT_FILES_MISSING")
    for name in sorted(names):
        raw, _ = read_regular(run_root, name, max_bytes, reject_hardlinks=True)
        total += len(raw)
        if total > max_bytes:
            raise ValueError("VISION_OUTPUT_BYTE_LIMIT")
        hashes[name] = hashlib.sha256(raw).hexdigest()
        if name in required:
            payload[name] = raw
    status = json.loads(payload["status.json"])
    config = json.loads(payload["effective_config.json"])
    if not isinstance(status, dict) or not isinstance(config, dict):
        raise ValueError("VISION_OUTPUT_SCHEMA_INVALID")
    if status.get("status") != "completed" or status.get("error") is not None:
        raise ValueError("VISION_AGENT_REPORTED_FAILURE")
    for key in ("produced_frames", "processed_frames", "pending_at_stop", "analyzed_queue_drops"):
        if type(status.get(key)) is not int or status[key] < 0:
            raise ValueError("VISION_OUTPUT_COUNT_INVALID")
    if (
        status["produced_frames"] != expected_frames
        or status["processed_frames"] != expected_frames
        or status["pending_at_stop"]
        or status["analyzed_queue_drops"]
    ):
        raise ValueError("VISION_AGENT_FRAMES_INCOMPLETE")
    settings = config.get("config")
    if not isinstance(settings, dict) or settings.get("mock_detection") is not False:
        raise ValueError("VISION_AGENT_MOCK_OR_CONFIG_UNKNOWN")
    if config.get("source_sha256") != expected_video_sha256:
        raise ValueError("VISION_AGENT_VIDEO_HASH_MISMATCH")
    tables = {}
    clip_paths = []
    if set(columns) != {"events.csv", "clips.csv"}:
        raise ValueError("VISION_OUTPUT_SCHEMA_MISSING")
    for name, expected in columns.items():
        reader = csv.reader(io.StringIO(payload[name].decode("utf-8")))
        if next(reader, None) != list(expected):
            raise ValueError("VISION_OUTPUT_CSV_SCHEMA_MISMATCH")
        count = 0
        for row in reader:
            count += 1
            if count > 1800 or len(row) != len(expected):
                raise ValueError("VISION_OUTPUT_CSV_ROW_INVALID")
            if name == "clips.csv":
                clip = Path(row[list(expected).index("path")])
                base = Path("/work/results/runs") / run_root.name / "clips"
                if (
                    not clip.is_relative_to(base)
                    or ".." in clip.parts
                    or settings.get("recording_dir") != str(base)
                ):
                    raise ValueError("VISION_OUTPUT_CLIP_PATH_INVALID")
                relative = "clips/" + clip.relative_to(base).as_posix()
                if relative not in hashes or relative in clip_paths:
                    raise ValueError("VISION_OUTPUT_CLIP_MISSING_OR_DUPLICATE")
                clip_paths.append(relative)
        tables[name] = count
    return {
        "status": "OUTPUT_SCHEMA_VALIDATED_NOT_EXECUTION_PROOF",
        "file_sha256": hashes,
        "total_result_bytes": total,
        "frames_processed": status["processed_frames"],
        "queue_drops": status["analyzed_queue_drops"],
        "table_rows": tables,
        "clip_payload_validation": "BOUNDED_PATH_AND_HASH_ONLY_CODEC_UNKNOWN"
        if clip_paths
        else "NO_CLIPS_DECLARED",
        "input_video_sha256": expected_video_sha256,
        "agent_execution_verified": False,
        "live_verified": False,
        "execution_authority": False,
    }


def collect_integration_snapshot(
    run_root: Path,
    *,
    exit_code: int,
    interrupted: bool = False,
    max_bytes: int = 4 * 1024**2,
) -> dict:
    """Read the original integration JSON contract; never treat UI frames as inference.

    Controller receipt/source/model/input hashes, measured execution and Cleanup must
    be joined separately. JSON counters alone cannot verify real model inference.
    """
    if (
        type(exit_code) is not int
        or type(interrupted) is not bool
        or type(max_bytes) is not int
        or not 0 < max_bytes <= 4 * 1024**2
    ):
        raise ValueError("INTEGRATION_RESULT_LIMIT")
    raw, _ = read_regular(run_root, "result.json", max_bytes, reject_hardlinks=True)
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get("mode") != "OFFLINE_DEMO":
        raise ValueError("INTEGRATION_RESULT_MODE")
    if (
        result.get("actual_socket_creation_allowed") is not False
        or type(result.get("flight_commands_sent")) is not int
        or result["flight_commands_sent"] != 0
        or result.get("auto_track") is not False
        or result.get("auto_patrol") is not False
    ):
        raise ValueError("INTEGRATION_RESULT_OFFLINE_SAFETY")
    frames, channels = result.get("frames"), result.get("channels")
    if (
        type(frames) is not int
        or not 0 <= frames <= 10_000_000
        or not isinstance(channels, list)
        or not 1 <= len(channels) <= 16
    ):
        raise ValueError("INTEGRATION_RESULT_COUNTERS")
    counts, numbers = [], set()
    for channel in channels:
        if not isinstance(channel, dict):
            raise ValueError("INTEGRATION_RESULT_CHANNEL")
        count, number = channel.get("analysis_completed"), channel.get("number")
        if (
            type(count) is not int
            or not 0 <= count <= 10_000_000
            or type(number) is not int
            or number in numbers
        ):
            raise ValueError("INTEGRATION_RESULT_CHANNEL")
        counts.append(count)
        numbers.add(number)
    incident, automation = result.get("incident_agent"), result.get("automation")
    if not isinstance(incident, dict) or not isinstance(automation, dict):
        raise ValueError("INTEGRATION_RESULT_STATUS")
    required = {"analyzer_error", "store_error", "agent_event_errors"}
    if not required <= result.keys() or "error" not in automation:
        raise ValueError("INTEGRATION_RESULT_STATUS")
    failures = []
    for name in ("analyzer_error", "store_error", "agent_event_errors"):
        if result[name]:
            failures.append(name)
    if automation["error"]:
        failures.append("automation.error")
    if incident.get("audit_status") != "OK":
        failures.append("incident_agent.audit_status")
    if automation.get("report_status") != "OK":
        failures.append("automation.report_status")
    if interrupted:
        outcome = "INTERRUPTED"
    elif failures or exit_code != 0:
        outcome = "FAILED"
    elif not frames or any(count == 0 for count in counts):
        outcome = "PARTIAL"
    else:
        outcome = "SCHEMA_VALIDATED_NOT_LIVE_PROOF"
    return {
        "contract": "INTEGRATION_JSON_V1",
        "result_sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "outcome": outcome,
        "exit_code": exit_code,
        "ui_loop_frames": frames,
        "analysis_completed_by_channel": counts,
        "reported_errors": failures,
        "inference_fps": None,
        "inference_latency": None,
        "real_model_inference_verified": False,
        "runtime_verified": False,
        "execution_authority": False,
    }
