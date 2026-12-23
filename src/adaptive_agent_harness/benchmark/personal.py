"""Approved local fixture adapter into existing Benchmark/SQLite/comparison contracts.

No Container policy is reused or relaxed. This trusts two pinned repository files,
uses sampled memory protection, and does not claim a network/security sandbox.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from adaptive_agent_harness.advisor.personal_watchdog import RssMemoryWatchdog, system_memory
from adaptive_agent_harness.advisor.personal_worker import (
    cleanup_personal_process,
    wait_personal_process,
)
from adaptive_agent_harness.advisor.worker_files import implementation_hash
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.incubation import (
    BenchmarkResult,
    ExperimentConditions,
    FunctionalValidation,
    Metric,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.personal_benchmark import (
    PersonalBenchmarkPlan,
    PersonalBenchmarkReceipt,
    PersonalBenchmarkState,
    PersonalRunObservation,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

TIME_FORMAT = "%U %S %M %x"


def measurement_implementation_hash(entry_name: str = "personal_entry.py") -> str:
    """Unrelated planner/provider fixes must not relabel the measurement method."""
    return content_hash(
        {p.name: _sha(p) for p in (Path(__file__), Path(__file__).with_name(entry_name))}
    )


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_plan(plan: PersonalBenchmarkPlan) -> dict[str, bytes]:
    from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
    from adaptive_agent_harness.optimizer.advisor import candidate_context

    if datetime.now(UTC) >= plan.expires_at:
        raise ValueError("PERSONAL_BENCHMARK_EXPIRED")
    if plan.implementation_sha256 != implementation_hash():
        raise ValueError("PERSONAL_BENCHMARK_IMPLEMENTATION_CHANGED")
    for path, digest in (
        (plan.python_executable, plan.python_sha256),
        (plan.time_executable, plan.time_sha256),
    ):
        p = Path(path)
        no_symlink_ancestors(p)
        if not p.is_file() or not os.access(p, os.X_OK) or _sha(p) != digest:
            raise ValueError("PERSONAL_BENCHMARK_RUNTIME_CHANGED")
    if not set(plan.cpu_affinity) <= os.sched_getaffinity(0):
        raise ValueError("PERSONAL_BENCHMARK_AFFINITY_UNAVAILABLE")
    if system_memory()[0] < plan.mem_available_bytes:
        raise ValueError("PERSONAL_BENCHMARK_HOST_MEMORY_PRESSURE")
    files = {}
    for name, digest in plan.source_files.items():
        raw, _ = read_regular(Path(plan.source_root), name, 65536, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("PERSONAL_BENCHMARK_SOURCE_CHANGED")
        files[name] = raw
    workload = json.loads(files["workload.json"])
    if workload["jobs"] != 32 or workload["rounds"] != 1000:
        raise ValueError("PERSONAL_BENCHMARK_WORK_CHANGED")
    agent = AgentAnalyzer().analyze(
        plan.source_root,
        agent_id=plan.agent.agent_id,
        operational_requirements=plan.agent.requirements,
        include_requirement_analysis=True,
    )
    if agent.source.content_sha256 != plan.agent.source.content_sha256:
        raise ValueError("PERSONAL_BENCHMARK_AGENT_FINGERPRINT_CHANGED")
    core = candidate_context(
        agent, plan.target, {plan.harness.harness_id: plan.harness.resource_limits}
    )
    if any(c.compatibility != "FIT" or c.resource_policy != "PASS" for c in core.candidates):
        raise ValueError("PERSONAL_BENCHMARK_CORE_FIT_PASS_REQUIRED")
    return files


def expected_output(files: dict[str, bytes]) -> bytes:
    workload = json.loads(files["workload.json"])
    return (
        json.dumps(
            {"completed_hashes": 32000, "digest": workload["expected_digest"]}, sort_keys=True
        )
        + "\n"
    ).encode()


def entry_name(plan) -> str:
    return (
        "parallel_entry.py"
        if plan.operation == "PERSONAL_PARALLEL_CPU_BENCHMARK"
        else "personal_entry.py"
    )


def command(plan: PersonalBenchmarkPlan) -> list[str]:
    entry = Path(__file__).with_name(entry_name(plan))
    return [
        plan.time_executable,
        "-f",
        TIME_FORMAT,
        "-o",
        "usage.txt",
        "--",
        plan.python_executable,
        "-I",
        "-S",
        "-B",
        str(entry),
    ]


def validate_parallel_observations(raw, plan):
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) != 32:
        raise ValueError("PARALLEL_TELEMETRY_INVALID")
    keys = {"pid", "cpu", "affinity", "rss_bytes", "swap_bytes", "lifetime_peak_rss_bytes"}
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != keys
            or any(type(row[k]) is not int or row[k] < 0 for k in keys - {"affinity"})
            or row["pid"] <= 0
            or row["cpu"] not in plan.cpu_affinity
            or row["affinity"] != sorted(plan.cpu_affinity)
        ):
            raise ValueError("PARALLEL_TELEMETRY_INVALID")
    if len({row["pid"] for row in rows}) != plan.parallelism.workers:
        raise ValueError("PARALLEL_WORKER_COUNT_UNOBSERVED")
    return hashlib.sha256(raw).hexdigest()


class BenchmarkBackend(Protocol):
    def run(
        self, plan: PersonalBenchmarkPlan, directory: Path, files: dict[str, bytes]
    ) -> PersonalRunObservation: ...


class LocalCPUBackend:
    def run(
        self, plan: PersonalBenchmarkPlan, directory: Path, files: dict[str, bytes]
    ) -> PersonalRunObservation:
        guard = RssMemoryWatchdog(plan)  # Same structural memory budget; no Laya/model permission.
        guard.create()
        for name, raw in files.items():
            _write(directory / name, raw)
            (directory / name).chmod(0o444)
        _write(
            directory / "execution.json",
            json.dumps(
                {"cpu_affinity": plan.cpu_affinity}
                | ({"workers": plan.parallelism.workers} if hasattr(plan, "parallelism") else {})
            ).encode(),
        )
        process = None
        started = time.monotonic()
        terminal = {}
        error = None
        try:
            with (
                os.fdopen(
                    os.open(
                        directory / "stdout",
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                    ),
                    "wb",
                ) as out,
                os.fdopen(
                    os.open(
                        directory / "stderr",
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                    ),
                    "wb",
                ) as err,
            ):
                process = subprocess.Popen(
                    command(plan),
                    cwd=directory,
                    env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                    umask=0o077,
                )
                guard.process = process
                guard.attach(process.pid)
                terminal = wait_personal_process(process, guard, plan.timeout_seconds)
        except (OSError, ValueError, RuntimeError):
            error = "OBSERVATION_FAILED" if process is not None else "EXECUTION_FAILED"
        finally:
            wall = max(time.monotonic() - started, 1e-9)
            cleaned = cleanup_personal_process(
                process, guard, time.monotonic() + plan.cleanup_seconds
            )
        cpu = peak = None
        try:
            usage, _ = read_regular(directory, "usage.txt", 4096, reject_hardlinks=True)
            user, system, rss, code = usage.decode("ascii").strip().splitlines()[-1].split()
            cpu = float(user) + float(system)
            peak = int(rss) * 1024
            if not math.isfinite(cpu) or cpu < 0 or peak <= 0 or int(code) != process.returncode:
                raise ValueError
        except (OSError, ValueError, IndexError, AttributeError):
            cpu = peak = None
            error = error or "RESOURCE_USAGE_UNKNOWN"
        output = None
        matches = False
        try:
            raw, _ = read_regular(directory, "stdout", plan.max_output_bytes, reject_hardlinks=True)
            output = hashlib.sha256(raw).hexdigest()
            matches = raw == expected_output(files)
        except (OSError, ValueError):
            pass
        parallel_hash = None
        if hasattr(plan, "parallelism") and matches:
            try:
                telemetry, _ = read_regular(
                    directory, "worker-observations.json", 65536, reject_hardlinks=True
                )
                parallel_hash = validate_parallel_observations(telemetry, plan)
            except (OSError, ValueError, TypeError, KeyError):
                error = error or "OUTPUT_INVALID"
        if not cleaned:
            error = "CLEANUP_FAILED"
        elif terminal.get("timeout"):
            error = "TIMEOUT"
        elif terminal.get("memory_threshold_exceeded"):
            error = "MEMORY_EXCEEDED"
        elif process is not None and process.returncode != 0:
            error = error or "EXECUTION_FAILED"
        elif not matches:
            error = error or "OUTPUT_INVALID"
        _write(directory / "monitoring.json", json.dumps(guard.observation(), default=str).encode())
        return PersonalRunObservation(
            evidence="MEASURED",
            exit_code=process.returncode if process else None,
            wall_seconds=wall,
            cpu_seconds_final=cpu,
            lifetime_peak_rss_bytes=peak,
            sampled_peak_rss_swap_bytes=guard.data["peak_tree_rss_plus_swap_bytes"],
            timed_out=bool(terminal.get("timeout")),
            monitoring_verified=guard.data["monitoring_verified"]
            and not guard.data.get("termination_reason")
            and error != "OBSERVATION_FAILED",
            cleanup_verified=cleaned,
            output_matches=matches,
            output_sha256=output,
            parallel_evidence_sha256=parallel_hash,
            error_code=error,
        )


def benchmark_result(
    plan: PersonalBenchmarkPlan,
    observation: PersonalRunObservation,
    run_id,
    repetition: int,
    warmup: bool,
) -> BenchmarkResult:
    evidence = observation.evidence
    passed = (
        observation.exit_code == 0
        and not observation.timed_out
        and observation.error_code is None
        and observation.output_matches
        and observation.cleanup_verified
        and observation.monitoring_verified
    )
    values = (
        ("wall_clock", observation.wall_seconds, "s"),
        ("cpu_seconds", observation.cpu_seconds_final, "s"),
        ("peak_memory_bytes", observation.lifetime_peak_rss_bytes, "bytes"),
        ("sampled_rss_swap_peak", observation.sampled_peak_rss_swap_bytes, "bytes"),
        ("throughput", 32000 / observation.wall_seconds if passed else None, "hashes/s"),
        ("error_rate", float(not passed), "fraction"),
        ("timeout", float(observation.timed_out), "count"),
    )
    return BenchmarkResult(
        run_id=run_id,
        agent_id=plan.agent.agent_id,
        agent_source_sha256=plan.agent.source.content_sha256,
        harness_id=plan.harness.harness_id,
        harness_sha256=content_hash(plan.harness.model_dump(mode="json")),
        host=plan.host,
        target=plan.target,
        execution_evidence=evidence,
        conditions=ExperimentConditions(
            environment_sha256=content_hash(
                {
                    "python": plan.python_sha256,
                    "time": plan.time_sha256,
                    "method": "personal-fixed-cpu-v1",
                    "implementation": measurement_implementation_hash(entry_name(plan)),
                }
            ),
            input_sha256=plan.source_files["workload.json"],
            evaluator_sha256=content_hash(
                {
                    "validator": "exact-fixed-hash-work-v1",
                    "completed_hashes": 32000,
                    "timing": "end-to-end-process-batch",
                    "cpu": "GNU-time-user-plus-system-0.01s",
                    "p95": "nearest-rank-across-repetitions",
                    "entry_sha256": _sha(Path(__file__).with_name(entry_name(plan))),
                }
            ),
            seed=0,
            repetition=repetition,
            warmup=warmup,
            execution_mode="PYTHON",
            notes=(
                "TRUSTED_PERSONAL_FIXTURE_NOT_MANAGED_SANDBOX",
                "RAM watchdog is sampled; CPU affinity is not quota; batch latency, not per-job latency",
            ),
        ),
        metrics=tuple(
            Metric(
                name=n,
                value=v,
                unit=u,
                evidence=evidence if v is not None else "UNVERIFIED",
                source="personal-fixed-cpu-v1:" + n,
                run_id=run_id,
            )
            for n, v, u in values
        ),
        functional_validation=FunctionalValidation(
            status="PASS" if passed else "FAIL",
            test_result_references=("fixed-hash-work:exact-output-and-safety",),
            quality_degraded=known(False, "exact same pinned output oracle", evidence)
            if passed and plan.reference_benchmark_id
            else {},
            compared_to_benchmark_id=plan.reference_benchmark_id,
        ),
    )


class PersonalBenchmarkRunner:
    def __init__(self, backend: BenchmarkBackend | None = None) -> None:
        self.backend = backend or LocalCPUBackend()

    def run(
        self, plan: PersonalBenchmarkPlan, approval: IntegrationApproval
    ) -> PersonalBenchmarkState:
        plan = PersonalBenchmarkPlan.model_validate_json(plan.model_dump_json())
        approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
        if (
            approval.action != IntegrationAction.EXECUTE
            or approval.status != "APPROVED"
            or approval.subject_sha256 != plan.digest
            or datetime.now(UTC) >= approval.expires_at
        ):
            raise ValueError("PERSONAL_BENCHMARK_EXECUTE_APPROVAL_REQUIRED")
        files = verify_plan(plan)
        output = Path(plan.output_root)
        no_symlink_ancestors(output)
        output.mkdir(mode=0o700, parents=False, exist_ok=False)
        _write(output / "execution.once", plan.digest.encode())
        deadline = time.monotonic() + plan.batch_timeout_seconds
        with SQLiteHarnessStateStore(output / "benchmark.sqlite") as store:
            state = PersonalBenchmarkState(
                plan_sha256=plan.digest, approval_id=approval.approval_id
            )
            for i in range(plan.warmups + plan.repetitions):
                if time.monotonic() + plan.timeout_seconds + plan.cleanup_seconds > deadline:
                    raise ValueError("PERSONAL_BENCHMARK_BATCH_DEADLINE")
                if (
                    min(
                        (approval.expires_at - datetime.now(UTC)).total_seconds(),
                        (plan.expires_at - datetime.now(UTC)).total_seconds(),
                    )
                    < plan.timeout_seconds + plan.cleanup_seconds
                ):
                    raise ValueError("PERSONAL_BENCHMARK_APPROVAL_EXPIRING")
                event = SessionEvent(
                    sequence=len(state.reports.audit) + 1,
                    kind="REQUEST",
                    subject_sha256=plan.digest,
                    approval_reference=approval.approval_id,
                )
                state = state.model_copy(
                    update={"reports": SessionAudit(audit=(*state.reports.audit, event))}
                )
                store.save(state, operation="CHECKPOINT")  # Never replay a RUNNING reservation.
                current_files = verify_plan(plan)
                if current_files != files:
                    raise ValueError("PERSONAL_BENCHMARK_SOURCE_CHANGED")
                run_id = uuid4()
                directory = output / str(run_id)
                directory.mkdir(mode=0o700)
                try:
                    observation = self.backend.run(plan, directory, files)
                except (ValueError, OSError, RuntimeError):
                    event = SessionEvent(
                        sequence=len(state.reports.audit) + 1,
                        kind="ERROR",
                        subject_sha256=plan.digest,
                    )
                    state = state.model_copy(
                        update={
                            "status": "FAILED",
                            "reports": SessionAudit(audit=(*state.reports.audit, event)),
                        }
                    )
                    store.save(state, operation="CHECKPOINT")
                    _write(
                        directory / "failure-receipt.json",
                        json.dumps(
                            {
                                "status": "BLOCKED",
                                "stage": "BACKEND",
                                "execution_started": "UNKNOWN",
                                "run_id": str(run_id),
                                "approval_id": str(approval.approval_id),
                                "plan_sha256": plan.digest,
                                "safe_error": "BACKEND_FAILED",
                                "automatic_retry": False,
                            }
                        ).encode(),
                    )
                    raise
                result = benchmark_result(
                    plan, observation, run_id, max(1, i - plan.warmups + 1), i < plan.warmups
                )
                receipt = PersonalBenchmarkReceipt(
                    run_id=run_id,
                    approval_id=approval.approval_id,
                    plan_sha256=plan.digest,
                    observation=observation,
                    benchmark=result,
                )
                failed = result.functional_validation.status != "PASS"
                event = SessionEvent(
                    sequence=len(state.reports.audit) + 1,
                    kind="ERROR" if failed else "RESPONSE",
                    subject_sha256=plan.digest,
                    result_sha256=content_hash(receipt.model_dump(mode="json")),
                    approval_reference=approval.approval_id,
                )
                state = state.model_copy(
                    update={
                        "receipts": (*state.receipts, receipt),
                        "reports": SessionAudit(audit=(*state.reports.audit, event)),
                        "status": "FAILED" if failed else "RUNNING",
                    }
                )
                store.save(state, operation="CHECKPOINT")
                try:
                    _write(directory / "receipt.json", receipt.model_dump_json(indent=2).encode())
                except OSError:
                    event = SessionEvent(
                        sequence=len(state.reports.audit) + 1,
                        kind="ERROR",
                        subject_sha256=plan.digest,
                        result_sha256=content_hash(receipt.model_dump(mode="json")),
                    )
                    state = state.model_copy(
                        update={
                            "status": "FAILED",
                            "reports": SessionAudit(audit=(*state.reports.audit, event)),
                        }
                    )
                    store.save(state, operation="CHECKPOINT")
                    raise
                if failed:
                    return state
            state = state.model_copy(update={"status": "COMPLETED"})
            store.save(state, operation="CHECKPOINT")
            return state


def summarize_batch(state: PersonalBenchmarkState) -> dict:
    runs = [r for r in state.receipts if not r.benchmark.conditions.warmup]
    times = sorted(r.observation.wall_seconds for r in runs)
    return {
        "evidence": sorted({r.observation.evidence for r in runs}),
        "repetitions": len(runs),
        "latency_scope": "end-to-end-fixed-work-batch",
        "mean_seconds": statistics.mean(times) if times else None,
        "p50_seconds": statistics.median(times) if times else None,
        "p95_seconds": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        "stdev_seconds": statistics.stdev(times) if len(times) > 1 else None,
        "success_rate": sum(r.benchmark.functional_validation.status == "PASS" for r in runs)
        / len(runs)
        if runs
        else None,
        "timeouts": sum(r.observation.timed_out for r in runs),
        "warmups": len(state.receipts) - len(runs),
    }
