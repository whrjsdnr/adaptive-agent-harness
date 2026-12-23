"""Explicit inert-child Stop/SQLite fixture, never Docker, MOG2 or emulation."""

import argparse
import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.user_incubation import IncubationProject
from adaptive_agent_harness.orchestration.scheduler_lifecycle import (
    ScheduledStopTrial,
    restore_stop_checkpoints,
)
from adaptive_agent_harness.porting.vision_standalone_review import digest, save_once
from adaptive_agent_harness.runtime.child_measurement import MeasuredChild
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def restore(root):
    with SQLiteHarnessStateStore(root / "fixture.sqlite", read_only=True) as store:
        state = store.load()
    proof = json.loads((root / "stop.json").read_bytes())
    if state.artifacts["stop.json"] != digest((root / "stop.json").read_bytes()):
        raise ValueError("INERT_CHECKPOINT_CHANGED")
    return restore_stop_checkpoints(proof)


def run(root):
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    child = None

    def start():
        nonlocal child
        child = MeasuredChild(
            [sys.executable, "-I", "-S", "-c", "import time; time.sleep(30)"],
            cwd=root,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop():
        if child.poll() is not None:
            raise ValueError("INERT_CHILD_NOT_RUNNING")
        os.killpg(child.pid, signal.SIGTERM)
        if child.wait(timeout=3) != -15:
            raise ValueError("INERT_CHILD_NOT_SIGTERM")

    trial = ScheduledStopTrial(
        str(uuid4()),
        str(uuid4()),
        start=start,
        stop=stop,
        confirm=lambda: {"active_sigterm_verified": child.returncode == -15},
    )
    try:
        trial.start()
        proof = trial.stop()
        save_once(root / "stop.json", proof)
    finally:
        if child is not None and child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=3)
    with SQLiteHarnessStateStore(root / "fixture.sqlite") as store:
        store.save(
            IncubationProject(
                session_id=uuid4(),
                project_root=str(Path.cwd()),
                workspace_root=str(root),
                objective="OFFLINE_INERT_CHILD_NOT_AGENT_NOT_DOCKER",
                artifacts={"stop.json": digest((root / "stop.json").read_bytes())},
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
        raise ValueError("INERT_SQLITE_RESTORE_FAILED:" + restored.stderr)
    result = {
        "scope": "OFFLINE_INERT_PROCESS_ONLY",
        "created_at": datetime.now(UTC).isoformat(),
        "Docker_calls": 0,
        "Agent_runs": 0,
        "qemu_runs": 0,
        "exit_code": child.returncode,
        "wait4": child.measurement,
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
