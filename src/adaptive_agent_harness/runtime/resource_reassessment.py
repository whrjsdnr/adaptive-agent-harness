"""Read-only replay. Censored recordings cannot predict counterfactual wait or success."""

import math

from adaptive_agent_harness.contracts.resource_reassessment import ResourcePolicyCandidate


def inspect_storage_profile(root, *, memory_tolerance_bytes=None):
    """Read-only current mount/cgroup/process evidence, with unknown physical latency."""
    import os
    import platform
    import time
    from pathlib import Path

    from adaptive_agent_harness.contracts.io_adaptation import StorageProfile
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors
    from adaptive_agent_harness.runtime.rootfs_observer import identity, storage_diagnostics

    root = Path(root).absolute()
    no_symlink_ancestors(root)
    info = root.stat()
    base = storage_diagnostics(root)
    fields = base["mountinfo"].split() if base["mountinfo"] else []
    split = fields.index("-") if "-" in fields else None
    fs = fields[split + 1] if split is not None else None
    device = fields[split + 2] if split is not None else None
    errors = {}

    def read(path):
        try:
            return Path(path).read_text().strip()
        except OSError as error:
            errors[str(path)] = type(error).__name__
            return None

    groups = [
        line[3:]
        for line in Path("/proc/self/cgroup").read_text().splitlines()
        if line.startswith("0::")
    ]
    if len(groups) != 1 or ".." in Path(groups[0]).parts:
        raise ValueError("IO_STORAGE_CGROUP_PATH")
    cg = Path("/sys/fs/cgroup") / groups[0].lstrip("/")
    mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    proc_io = {
        key: int(value)
        for key, value in (
            line.split(":", 1) for line in Path("/proc/self/io").read_text().splitlines()
        )
    }
    psi = {}
    for line in Path("/proc/pressure/io").read_text().splitlines():
        kind, *values = line.split()
        psi[kind] = {
            k: float(v) if k != "total" else int(v) for k, v in (item.split("=") for item in values)
        }
    stable = {
        "root": str(root),
        "device_number": info.st_dev,
        "inode": info.st_ino,
        "uid": info.st_uid,
        "gid": info.st_gid,
        "mode": info.st_mode & 0o777,
        "mount_id": fields[0] if fields else None,
        "major_minor": fields[2] if fields else None,
        "filesystem": fs,
        "block_device": device,
        "mountpoint": fields[4] if fields else None,
        "windows_mount": True
        if fs in {"9p", "drvfs"}
        else False
        if fs in {"ext4", "xfs", "btrfs", "tmpfs"}
        else None,
    }
    profile = StorageProfile(
        identity=stable,
        hardware={
            "architecture": platform.machine(),
            "kernel": platform.release(),
            "os": platform.system(),
            "cpu_count": os.cpu_count(),
            "ram_total_bytes": int(mem["MemTotal"].split()[0]) * 1024,
            "cpu_quota": read(cg / "cpu.max"),
            "virtual_host": "microsoft" in platform.release().lower(),
        },
        observations={
            "monotonic": time.monotonic(),
            "free_bytes": base["free_bytes"],
            "free_inodes": base["free_inodes"],
            "host_io_psi": psi,
            "cgroup_io_stat": read(cg / "io.stat"),
            "cgroup_io_max": read(cg / "io.max"),
            "cgroup_path": str(cg),
            "cgroup_is_project_owned": False,
            "process_identity": identity(os.getpid(), include_io=False),
            "process_io": proc_io,
            "physical_io_latency_seconds": None,
            "read_write_throughput_bytes_per_second": None,
            "external_process_attribution": "UNKNOWN",
            "errors": errors,
        },
    )
    if memory_tolerance_bytes is None:
        return profile
    # Explicit opt-in only. Legacy snapshots and their hashes are unchanged.
    import sysconfig

    value = profile.model_dump()
    total = value["hardware"].pop("ram_total_bytes")
    value["hardware"]["python_abi"] = sysconfig.get_config_var("SOABI")
    value["hardware"]["python_version"] = platform.python_version()
    value["protocol"] = "OBSERVED_STORAGE_PROFILE_V2"
    value["observations"]["ram_total_bytes"] = total
    value["memory_capacity"] = {
        "reference_bytes": total,
        "maximum_delta_bytes": memory_tolerance_bytes,
    }
    return StorageProfile.model_validate(value)


class EnvironmentFingerprintMismatch(ValueError):
    """Machine-readable failure, also retained by existing string-based receipts."""

    def __init__(self, evidence):
        import json

        self.evidence = evidence
        super().__init__("IO_STORAGE_IDENTITY_CHANGED " + json.dumps(evidence, sort_keys=True))


def compare_storage_profile(wanted, actual):
    """Compare identity/capacity only; PASS is never resource readiness or authority."""
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.io_adaptation import StorageProfile

    wanted = StorageProfile.model_validate(wanted)
    actual = StorageProfile.model_validate(actual)
    differences = []
    for section in ("identity", "hardware"):
        before, after = getattr(wanted, section), getattr(actual, section)
        for key in sorted(before.keys() | after.keys()):
            if (
                key not in before
                or key not in after
                or content_hash(before[key]) != content_hash(after[key])
            ):
                differences.append(
                    {
                        "field": f"{section}.{key}",
                        "expected": before.get(key),
                        "actual": after.get(key),
                    }
                )
    if wanted.protocol != actual.protocol:
        differences.append(
            {"field": "protocol", "expected": wanted.protocol, "actual": actual.protocol}
        )
    capacity = None
    if wanted.memory_capacity is not None:
        reference = wanted.memory_capacity.reference_bytes
        observed = actual.observations.get("ram_total_bytes")
        delta = observed - reference if type(observed) is int else None
        capacity = {
            "source": wanted.memory_capacity.source,
            "reference_bytes": reference,
            "observed_bytes": observed,
            "delta_bytes": delta,
            "maximum_delta_bytes": wanted.memory_capacity.maximum_delta_bytes,
            "resource_preflight_required": True,
        }
        if delta is None or abs(delta) > wanted.memory_capacity.maximum_delta_bytes:
            differences.append(
                {"field": "observations.ram_total_bytes", "expected": reference, "actual": observed}
            )
    return {
        "kind": "ENVIRONMENT_FINGERPRINT_VALIDATION",
        "status": "MISMATCH" if differences else "MATCH_RESOURCE_CHECK_REQUIRED",
        "differences": differences,
        "memory_capacity": capacity,
        "execution_authority": False,
    }


def require_storage_profile(profile, output):
    """Recheck stable mount/root/hardware, never compare moving PSI or free-space counters."""
    from pathlib import Path

    from adaptive_agent_harness.contracts.io_adaptation import StorageProfile

    wanted = StorageProfile.model_validate(profile)
    root = Path(wanted.identity["root"])
    if (
        not Path(output).absolute().is_relative_to(root)
        or wanted.identity.get("windows_mount") is not False
    ):
        raise ValueError("IO_STORAGE_OUTPUT_BINDING")
    actual = (
        inspect_storage_profile(root)
        if wanted.memory_capacity is None
        else inspect_storage_profile(
            root, memory_tolerance_bytes=wanted.memory_capacity.maximum_delta_bytes
        )
    )
    evidence = compare_storage_profile(wanted, actual)
    if evidence["differences"]:
        raise EnvironmentFingerprintMismatch(evidence)
    return actual


def replay_io_readiness(samples, strategy, *, maximum_seconds=1800):
    """Observed prefix only. Pacing cannot counterfactually lower recorded Host PSI."""
    from adaptive_agent_harness.contracts.io_adaptation import IOSample, IOStrategy

    strategy = IOStrategy.model_validate(strategy)
    rows = [IOSample.model_validate(row) for row in samples]
    if not rows:
        raise ValueError("IO_TRACE_EMPTY")
    first_oom = rows[0].oom
    start = rows[0].at
    last = None
    healthy = None
    warnings = 0
    full_since = None
    reason = None
    state = "WAITING"
    wait = 0.0
    for row in rows:
        if last is not None and not 0 < row.at - last <= 3:
            reason = "OBSERVATION_INVALID_OR_GAP"
            break
        last = row.at
        wait = row.at - start
        if any(
            value is not True
            for value in (row.observer_alive, row.supervisor_alive, row.audit_ok, row.checkpoint_ok)
        ):
            reason = "OBSERVER_SUPERVISOR_AUDIT_OR_CHECKPOINT_NOT_VERIFIED"
            break
        if (
            row.oom != first_oom
            or row.available_bytes < 3 * 1024**3
            or row.memory_full > 20
            or row.memory_some > 20
        ):
            reason = "EXISTING_MEMORY_OOM_PROTECTION"
            break
        full_since = (
            (row.at if full_since is None else full_since) if row.memory_full > 10 else None
        )
        if full_since is not None and row.at - full_since >= 15:
            reason = "EXISTING_SUSTAINED_MEMORY_PROTECTION"
            break
        if row.deadline_expired or row.approval_expired or wait >= maximum_seconds:
            reason = "TIME_OR_APPROVAL_BUDGET"
            break
        warnings += row.io_full >= 10
        good = row.io_full <= 2 and row.memory_full <= 2 and row.memory_some <= 5
        healthy = (row.at if healthy is None else healthy) if good else None
        if not good and (strategy.pressure == "STRICT_2" or strategy.wait_seconds == 0):
            reason = "IO_PREFLIGHT_NOT_HEALTHY"
            break
        if healthy is not None and row.at - healthy >= 10:
            state = "PREPARED_IN_RECORDED_PREFIX"
            break
        if strategy.wait_seconds and wait >= strategy.wait_seconds:
            reason = "IO_READINESS_WAIT_EXHAUSTED"
            break
    if reason:
        state = "HALTED"
    return {
        "scope": "OBSERVED_PREFIX_NOT_COUNTERFACTUAL_MATERIALIZATION",
        "state": state,
        "reason": reason,
        "observed_wait_seconds": wait,
        "warning_samples": warnings,
        "healthy_seconds": 0 if healthy is None else max(0, last - healthy),
        "new_file_work_started": 0,
        "recording_censored": state == "WAITING",
        "predicted_host_PSI": None,
        "expected_runtime_performance": None,
        "execution_authority": False,
    }


def replay_policy(samples: list[dict], policy: ResourcePolicyCandidate | dict) -> dict:
    policy = ResourcePolicyCandidate.model_validate(policy)
    state, paused_at, healthy_since, first_oom, last = "RUNNING", None, None, None, None
    pressure_since = None
    pauses, resumes, warnings, observed_wait = 0, 0, 0, 0.0
    reason = None
    for sample in samples:
        t, full = sample["at"], sample["full"]
        if (
            not math.isfinite(t)
            or not math.isfinite(full)
            or not 0 <= full <= 100
            or (last is not None and not 0 < t - last <= 3)
        ):
            reason = "OBSERVATION_INVALID_OR_GAP"
            break
        if state == "PAUSED" and last is not None:
            observed_wait += t - last
        last = t
        oom = sample.get("oom")
        if first_oom is None and oom is not None:
            first_oom = oom
        if (
            oom is None
            or oom != first_oom
            or sample.get("available_bytes") is None
            or sample["available_bytes"] < policy.minimum_available_bytes
            or (
                sample.get("tree_rss_bytes") is not None
                and sample["tree_rss_bytes"] > policy.maximum_tree_rss_bytes
            )
            or not sample.get("supervisor_alive", True)
            or not sample.get("audit_ok", True)
            or sample.get("deadline_expired", False)
        ):
            reason = "NON_PSI_PROTECTION"
            break
        if full > policy.halt_percent:
            reason = "FULL_PSI_HARD_CAP"
            break
        warnings += full >= policy.warning_percent
        if full > policy.pause_percent and state != "PAUSED":
            state, paused_at, healthy_since = "PAUSED", t, None
            pauses += 1
        if state == "PAUSED":
            if t - paused_at >= 60 or observed_wait >= 120:
                reason = "PAUSE_BUDGET"
                break
            if full > policy.pause_percent:
                pressure_since = t if pressure_since is None else pressure_since
            else:
                pressure_since = None
            if (
                policy.sustained_pause_seconds
                and pressure_since is not None
                and t - pressure_since >= policy.sustained_pause_seconds
            ):
                reason = "SUSTAINED_PRESSURE"
                break
            if full <= policy.recovery_percent:
                healthy_since = t if healthy_since is None else healthy_since
                if t - healthy_since >= policy.recovery_seconds:
                    state, paused_at, healthy_since = "RUNNING", None, None
                    resumes += 1
            else:
                healthy_since = None
    if reason:
        state = "HALTED"
    return {
        "scope": "OFFLINE_REPLAY_OBSERVED_PREFIX_ONLY_NOT_COUNTERFACTUAL_SUCCESS",
        "state_at_recording_end": state,
        "halt_count_within_observed_prefix": int(reason is not None),
        "reason": reason,
        "warning_samples": warnings,
        "pause_entries": pauses,
        "resume_entries": resumes,
        "observed_paused_prefix_seconds": observed_wait,
        "time_to_recovery_seconds": None if state == "PAUSED" else observed_wait,
        "recording_ends_while_paused": state == "PAUSED",
        "actual_io_after_hypothetical_pause_unknown": True,
        "missing_tree_rss_samples": sum(s.get("tree_rss_bytes") is None for s in samples),
        "continuation_success": "UNKNOWN",
        "execution_authority": False,
    }


def observed_pause_accounting(samples):
    """Measured state durations only; the final censored pause has no invented recovery."""
    samples = tuple(s for s in samples if s.phase != "PREFLIGHT")
    if len(samples) < 2:
        return {
            "elapsed_seconds": 0.0,
            "paused_seconds": 0.0,
            "active_seconds": 0.0,
            "pause_to_active_ratio": 0.0,
        }
    elapsed = samples[-1].at - samples[0].at
    paused = sum(
        b.at - a.at for a, b in zip(samples, samples[1:], strict=False) if a.phase == "PAUSED"
    )
    return {
        "elapsed_seconds": elapsed,
        "paused_seconds": paused,
        "active_seconds": elapsed - paused,
        "pause_to_active_ratio": paused / max(0.5, elapsed - paused),
    }


def payload_observations(worker_path, supervisor_path):
    """Normalize existing source-bound journals without inventing missing samples.

    Worker activity is self-reported; Linux process state comes from an Observer
    identity. The Supervisor lifecycle is not treated as a periodic heartbeat.
    """
    import hashlib
    import json
    from pathlib import Path

    from adaptive_agent_harness.contracts.io_adaptation import ProcessObservation
    from adaptive_agent_harness.harness._utils import read_regular

    def read(path):
        path = Path(path)
        raw, _ = read_regular(path.parent, path.name, 128 * 1024**2, reject_hardlinks=True)
        return json.loads(raw), hashlib.sha256(raw).hexdigest()

    worker, worker_sha = read(worker_path)
    supervisor, supervisor_sha = read(supervisor_path)
    rows = []
    for i, row in enumerate(worker.get("samples", []), 1):
        rows.append(
            ProcessObservation(
                source="WORKER",
                timestamp=row["at"],
                sequence=i,
                validity="VALID",
                psi_window="MIXED_EXPLICIT",
                process_state=None,
                measurements={"activity_state": row["state"], "resources": row},
                evidence_sha256=worker_sha,
            )
        )
    for row in (supervisor.get("independent_observer") or {}).get("records", []):
        data = row["payload"]
        if data["kind"] != "SAMPLE":
            continue
        rows.append(
            ProcessObservation(
                source="OBSERVER",
                timestamp=data["monotonic"],
                sequence=row["sequence"],
                validity="VALID",
                psi_window="AVG10",
                process_state=data["identity"]["state"],
                measurements={"host": data["host"], "targets": data["targets"]},
                evidence_sha256=supervisor_sha,
            )
        )
    for i, row in enumerate(supervisor.get("supervisor_observations", {}).get("samples", []), 1):
        rows.append(
            ProcessObservation(
                source="SUPERVISOR",
                timestamp=row["host"]["monotonic_seconds"],
                sequence=i,
                validity="VALID",
                psi_window="AVG10",
                process_state=None,
                measurements=row,
                evidence_sha256=supervisor_sha,
            )
        )
    return tuple(rows)


def observation_integrity(context):
    """Assess each clock independently; absent worker samples stay UNKNOWN."""
    result = {}
    start, end = context.samples[0].at, context.samples[-1].at
    for source in ("WORKER", "OBSERVER", "SUPERVISOR"):
        rows = [r for r in context.observations if r.source == source]
        gaps = []
        for a, b in zip(rows, rows[1:], strict=False):
            if (
                b.timestamp >= start
                and a.timestamp <= end
                and (b.timestamp - a.timestamp > 3 or b.sequence != a.sequence + 1)
            ):
                gaps.append(
                    {
                        "source": source,
                        "start": a.timestamp,
                        "end": b.timestamp,
                        "state": "UNKNOWN",
                        "missing_sample_reason": "SOURCE_SEQUENCE_OR_TIME_GAP",
                        "before_sequence": a.sequence,
                        "after_sequence": b.sequence,
                    }
                )
        coverage = bool(rows) and rows[0].timestamp <= start + 3 and rows[-1].timestamp >= end - 3
        invalid = [r.sequence for r in rows if r.validity != "VALID"]
        stopped = [
            r.sequence
            for r in rows
            if start <= r.timestamp <= end
            and r.validity == "VALID"
            and r.process_state in {"DEAD", "STOPPED", "UNRESPONSIVE", "Z", "T", "t", "X"}
        ]
        result[source] = {
            "status": "OBSERVED_STOP"
            if stopped
            else (
                "EVALUABLE" if coverage and not gaps and not invalid else "INSUFFICIENT_OBSERVATION"
            ),
            "gaps": gaps,
            "invalid_sequences": invalid,
            "stopped_sequences": stopped,
            "coverage": coverage,
            "progress_verified": False,
        }
    return result


def replay_materialization_wait(context, strategy):
    result = _replay_materialization_wait_legacy(context, strategy)
    integrity = observation_integrity(context) if context.observations else None
    reason = result["reason"]
    insufficient = reason in {
        "OBSERVATION_INVALID_OR_GAP",
        "OBSERVER_SUPERVISOR_AUDIT_OR_CHECKPOINT_NOT_VERIFIED",
    }
    # Inspect every actual sample even if the old replay stopped at an unknown gap.
    # This preserves known failures without inventing values inside that gap.
    full_since = None
    previous_at = None
    for row in context.samples:
        if row.memory_full > 10:
            if full_since is None or (previous_at is not None and row.at - previous_at > 3):
                full_since = row.at
        else:
            full_since = None
        previous_at = row.at
        if full_since is not None and row.at - full_since >= 15:
            reason, insufficient = "EXISTING_SUSTAINED_MEMORY_PROTECTION", False
            break
        if any(
            v is False
            for v in (row.observer_alive, row.supervisor_alive, row.audit_ok, row.checkpoint_ok)
        ):
            reason = "OBSERVER_SUPERVISOR_AUDIT_OR_CHECKPOINT_NOT_VERIFIED"
            insufficient = False
            break
        if (
            row.oom != context.samples[0].oom
            or row.memory_full > 20
            or row.memory_some > 20
            or row.available_bytes < 3 * 1024**3
        ):
            reason = "EXISTING_MEMORY_OOM_PROTECTION"
            insufficient = False
            break
        if (
            row.deadline_expired
            or row.approval_expired
            or row.at - context.samples[0].at >= context.maximum_seconds
        ):
            reason = "TIME_OR_APPROVAL_BUDGET"
            insufficient = False
            break
    if context.terminal_total_pause_seconds is not None:
        result["terminal_total_pause_seconds"] = context.terminal_total_pause_seconds
        result["terminal_evidence_sha256"] = context.terminal_evidence_sha256
        if (
            reason is None or insufficient
        ) and context.terminal_total_pause_seconds >= strategy.pause_budget_seconds:
            reason, insufficient = "PAYLOAD_RESOURCE_PAUSE_BUDGET", False
        if (reason is None or insufficient) and context.terminal_observed_at - context.samples[
            0
        ].at >= context.maximum_seconds:
            reason, insufficient = "TIME_OR_APPROVAL_BUDGET", False
    if (reason is None or insufficient) and (
        context.terminal_pause_seconds is not None
        and context.terminal_pause_seconds >= strategy.single_pause_seconds
    ):
        reason, insufficient = "PAYLOAD_RESOURCE_PAUSE_BUDGET", False
    if integrity:
        if (reason is None or insufficient) and any(
            r["status"] == "OBSERVED_STOP" for r in integrity.values()
        ):
            reason, insufficient = "OBSERVED_PROCESS_STOP", False
        elif any(r["status"] != "EVALUABLE" for r in integrity.values()) and (
            reason is None or insufficient
        ):
            reason, insufficient = "INSUFFICIENT_SOURCE_OBSERVATION", True
        result["source_integrity"] = integrity
    classification = (
        "INSUFFICIENT_OBSERVATION" if insufficient else ("POLICY_UNSAFE" if reason else "EVALUABLE")
    )
    result.update(
        reason=reason,
        classification=classification,
        state="UNKNOWN" if insufficient else ("HALTED" if reason else "CENSORED_PREFIX_ONLY"),
        performance_verified=False,
    )
    return result


def _replay_materialization_wait_legacy(context, strategy):
    """Replay the observed path, not a prediction of counterfactual file throughput."""
    rows = context.samples
    total = 0.0
    pause_start = None
    full_since = None
    reason = None
    for i, row in enumerate(rows):
        if any(
            v is not True
            for v in (row.observer_alive, row.supervisor_alive, row.audit_ok, row.checkpoint_ok)
        ):
            reason = "OBSERVER_SUPERVISOR_AUDIT_OR_CHECKPOINT_NOT_VERIFIED"
        elif (
            row.oom != rows[0].oom
            or row.memory_full > 20
            or row.memory_some > 20
            or row.available_bytes < 3 * 1024**3
        ):
            reason = "EXISTING_MEMORY_OOM_PROTECTION"
        elif (
            row.deadline_expired
            or row.approval_expired
            or row.at - rows[0].at >= context.maximum_seconds
        ):
            reason = "TIME_OR_APPROVAL_BUDGET"
        elif i and not 0 < row.at - rows[i - 1].at <= 3:
            reason = "OBSERVATION_INVALID_OR_GAP"
        full_since = (
            (row.at if full_since is None else full_since) if row.memory_full > 10 else None
        )
        if full_since is not None and row.at - full_since >= 15:
            reason = reason or "EXISTING_SUSTAINED_MEMORY_PROTECTION"
        if reason:
            break
        if i and rows[i - 1].phase == "PAUSED":
            total += row.at - rows[i - 1].at
        if row.phase == "PAUSED":
            pause_start = row.at if pause_start is None else pause_start
            if (
                row.at - pause_start >= strategy.single_pause_seconds
                or total >= strategy.pause_budget_seconds
            ):
                reason = "PAYLOAD_RESOURCE_PAUSE_BUDGET"
                break
        else:
            pause_start = None
    if reason is None and context.terminal_pause_seconds is not None:
        # A sampled trace can end just before the independent Observer's limit event.
        # Keep that event as timing evidence; do not manufacture post-stop recovery.
        if context.terminal_pause_seconds >= strategy.single_pause_seconds:
            reason = "PAYLOAD_RESOURCE_PAUSE_BUDGET"
    return {
        "state": "HALTED" if reason else "CENSORED_PREFIX_ONLY",
        "reason": reason,
        "observed_wait_seconds": total,
        "recording_censored": True,
        "full_payload_verified": False,
        "throughput_improvement": None,
        "final_pressure_unresolved": rows[-1].phase == "PAUSED",
    }
