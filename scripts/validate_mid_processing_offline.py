"""Owned inert frame-loop/SIGTERM/partial-SQLite fixture, never MOG2 or Docker."""

import argparse
import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.user_incubation import IncubationProject
from adaptive_agent_harness.orchestration.scheduler_lifecycle import (
    ScheduledStopTrial,
    restore_stop_checkpoints,
)
from adaptive_agent_harness.porting.interrupted_results import (
    collect_interrupted_result,
    verify_interrupted_result,
)
from adaptive_agent_harness.porting.vision_standalone_review import digest, save_once
from adaptive_agent_harness.runtime.child_measurement import MeasuredChild
from adaptive_agent_harness.runtime.mid_processing import loop_bounds
from adaptive_agent_harness.runtime.scheduler_lifecycle import (
    process_identity,
    validate_stop_evidence,
)


def record(stage, result):
    return {
        "stage": stage,
        "result": result,
        "status": "PASS",
        "output_sha256": hashlib.sha256(
            json.dumps(result, sort_keys=True, allow_nan=False).encode()
        ).hexdigest(),
    }


def restore(root):
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    with SQLiteHarnessStateStore(root / "fixture.sqlite", read_only=True) as store:
        state = store.load()
    for name, sha in state.artifacts.items():
        if digest((root / name).read_bytes()) != sha:
            raise ValueError("INERT_MID_ARTIFACT_CHANGED")
    records = json.loads((root / "records.json").read_bytes())
    validate_stop_evidence(records)
    stopped = json.loads((root / "scheduler.json").read_bytes())
    restored = restore_stop_checkpoints(stopped)
    partial = json.loads((root / "partial.json").read_bytes())
    verify_interrupted_result(root / "results", partial, columns={})
    return dict(
        restored,
        scope="INERT_FRAME_FIXTURE_NOT_MOG2_NOT_CONTAINER",
        partial=partial["classification"],
    )


def run(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    source = """class RealBackend: pass
def run_pipeline():
    backend=RealBackend()
    processed_frames=0
    for packet in ({"frame_index":0},{"frame_index":1}):
        processed_frames+=1
        if processed_frames==2:
            os.read(0,1)
"""
    path = root / "inert_pipeline.py"
    path.write_text(source)
    assert loop_bounds(source.encode())
    child_source = """import json,os,signal,sys,hashlib
from pathlib import Path
from adaptive_agent_harness.runtime.mid_processing import frame_observation,loop_bounds,emit
from adaptive_agent_harness.runtime.scheduler_lifecycle import process_identity
path=Path(sys.argv[1]);raw=path.read_bytes();bounds=loop_bounds(raw)
identity=process_identity(os.getpid());sent=False
def observe(frame):
    return frame_observation(frame,pipeline=str(path),code_sha256=hashlib.sha256(raw).hexdigest(),bounds=bounds,pid=os.getpid(),start_ticks=identity['start_ticks'])
def trace(frame,event,arg):
    global sent
    if frame.f_code.co_filename!=str(path) or frame.f_code.co_name!='run_pipeline': return None
    value=observe(frame)
    if event=='line' and value['processed_frames']==2 and not sent:
        sent=True;emit('progress',value)
    return trace
def stop(signum,frame):
    emit('signal',{'signal':signum,'processing':observe(frame)})
    signal.signal(signal.SIGTERM,signal.SIG_DFL);os.kill(os.getpid(),signum)
signal.signal(signal.SIGTERM,stop);sys.settrace(trace)
namespace={'os':os};exec(compile(raw,str(path),'exec'),namespace);namespace['run_pipeline']()
"""
    script = root / "inert_child.py"
    script.write_text(child_source)
    results = root / "results/runs/inert"
    results.mkdir(parents=True)
    (results / "effective_config.json").write_text('{"inert_fixture":true}')
    child = None
    rows = []
    started = None
    delivery = None

    def start():
        nonlocal child, started
        child = MeasuredChild(
            [sys.executable, "-B", str(script), str(path)],
            cwd=Path.cwd(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        if not select.select([child._process.stdout], [], [], 5)[0]:
            raise TimeoutError("INERT_MID_READINESS_TIMEOUT")
        value = json.loads(child._process.stdout.readline())["observation"]
        identity = process_identity(child.pid)
        started = {k: v for k, v in identity.items() if k != "cmdline"}
        started["monotonic"] = time.monotonic()
        rows.append(
            record(
                "scheduler-agent-started",
                {k: started[k] for k in ["pid", "state", "monotonic", "start_ticks"]},
            )
        )
        rows.append(record("scheduler-processing-progress", value))

    def stop():
        nonlocal delivery
        identity = process_identity(child.pid)
        assert child.poll() is None
        requested = time.monotonic()
        os.killpg(child.pid, signal.SIGTERM)
        delivery = {k: v for k, v in identity.items() if k != "cmdline"}
        delivery.update(
            signal=15,
            syscall_succeeded=True,
            monotonic=time.monotonic(),
            signal_requested_monotonic=requested,
        )
        if child.wait(timeout=3) != -15:
            raise ValueError("INERT_MID_EXIT_NOT_SIGTERM")
        observed = json.loads(child._process.stdout.read())["observation"]
        try:
            os.killpg(child.pid, 0)
            group_empty = False
        except ProcessLookupError:
            group_empty = True
        end = {
            "pid": child.pid,
            "exit_code": -15,
            "monotonic": time.monotonic(),
            "process_group_empty": group_empty,
            "wait4": child.measurement,
            "processing_frames_before_stop": observed["processing"]["processed_frames"],
            "scope": "ORIGINAL_AGENT_ACTIVE_FRAME_LOOP_SIGTERM",
        }
        rows.extend(
            [
                record("scheduler-sigterm", delivery),
                record("scheduler-processing-signal", observed),
                record("scheduler-agent-exit", end),
            ]
        )

    trial = ScheduledStopTrial(
        str(uuid4()),
        str(uuid4()),
        start=start,
        stop=stop,
        confirm=lambda: validate_stop_evidence(rows),
    )
    try:
        trial.start()
        stopped = trial.stop()
    finally:
        if child is not None and child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=3)
    partial = collect_interrupted_result(
        root / "results", exit_code=-15, processed_frames=2, input_sha256="a" * 64, columns={}
    )
    save_once(root / "records.json", rows)
    save_once(root / "scheduler.json", stopped)
    save_once(root / "partial.json", partial)
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    with SQLiteHarnessStateStore(root / "fixture.sqlite") as store:
        store.save(
            IncubationProject(
                session_id=uuid4(),
                project_root=str(Path.cwd()),
                workspace_root=str(root),
                objective="OFFLINE_INERT_FRAME_LOOP_NOT_AGENT",
                artifacts={
                    name: digest((root / name).read_bytes())
                    for name in ["records.json", "scheduler.json", "partial.json"]
                },
            ),
            operation="CHECKPOINT",
        )
    before = digest((root / "fixture.sqlite").read_bytes())
    restored = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).absolute()), "--restore", str(root)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if restored.returncode or digest((root / "fixture.sqlite").read_bytes()) != before:
        raise ValueError("INERT_MID_RESTORE_FAILED:" + restored.stderr)
    result = {
        "scope": "INERT_FRAME_LOOP_ONLY_NOT_MOG2",
        "actual_Agent_runs": 0,
        "Docker_calls": 0,
        "QEMU_runs": 0,
        "actual_owned_child_exit": child.returncode,
        "inert_processed_counter": 2,
        "partial": partial["classification"],
        "completed_result_accepted": partial["completed_result_accepted"],
        "independent_restore": json.loads(restored.stdout),
    }
    save_once(root / "result.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--restore", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            restore(args.restore.absolute()) if args.restore else run(args.output.absolute()),
            indent=2,
        )
    )
