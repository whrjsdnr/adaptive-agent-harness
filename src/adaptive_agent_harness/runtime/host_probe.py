"""Bounded local Windows diagnostics with explicit provenance and no cache fallback."""

import base64
import json
import math
import os
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.host_probe import WindowsMemoryProbe

POWERSHELL = Path("/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe")


def _command(program: str, executable: Path) -> list[str]:
    return [
        str(executable),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
        base64.b64encode(program.encode("utf-16le")).decode(),
    ]


def _program(probe_id: str, source: str) -> str:
    # Only an internally generated UUID and fixed source enum enter this program.
    extra = ""
    if source == "LEGACY_CIM_DIAGNOSTIC":
        extra = """
emit 'PERF_START' @{}
$m=Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory -OperationTimeoutSec 10
emit 'PERF_END' @{}
emit 'PROCESS_LIST_START' @{}
$count=@(Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 15).Count
emit 'PROCESS_LIST_END' @{count=$count}
"""
    return """
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$watch=[Diagnostics.Stopwatch]::StartNew()
$probe='PROBE_ID'
function emit($phase,$data) {
 $row=@{probe_id=$probe;phase=$phase;utc=[DateTime]::UtcNow.ToString('o');elapsed=$watch.Elapsed.TotalSeconds;data=$data}
 [Console]::Out.WriteLine(($row | ConvertTo-Json -Compress -Depth 5)); [Console]::Out.Flush()
}
try {
 emit 'BOOT' @{pid=$PID}
 $me=Get-Process -Id $PID
 emit 'ENTRY' @{pid=$PID;start_ticks=$me.StartTime.ToUniversalTime().Ticks.ToString()}
 emit 'OS_START' @{}
 $o=Get-CimInstance Win32_OperatingSystem -OperationTimeoutSec 10
 emit 'OS_END' @{}
 emit 'MEMORY' @{total_bytes=([long]$o.TotalVisibleMemorySize*1024);available_bytes=([long]$o.FreePhysicalMemory*1024);metric='Win32_OperatingSystem.FreePhysicalMemory_kB_x1024'}
 EXTRA
 emit 'EXIT' @{}
} catch { emit 'ERROR' @{message=$_.Exception.Message;exception_type=$_.Exception.GetType().FullName;error_id=$_.FullyQualifiedErrorId}; exit 1 }
""".replace("PROBE_ID", probe_id).replace("EXTRA", extra)


def _run(program: str, executable: Path, timeout: float) -> dict:
    """Regular output files avoid descendant-held PIPE/communicate hangs."""
    started = time.monotonic()
    events, invalid = [], False
    proc = None
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(
                _command(program, executable),
                stdout=out,
                stderr=err,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            return {
                "error": str(error),
                "events": [],
                "returncode": None,
                "timed_out": False,
                "spawn_seconds": None,
                "linux_child_reaped": True,
            }
        spawn_seconds = time.monotonic() - started
        offset, pending = 0, b""
        timed_out = False
        reaped = False
        try:
            while True:
                data = os.pread(out.fileno(), 65536, offset)
                offset += len(data)
                pending += data
                if offset > 65536 or os.fstat(err.fileno()).st_size > 65536:
                    invalid = True
                    break
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    try:
                        event = json.loads(line.decode("utf-8-sig"))
                        if not isinstance(event, dict):
                            raise ValueError("PROBE_EVENT_NOT_OBJECT")
                        event["received_monotonic"] = time.monotonic()
                        events.append(event)
                    except (ValueError, TypeError):
                        invalid = True
                if proc.poll() is not None:
                    if os.fstat(out.fileno()).st_size > offset:
                        continue
                    break
                if time.monotonic() - started >= timeout:
                    timed_out = True
                    break
                time.sleep(0.05)
        finally:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=2)
                reaped = True
            except subprocess.TimeoutExpired:
                pass
        return {
            "events": events,
            "returncode": proc.returncode,
            "timed_out": timed_out,
            "elapsed_seconds": time.monotonic() - started,
            "spawn_seconds": spawn_seconds,
            "linux_child_reaped": reaped,
            "invalid_output": invalid or bool(pending.strip()),
            "error": os.pread(err.fileno(), 4096, 0).decode(errors="replace") or None,
        }


def _cleanup_windows(entry: dict | None, executable: Path, run=_run) -> dict:
    """Never kill by name or a PID alone; require the exact observed start identity."""
    if entry is None:
        return {"windows_process": "UNKNOWN", "reason": "NO_WINDOWS_PROCESS_IDENTITY"}
    data = entry.get("data", {})
    pid, ticks = data.get("pid"), data.get("start_ticks")
    if type(pid) is not int or pid <= 0 or not isinstance(ticks, str) or not ticks.isdecimal():
        return {"windows_process": "UNKNOWN", "reason": "INVALID_WINDOWS_PROCESS_IDENTITY"}
    program = """
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$p=Get-Process -Id PID_VALUE -ErrorAction SilentlyContinue
$state='ABSENT'
if ($null -ne $p) {
 if ($p.StartTime.ToUniversalTime().Ticks.ToString() -ne 'TICKS_VALUE') {$state='PID_REUSED_NOT_TOUCHED'}
 else {Stop-Process -InputObject $p -Force; if ($p.WaitForExit(1000)) {$state='OWNED_PROCESS_STOPPED'} else {$state='UNKNOWN'}}
}
[Console]::Out.WriteLine((@{phase='CLEANUP';data=@{state=$state}} | ConvertTo-Json -Compress))
""".replace("PID_VALUE", str(pid)).replace("TICKS_VALUE", ticks)
    result = run(program, executable, 5)
    rows = result.get("events", [])
    state = rows[0].get("data", {}).get("state") if len(rows) == 1 else None
    confirmed = (
        not result.get("timed_out")
        and result.get("returncode") == 0
        and result.get("linux_child_reaped")
        and not result.get("invalid_output")
        and state in {"ABSENT", "PID_REUSED_NOT_TOUCHED", "OWNED_PROCESS_STOPPED"}
    )
    return {
        "windows_process": state if confirmed else "UNKNOWN",
        "evidence": result,
        "pid": pid,
        "start_ticks": ticks,
    }


def probe_windows_memory(
    *, source: str = "CIM_OS", timeout_seconds: float = 20, executable: Path = POWERSHELL, run=_run
) -> WindowsMemoryProbe:
    """Explicit source selection, never an automatic fallback or success cache."""
    if source not in {"CIM_OS", "LEGACY_CIM_DIAGNOSTIC"} or not 0 < timeout_seconds <= 20:
        raise ValueError("WINDOWS_PROBE_SOURCE_OR_TIMEOUT")
    identifier = str(uuid4())
    timestamp, started = datetime.now(UTC), time.monotonic()
    result = run(_program(identifier, source), executable, timeout_seconds)
    events = result.get("events", [])
    expected_phases = ["BOOT", "ENTRY", "OS_START", "OS_END", "MEMORY"]
    if source == "LEGACY_CIM_DIAGNOSTIC":
        expected_phases += ["PERF_START", "PERF_END", "PROCESS_LIST_START", "PROCESS_LIST_END"]
    expected_phases += ["EXIT"]
    valid_rows = all(isinstance(row, dict) and row.get("probe_id") == identifier for row in events)
    phases = [r.get("phase") for r in events if isinstance(r, dict)]
    timing_valid = True
    previous = -1.0
    for row in events:
        try:
            elapsed = row["elapsed"]
            received = row["received_monotonic"]
            stamp = datetime.fromisoformat(row["utc"])
            if (
                type(elapsed) not in (int, float)
                or not math.isfinite(elapsed)
                or elapsed < previous
                or type(received) not in (int, float)
                or not math.isfinite(received)
                or received < started
                or stamp.tzinfo is None
            ):
                raise ValueError("INVALID_STAGE_CLOCK")
            previous = elapsed
        except (KeyError, TypeError, ValueError):
            timing_valid = False
    entry = next((r for r in events if r.get("phase") == "ENTRY"), None) if valid_rows else None
    # Foreground Windows program emitted EXIT and the WSL-launched process exited.
    exited = (
        result.get("returncode") == 0
        and result.get("linux_child_reaped")
        and events
        and events[-1].get("phase") == "EXIT"
        and valid_rows
        and timing_valid
    )
    cleanup = {
        "linux_child_reaped": result.get("linux_child_reaped"),
        "windows_process": "FOREGROUND_EXIT_ACK" if exited else "UNKNOWN",
    }
    if not exited:
        cleanup.update(_cleanup_windows(entry, executable, run))
    completed = time.monotonic()
    memory = [r for r in events if isinstance(r, dict) and r.get("phase") == "MEMORY"]
    measurements = memory[0].get("data") if len(memory) == 1 else None
    valid_memory = (
        isinstance(measurements, dict)
        and type(measurements.get("available_bytes")) is int
        and type(measurements.get("total_bytes")) is int
        and 0 <= measurements["available_bytes"] <= measurements["total_bytes"]
        and measurements["total_bytes"] > 0
    )
    status = (
        "TIMEOUT"
        if result.get("timed_out")
        else "UNAVAILABLE"
        if result.get("returncode") is None
        else "INVALID"
    )
    over_budget = result.get("elapsed_seconds", completed - started) > timeout_seconds
    if over_budget:
        status = "TIMEOUT"
    elif result.get("returncode") not in (None, 0) and "ERROR" in phases:
        status = "UNAVAILABLE"
    if (
        exited
        and valid_memory
        and phases == expected_phases
        and not result.get("invalid_output")
        and not result.get("timed_out")
        and not over_budget
    ):
        status = "VALID"
    if status == "VALID" and cleanup["windows_process"] == "UNKNOWN":
        status = "CLEANUP_UNKNOWN"
    return WindowsMemoryProbe(
        source=source,
        probe_id=identifier,
        timestamp=timestamp,
        boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        started_monotonic=started,
        completed_monotonic=completed,
        duration_seconds=completed - started,
        timeout_seconds=timeout_seconds,
        status=status,
        process_returncode=result.get("returncode"),
        process_start_seconds=result.get("spawn_seconds"),
        first_response_seconds=(events[0].get("received_monotonic", started) - started)
        if events
        else None,
        measurements=measurements if status == "VALID" else None,
        stages=events,
        cleanup=cleanup,
        error=result.get("error")
        or next(
            (
                json.dumps(r["data"], ensure_ascii=False)
                for r in events
                if r.get("phase") == "ERROR"
            ),
            None,
        ),
    )


def require_windows_memory(
    probe: WindowsMemoryProbe, *, now_monotonic: float, maximum_age_seconds: float, boot_id: str
) -> dict:
    """Fail closed. Age starts at invocation, conservatively including query latency."""
    age = now_monotonic - probe.started_monotonic
    reason = probe.status
    if (
        boot_id != probe.boot_id
        or not 0 < maximum_age_seconds <= 60
        or not math.isfinite(now_monotonic)
        or age < 0
    ):
        reason = "INVALID_CLOCK_OR_FRESHNESS_CONTRACT"
    elif age > maximum_age_seconds:
        reason = "STALE"
    elif probe.status == "VALID" and probe.measurements is not None:
        data = probe.measurements
        if (
            type(data.get("available_bytes")) is not int
            or type(data.get("total_bytes")) is not int
            or not 0 <= data["available_bytes"] <= data["total_bytes"]
            or data["total_bytes"] <= 0
        ):
            raise ValueError("HOST_MEMORY_UNKNOWN:INVALID_MEASUREMENT")
        if probe.cleanup.get("windows_process") == "FOREGROUND_EXIT_ACK" and probe.cleanup.get(
            "linux_child_reaped"
        ):
            return probe.measurements
        reason = "CLEANUP_UNKNOWN"
    raise ValueError("HOST_MEMORY_UNKNOWN:" + reason)
