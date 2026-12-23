"""Read-only original-Agent frame-loop observations; never run on import."""

import ast
import hashlib
import json
import os
import runpy
import signal
import sys
import time
from pathlib import Path
from types import FrameType

from adaptive_agent_harness.contracts.scheduler_lifecycle import FrameProgress


def loop_bounds(source: bytes) -> tuple[int, int]:
    tree = ast.parse(source)
    functions = [
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_pipeline"
    ]
    loops = (
        [
            n
            for n in ast.walk(functions[0])
            if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and n.target.id == "packet"
        ]
        if len(functions) == 1
        else []
    )
    if len(loops) != 1:
        raise ValueError("MID_PROCESSING_SOURCE_LOOP_CHANGED")
    return loops[0].lineno, loops[0].body[-1].end_lineno


def frame_observation(
    frame: FrameType | None,
    *,
    pipeline: str,
    code_sha256: str,
    bounds: tuple[int, int],
    pid: int,
    start_ticks: int,
) -> dict | None:
    while frame is not None:
        if frame.f_code.co_filename == pipeline and frame.f_code.co_name == "run_pipeline":
            count = frame.f_locals.get("processed_frames")
            packet = frame.f_locals.get("packet") or {}
            backend = frame.f_locals.get("backend")
            return {
                "pid": pid,
                "start_ticks": start_ticks,
                "monotonic": time.monotonic(),
                "processed_frames": count if type(count) is int else None,
                "frame_index": packet.get("frame_index"),
                "line": frame.f_lineno,
                "in_frame_loop": bounds[0] <= frame.f_lineno <= bounds[1],
                "real_backend": type(backend).__name__ == "RealBackend",
                "source_sha256": code_sha256,
                "phase_scope": "ACTIVE_SOURCE_FRAME_LOOP_NOT_NATIVE_APPLY_INSTRUCTION",
            }
        frame = frame.f_back
    return None


def emit(kind: str, observation: dict | None) -> None:
    value = {"aah_mid_observer": kind, "observation": observation}
    raw = (json.dumps(value, allow_nan=False) + "\n").encode()
    if len(raw) > 4096 or os.write(1, raw) != len(raw):
        raise RuntimeError("MID_PROCESSING_OBSERVER_WRITE_FAILED")


def observed_main(plan_path: Path) -> None:
    plan = json.loads(plan_path.read_bytes())
    settings = plan["mid_processing"]
    original = settings["original_argv"]
    pipeline = "/opt/agent/src/pipeline.py"
    source = Path(pipeline).read_bytes()
    if hashlib.sha256(source).hexdigest() != settings["pipeline_sha256"]:
        raise ValueError("INTEGRITY_MID_PROCESSING_PIPELINE_CHANGED")
    bounds = loop_bounds(source)
    if list(bounds) != settings["source_loop_bounds"]:
        raise ValueError("INTEGRITY_MID_SOURCE_LOOP_BOUNDS_CHANGED")
    from adaptive_agent_harness.runtime.scheduler_lifecycle import process_identity

    identity = process_identity(os.getpid())
    last_count = 0

    def observe(frame):
        return frame_observation(
            frame,
            pipeline=pipeline,
            code_sha256=settings["pipeline_sha256"],
            bounds=bounds,
            pid=os.getpid(),
            start_ticks=identity["start_ticks"],
        )

    def trace(frame, event, _arg):
        nonlocal last_count
        if frame.f_code.co_filename != pipeline or frame.f_code.co_name != "run_pipeline":
            return None
        if event == "line":
            value = observe(frame)
            count = value["processed_frames"]
            if (
                value["in_frame_loop"]
                and value["real_backend"]
                and count is not None
                and count > last_count
            ):
                last_count = count
                emit("progress", value)
        return trace

    def terminate(signum, frame):
        value = observe(frame)
        emit("signal", {"signal": signum, "processing": value})
        # Record the actual interrupted stack, then retain kernel SIGTERM exit -15.
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)

    sys.argv = original[2:]
    signal.signal(signal.SIGTERM, terminate)
    sys.settrace(trace)
    try:
        runpy.run_path(original[2], run_name="__main__")
    finally:
        sys.settrace(None)


def read_observations(log: Path) -> list[dict]:
    with log.open("rb") as source:
        data = source.read(2 * 1024**2 + 1)
    if len(data) > 2 * 1024**2:
        raise ValueError("RESOURCE_MID_OBSERVER_LOG_LIMIT")
    rows = []
    # A concurrent read can end in a write's unfinished tail; never accept that as evidence.
    for raw in data.split(b"\n")[:-1]:
        line = raw.decode(errors="replace")
        if line.startswith('{"aah_mid_observer":'):
            rows.append(json.loads(line))
    return rows


def validate_mid_extension(records: list[dict], proof: dict) -> dict:
    selected = {}
    for stage in ("scheduler-processing-progress", "scheduler-processing-signal"):
        rows = [r for r in records if r.get("stage") == stage]
        if len(rows) != 1 or rows[0].get("status") != "PASS":
            raise ValueError("MID_PROCESSING_EVIDENCE_MISSING:" + stage)
        value = rows[0]["result"]
        if (
            hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()
            != rows[0]["output_sha256"]
        ):
            raise ValueError("INTEGRITY_MID_PROCESSING_STAGE_CHANGED")
        selected[stage] = value
    progress = selected["scheduler-processing-progress"]
    observed = selected["scheduler-processing-signal"]
    active = observed["processing"]
    if not active or observed["signal"] != 15:
        raise ValueError("MID_PROCESSING_STOP_OUTSIDE_FRAME_LOOP")
    for item in (progress, active):
        FrameProgress.model_validate(item)
        if not (
            item["in_frame_loop"] is True
            and item["real_backend"] is True
            and type(item["processed_frames"]) is int
            and 2 <= item["processed_frames"] < 120
            and item["pid"] == proof["agent"]["pid"]
            and item["start_ticks"] == proof["delivery"]["start_ticks"]
        ):
            raise ValueError("MID_PROCESSING_PROGRESS_NOT_VERIFIED")
    if not (
        progress["source_sha256"] == active["source_sha256"]
        and progress["monotonic"]
        <= proof["delivery"]["signal_requested_monotonic"]
        <= active["monotonic"]
        <= proof["agent"]["monotonic"]
        and progress["processed_frames"]
        <= active["processed_frames"]
        == proof["agent"]["processing_frames_before_stop"]
    ):
        raise ValueError("MID_PROCESSING_PROGRESS_IDENTITY_OR_ORDER")
    return dict(proof, mid_processing_verified=True, processing=active, readiness_progress=progress)
