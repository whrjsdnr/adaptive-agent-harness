"""Scheduler Stop evidence and guest signal forwarding; no import-time execution."""

import hashlib
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Literal

from adaptive_agent_harness.contracts.scheduler_lifecycle import (
    LiveStopIdentity,
    StopDelivery,
    StoppedAgent,
    StoppedMidAgent,
)
from adaptive_agent_harness.runtime.child_measurement import MeasuredChild, agent_execution_argv
from adaptive_agent_harness.runtime.edge_validation import (
    EdgeValidationAuthority,
    EdgeValidationSessionPolicy,
)
from adaptive_agent_harness.runtime.vision_standalone import VisionStandaloneAuthority

STOP_CONTRACT = {
    "trigger": "OBSERVED_REAL_AGENT_STARTED",
    "signal": "SIGTERM",
    "transport": "DOCKER_KILL_EXPLICIT_SIGTERM_THEN_BOUNDED_INSPECT_WAIT",
    "grace_seconds": 3,
    "container_seconds": 180,
    "agent_seconds": 120,
    "completed_agent_is_stop_success": False,
    "require_agent_exit": -15,
    "require_empty_cgroup": True,
    "arm64_execution": False,
}


class LifecycleSessionPolicy(EdgeValidationSessionPolicy):
    authority: Literal["EXPLICIT_USER_PHASE17_R2_LIFECYCLE"] = "EXPLICIT_USER_PHASE17_R2_LIFECYCLE"
    max_runs: Literal[11] = 11


class LifecycleAuthority(EdgeValidationAuthority):
    counters = {"probe": 1, "scheduler": 10}

    def complete(self, receipt_sha256):
        events = self.snapshot()["events"]
        results = [e for e in events if e["kind"] == "RESULT"]
        if (
            not results
            or results[-1].get("phase") != "scheduler"
            or not results[-1].get("accepted")
        ):
            raise ValueError("LIFECYCLE_RESTORED_STOP_REQUIRED")
        if not any(
            e["kind"] == "RESULT" and e.get("phase") == "scheduler" and e.get("accepted")
            for e in events
        ) or not any(
            e["kind"] == "R2_RESTORED_STOP"
            and re.fullmatch(r"[0-9a-f]{64}", e.get("receipt_sha256", ""))
            and re.fullmatch(r"[0-9a-f]{64}", e.get("restore_sha256", ""))
            for e in events
        ):
            raise ValueError("LIFECYCLE_RESTORED_STOP_REQUIRED")
        VisionStandaloneAuthority.complete(self, receipt_sha256)


def process_identity(pid: int) -> dict:
    raw = Path(f"/proc/{pid}/stat").read_text()
    tail = raw[raw.rindex(")") + 2 :].split()
    return {
        "pid": pid,
        "state": tail[0],
        "start_ticks": int(tail[19]),
        "cmdline": Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:-1],
    }


def validate_stop_evidence(records: list[dict]) -> dict:
    stages = {r.get("stage"): r for r in records}
    for stage in ("scheduler-agent-started", "scheduler-sigterm", "scheduler-agent-exit"):
        if stages.get(stage, {}).get("status") != "PASS":
            raise ValueError("LIFECYCLE_MISSING_STAGE:" + stage)
        rows = [r for r in records if r.get("stage") == stage]
        if (
            len(rows) != 1
            or hashlib.sha256(
                json.dumps(rows[0]["result"], sort_keys=True, allow_nan=False).encode()
            ).hexdigest()
            != rows[0]["output_sha256"]
        ):
            raise ValueError("INTEGRITY_LIFECYCLE_STAGE_CHANGED:" + stage)
    started, delivered, ended = (
        stages[s]["result"]
        for s in ("scheduler-agent-started", "scheduler-sigterm", "scheduler-agent-exit")
    )
    LiveStopIdentity.model_validate(started)
    StopDelivery.model_validate(delivered)
    mid = ended.get("scope") == "ORIGINAL_AGENT_ACTIVE_FRAME_LOOP_SIGTERM"
    (StoppedMidAgent if mid else StoppedAgent).model_validate(ended)
    if not (
        started["pid"] == delivered["pid"] == ended["pid"]
        and started["start_ticks"] == delivered["start_ticks"]
        and started["state"] not in {"Z", "X"}
        and delivered["state"] not in {"Z", "X"}
        and delivered["signal"] == signal.SIGTERM
        and delivered["syscall_succeeded"] is True
        and ended["exit_code"] == -signal.SIGTERM
        and started["monotonic"] <= delivered["monotonic"] <= ended["monotonic"]
        and ended["process_group_empty"] is True
    ):
        raise ValueError("LIFECYCLE_NOT_AN_ACTIVE_SIGTERM_STOP")
    proof = {"active_sigterm_verified": True, "agent": ended, "delivery": delivered}
    if mid:
        from adaptive_agent_harness.runtime.mid_processing import validate_mid_extension

        return validate_mid_extension(records, proof)
    return proof


def run_stoppable_agent(plan: dict, record) -> dict:
    """Original argv, no injected workload/delay; a missed short run is not success."""
    argv = agent_execution_argv(plan)
    process = None
    identity = None
    delivery = []
    prior = signal.getsignal(signal.SIGTERM)
    mid = bool(plan.get("mid_processing"))
    progress_recorded = False

    def terminate(signum, _frame):
        if process is None or identity is None or process.poll() is not None or delivery:
            return
        before = process_identity(process.pid)
        if before["state"] in {"Z", "X"} or before["start_ticks"] != identity["start_ticks"]:
            return
        # Popen child's original process group is never reused before it is reaped.
        requested = time.monotonic()
        if not process.signal_group(signum):
            return
        evidence = {
            **{k: v for k, v in before.items() if k != "cmdline"},
            "signal": signum,
            "syscall_succeeded": True,
            "monotonic": time.monotonic(),
        }
        if mid:
            evidence["signal_requested_monotonic"] = requested
        delivery.append(evidence)
        record("scheduler-sigterm", ["killpg", str(process.pid), "SIGTERM"], lambda: evidence)

    signal.signal(signal.SIGTERM, terminate)
    started = time.monotonic()
    try:
        with Path("/work/agent.log").open("xb") as stream:
            process = MeasuredChild.from_agent_plan(
                plan, cwd="/work", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
            )
            identity = process_identity(process.pid)
            # Verify exec happened before publishing the readiness marker.
            until = time.monotonic() + 1
            while b"/opt/agent/src/main.py" not in identity["cmdline"]:
                if process.poll() is not None or time.monotonic() >= until:
                    raise ValueError("LIFECYCLE_AGENT_EXEC_NOT_OBSERVED")
                identity = process_identity(process.pid)
            ready = {k: v for k, v in identity.items() if k != "cmdline"}
            ready["monotonic"] = time.monotonic()
            record("scheduler-agent-started", argv, lambda: ready)
            while process.poll() is None:
                if mid and not progress_recorded:
                    from adaptive_agent_harness.runtime.mid_processing import read_observations

                    observations = read_observations(Path("/work/agent.log"))
                    eligible = [
                        r["observation"]
                        for r in observations
                        if r["aah_mid_observer"] == "progress"
                        and r["observation"]["processed_frames"] >= 2
                    ]
                    if eligible:
                        progress_recorded = True
                        record(
                            "scheduler-processing-progress",
                            ["read-only-source-trace"],
                            lambda eligible=eligible: eligible[-1],
                        )
                if time.monotonic() - started > 120:
                    raise TimeoutError("RESOURCE_LIFECYCLE_AGENT_TIMEOUT")
                time.sleep(0.005)
            try:
                os.killpg(process.pid, 0)
                group_empty = False
            except ProcessLookupError:
                group_empty = True
            result = {
                "pid": process.pid,
                "exit_code": process.returncode,
                "monotonic": time.monotonic(),
                "process_group_empty": group_empty,
                "wait4": process.measurement,
                "processing_frames_before_stop": None,
                "scope": "ORIGINAL_AGENT_PROCESS_STARTUP_STOP_NOT_FRAME_PROCESSING_PROOF",
            }
            if mid:
                from adaptive_agent_harness.runtime.mid_processing import read_observations

                observations = read_observations(Path("/work/agent.log"))
                signals = [
                    r["observation"] for r in observations if r["aah_mid_observer"] == "signal"
                ]
                if len(signals) != 1 or not signals[0].get("processing"):
                    raise ValueError("MID_PROCESSING_SIGNAL_STACK_MISSING")
                record(
                    "scheduler-processing-signal",
                    ["actual-SIGTERM-interrupted-stack"],
                    lambda: signals[0],
                )
                result["processing_frames_before_stop"] = signals[0]["processing"][
                    "processed_frames"
                ]
                result["scope"] = "ORIGINAL_AGENT_ACTIVE_FRAME_LOOP_SIGTERM"
            record("scheduler-agent-exit", argv, lambda: result)
            if not delivery or process.returncode != -signal.SIGTERM or not group_empty:
                raise ValueError("LIFECYCLE_AGENT_STOP_WINDOW_MISSED_OR_UNCONFIRMED")
            if mid:
                import base64

                from adaptive_agent_harness.porting.interrupted_results import (
                    collect_interrupted_result,
                )

                partial = collect_interrupted_result(
                    Path("/work/results"),
                    exit_code=process.returncode,
                    processed_frames=result["processing_frames_before_stop"],
                    input_sha256=plan["input_sha256"],
                    columns=plan["output_columns"],
                )
                data_log = Path("/work/agent.log").read_bytes()
                if partial["total_bytes"] + len(data_log) > 8 * 1024**2:
                    raise ValueError("RESOURCE_PARTIAL_EXPORT_LIMIT")
                record("scheduler-partial-result", ["bounded-partial-collector"], lambda: partial)
                for name, info in partial["files"].items():
                    data = (Path("/work/results") / name).read_bytes()
                    print(
                        json.dumps(
                            {
                                "stage": "output-file",
                                "path": "agent_partial/" + name,
                                "sha256": info["sha256"],
                                "bytes": info["bytes"],
                                "base64": base64.b64encode(data).decode(),
                            }
                        ),
                        flush=True,
                    )
                data = data_log
                print(
                    json.dumps(
                        {
                            "stage": "output-file",
                            "path": "harness_observer/agent.log",
                            "sha256": hashlib.sha256(data).hexdigest(),
                            "bytes": len(data),
                            "base64": base64.b64encode(data).decode(),
                        }
                    ),
                    flush=True,
                )
            return result
    finally:
        signal.signal(signal.SIGTERM, prior)
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)
                raise RuntimeError("CLEANUP_LIFECYCLE_SIGKILL_REQUIRED") from None
