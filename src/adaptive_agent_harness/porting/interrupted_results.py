"""Bounded interrupted output inventory, never a replacement for full E2E acceptance."""

import csv
import hashlib
import io
import json
import os
from pathlib import Path

from adaptive_agent_harness.contracts.scheduler_lifecycle import PartialResultRequest
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.vision_results import collect_vision_result


def reject_json_constant(value):
    raise ValueError("Non-finite JSON constant:" + value)


def partial_inventory(root: Path) -> dict[str, dict]:
    no_symlink_ancestors(root)
    if not root.exists():
        return {}
    pending, files, total = [root], {}, 0
    while pending:
        directory = pending.pop()
        if len(directory.relative_to(root).parts) > 8:
            raise ValueError("INTEGRITY_PARTIAL_PATH_DEPTH")
        for entry in os.scandir(directory):
            path = Path(entry.path)
            if entry.is_symlink():
                raise ValueError("INTEGRITY_PARTIAL_SYMLINK")
            if entry.is_dir(follow_symlinks=False):
                pending.append(path)
            else:
                name = path.relative_to(root).as_posix()
                raw, _ = read_regular(root, name, 8 * 1024**2, reject_hardlinks=True)
                total += len(raw)
                if total > 8 * 1024**2 or len(files) >= 256:
                    raise ValueError("RESOURCE_PARTIAL_OUTPUT_LIMIT")
                files[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    return files


def collect_interrupted_result(
    root: Path,
    *,
    exit_code: int,
    processed_frames: int | None,
    input_sha256: str,
    columns: dict,
    expected_frames=120,
) -> dict:
    PartialResultRequest(
        exit_code=exit_code,
        processed_frames=processed_frames,
        expected_frames=expected_frames,
        input_sha256=input_sha256,
    )
    files = partial_inventory(root)
    malformed, full_valid = [], False
    for name in files:
        if name.endswith(".json"):
            try:
                value = json.loads((root / name).read_bytes(), parse_constant=reject_json_constant)
                if Path(name).name in {"status.json", "effective_config.json"} and not isinstance(
                    value, dict
                ):
                    malformed.append(name)
            except (ValueError, UnicodeError):
                malformed.append(name)
        if Path(name).name in columns:
            try:
                rows = list(csv.reader(io.StringIO((root / name).read_text()), strict=True))
                header = columns[Path(name).name]
                if (
                    not rows
                    or tuple(rows[0]) != tuple(header)
                    or any(len(row) != len(header) for row in rows[1:])
                ):
                    malformed.append(name)
            except (ValueError, UnicodeError, csv.Error):
                malformed.append(name)
    run_dirs = sorted((root / "runs").iterdir()) if (root / "runs").is_dir() else []
    if exit_code == 0 and len(run_dirs) == 1 and not malformed:
        try:
            validated = collect_vision_result(
                run_dirs[0],
                expected_video_sha256=input_sha256,
                expected_frames=expected_frames,
                columns=columns,
            )
            full_valid = (
                processed_frames is None or processed_frames == validated["frames_processed"]
            )
        except ValueError:
            pass
    classification = (
        "INVALID"
        if malformed
        else "COMPLETED"
        if full_valid
        else "INTERRUPTED"
        if exit_code == -15
        else "PARTIAL"
    )
    return {
        "classification": classification,
        "payload_classification": "INVALID"
        if malformed
        else "COMPLETED"
        if full_valid
        else "PARTIAL",
        "exit_code": exit_code,
        "processed_frames": processed_frames,
        "processed_frames_source": "LIVE_AGENT_STACK"
        if processed_frames is not None
        else "UNKNOWN",
        "input_sha256": input_sha256,
        "expected_full_frames": expected_frames,
        "completed_result_accepted": full_valid,
        "full_schema_valid": full_valid,
        "malformed_members": malformed,
        "files": files,
        "total_bytes": sum(r["bytes"] for r in files.values()),
        "stop_reason": "SIGTERM" if exit_code == -15 else None,
        "execution_verified": False,
        "verification_scope": "SCHEMA_AND_ARTIFACT_CLASSIFICATION_ONLY",
    }


def verify_interrupted_result(root: Path, report: dict, *, columns: dict) -> dict:
    observed = collect_interrupted_result(
        root,
        exit_code=report["exit_code"],
        processed_frames=report["processed_frames"],
        input_sha256=report["input_sha256"],
        columns=columns,
        expected_frames=report["expected_full_frames"],
    )
    if observed != report:
        raise ValueError("INTEGRITY_PARTIAL_RESULT_CHANGED")
    return observed
