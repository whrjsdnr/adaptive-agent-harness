"""DEV_TEST admission and stage gates, reusing the independent host observer.

Docker inventory and process inspection stay outside the periodic sampler. They
are advisory snapshots, never authority to terminate or reclaim another workload.
"""

import json
import os
import subprocess
import time
from pathlib import Path

from adaptive_agent_harness.contracts.px4_simulation import SimulationResourcePolicy
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard


def simulation_admission(sample, policy, *, held_ram_bytes=0, affinity=()):
    """Held local reservations must come from the caller's current manager snapshot.

    MemAvailable already includes memory used by running projects. Only pending
    local reservations are subtracted; this is not a host-wide reservation claim.
    """
    if held_ram_bytes is None or held_ram_bytes < 0:
        return {"status": "BLOCKED", "reason": "RESERVATIONS_UNVERIFIED"}
    reason = BuildPressureGuard(policy).evaluate(sample, sample, sample.monotonic_seconds)
    if sample.available_bytes - held_ram_bytes < policy.minimum_available_bytes:
        reason = reason or "SIMULATION_START_MEMORY_INSUFFICIENT"
    if not {0, 1}.issubset(affinity):
        reason = reason or "SIMULATION_AFFINITY_UNAVAILABLE"
    return dict(
        status="READY_FOR_APPROVAL" if not reason else "BLOCKED",
        reason=reason,
        held_pending_ram_bytes=held_ram_bytes,
        effective_available_bytes=max(0, sample.available_bytes - held_ram_bytes),
        measured_minimum_sitl_ram="UNKNOWN",
        smaller_profile={
            "status": "NOT_EXECUTABLE_MINIMUM_UNVERIFIED",
            "action": "wait for resources; measure and approve a smaller profile separately",
        },
        simulator_ram_cap_bytes=policy.container_ram_bytes,
        agent_separate_ram_cap_bytes=None,
        performance_comparability="SHARED_HOST_NOT_TARGET_HARDWARE",
    )


def workload_snapshot(project: Path, *, runner=subprocess.run, proc=Path("/proc")):
    """Read-only inventory, with incomplete/denied observations kept explicit."""
    result = {
        "processes": [],
        "process_scan_complete": True,
        "docker": None,
        "docker_error": None,
        "external_reservations": "UNKNOWN",
    }
    for path in proc.iterdir():
        if not path.name.isdigit():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            before = (path / "stat").read_text().rsplit(")", 1)[1].split()[19]
            args = (path / "cmdline").read_bytes().split(b"\0")
            # Project cwd also identifies relative CLI/pytest invocations.
            cwd = (path / "cwd").readlink()
            project_cwd = cwd == project or cwd.is_relative_to(project)
            project_argument = any(
                a.decode(errors="replace") == str(project)
                or a.decode(errors="replace").startswith(str(project) + "/")
                for a in args
            )
            if not project_cwd and not project_argument:
                continue
            status = (path / "status").read_text()
            after = (path / "stat").read_text().rsplit(")", 1)[1].split()[19]
            if before != after:
                raise ValueError("PROCESS_IDENTITY_CHANGED")
            result["processes"].append(
                dict(
                    pid=int(path.name),
                    starttime=int(before),
                    identity_evidence="same UID and project cwd or path argument; not termination authority",
                    memory_fields=[
                        x for x in status.splitlines() if x.startswith(("VmRSS:", "VmSwap:"))
                    ],
                )
            )
        except FileNotFoundError:
            continue  # Exited during a non-authoritative inventory scan.
        except (OSError, ValueError):
            result["process_scan_complete"] = False
    try:
        completed = runner(
            [
                "/usr/bin/docker",
                "--host",
                "unix:///var/run/docker.sock",
                "stats",
                "--no-stream",
                "--format",
                "{{json .}}",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        result["docker"] = [json.loads(line) for line in completed.stdout.splitlines() if line]
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        result["docker_error"] = type(error).__name__
    result["observed_monotonic"] = time.monotonic()
    return result


class SimulationStageGate:
    """No new component while pressure persists; no observation error is a success."""

    def __init__(self, sample, policy: SimulationResourcePolicy):
        self.sample, self.policy = sample, policy
        self.guard = BuildPressureGuard(policy)
        self.baseline = None
        self.last = None

    def check(self):
        sample = self.sample()
        now = sample.monotonic_seconds
        if self.last is not None and (
            now < self.last or now - self.last > self.policy.maximum_sample_gap_seconds
        ):
            raise RuntimeError("HOST_OBSERVATION_GAP")
        self.last = now
        self.baseline = self.baseline or sample
        reason = self.guard.evaluate(sample, self.baseline, now)
        if reason:
            raise RuntimeError(reason)
        return sample.available_bytes >= self.policy.minimum_available_bytes
