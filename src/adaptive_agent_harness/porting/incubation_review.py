"""Static preparation for real incubation; no approval issuance or runtime calls.

The existing Planner, PortingManager and Host runner remain the only planning,
packaging and execution paths. A new baseline must precede a candidate review.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.benchmark.bottleneck import BottleneckAnalyzer
from adaptive_agent_harness.benchmark.comparison import signature
from adaptive_agent_harness.contracts.adaptation import NumericConfiguration
from adaptive_agent_harness.contracts.integration import OnboardedAgent
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionReceipt
from adaptive_agent_harness.contracts.optimization import ComparisonPolicy, ExperimentBudget
from adaptive_agent_harness.contracts.runtime import BaselinePlan, BaselineResult, ExecutionApproval
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner, HypothesisGenerator
from adaptive_agent_harness.orchestration.incubation import baseline_context
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.execution_review import prepare_execution_review
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def read_baseline(db: Path, run_ids: tuple[UUID, ...]):
    """Read/verify existing records without resume, migration, or daemon access."""
    if not run_ids or len(set(run_ids)) != len(run_ids):
        raise ValueError("BASELINE_RUN_IDS_INVALID")
    with SQLiteHarnessStateStore(db, read_only=True) as store:
        state = store.load()
    if state is None or state.payload_kind != "REAL_PLATFORM_V1" or state.host.reservations:
        raise ValueError("TERMINATED_REAL_BASELINE_REQUIRED")
    rows = {row.execution.context.run_id: row for row in state.runs}
    results = []
    for run_id in run_ids:
        row = rows.get(run_id)
        if row is None or not row.receipt_path or not row.receipt_sha256:
            raise ValueError("BASELINE_RECEIPT_REQUIRED")
        raw = IntegratedHarnessPlatform._receipt_bytes(Path(row.receipt_path))
        receipt = ManagedExecutionReceipt.model_validate_json(raw)
        if (
            hashlib.sha256(raw).hexdigest() != row.receipt_sha256
            or receipt.approval != row.execution.runtime_approval
            or receipt.result.benchmark != row.benchmark
            or not row.approval_consumed
        ):
            raise ValueError("BASELINE_RECEIPT_BINDING_MISMATCH")
        results.append(receipt.result)
    return state, tuple(results)


def require_comparable_baseline(
    record: OnboardedAgent, results: tuple[BaselineResult, ...], *, minimum: int = 3
) -> None:
    baseline_context(
        Path(record.package_directory), results, record.agent, record.host, record.target
    )
    measured = [r for r in results if not r.benchmark.conditions.warmup]
    if len(measured) < minimum or len({signature(r.benchmark) for r in results}) != 1:
        raise ValueError("BASELINE_COMPARABILITY_OR_REPETITIONS")
    if any(
        r.benchmark.execution_evidence != "MEASURED"
        or not ExperimentEvaluator.complete(r)
        or not r.runtime.termination_confirmed
        or r.runtime.limits_verified.value is not True
        for r in results
    ):
        raise ValueError("BASELINE_QUALITY_OR_TERMINATION_UNCONFIRMED")


def plan_observed_candidates(
    record: OnboardedAgent,
    results: tuple[BaselineResult, ...],
    *,
    configurations: tuple[NumericConfiguration, ...] = (),
    max_latency_seconds: float,
    policy: ComparisonPolicy,
    budget: ExperimentBudget,
):
    """Measured evidence only. Unsupported hypotheses remain absent, never fabricated."""
    require_comparable_baseline(record, results, minimum=policy.min_repetitions)
    first = next(r for r in results if not r.benchmark.conditions.warmup)
    findings = BottleneckAnalyzer().analyze(
        [r.benchmark for r in results],
        runtimes=[r.runtime for r in results],
        max_latency_seconds=max_latency_seconds,
    )
    proposals = HypothesisGenerator().generate(
        first.benchmark,
        findings,
        record.specification,
        first.plan,
        configurations=configurations,
    )
    plans, rejected = [], []
    for hypothesis, patch in proposals:
        try:
            plan = CandidatePlanner().plan(
                hypothesis,
                patch,
                baseline=first.benchmark,
                baseline_run_ids=tuple(r.runtime.run_id for r in results),
                specification=record.specification,
                runtime_plan=first.plan,
                agent=record.agent,
                target=record.target,
                budget=budget,
                policy=policy,
                repetitions=policy.min_repetitions,
                warmups=1,
            )
        except ValueError as exc:
            # Fixed planner codes only; never persist arbitrary source/credential contents.
            code = str(exc)
            rejected.append(
                {"field": patch.field, "reason": code if code.isupper() else "PLAN_REJECTED"}
            )
        else:
            plans.append(plan)
    return tuple(plans), findings, tuple(rejected)


def prepare_trial_batch(
    record: OnboardedAgent,
    plan: BaselinePlan,
    *,
    output: Path,
    docker_sha256: str,
    image_id: str,
    candidate_id: UUID | None = None,
    execution_approval: ExecutionApproval | None = None,
):
    """All repetitions share one exact execution approval; all grants stay REQUESTED."""
    tickets = []
    for index in range(plan.warmups + plan.repetitions):
        warmup = index < plan.warmups
        slot = BaselinePlan.model_validate(
            {
                **plan.model_dump(),
                "warmups": 0,
                "repetitions": 1,
                "measurement_warmup": warmup,
                "measurement_repetition": index + 1 if warmup else index - plan.warmups + 1,
            }
        )
        ticket = prepare_execution_review(
            record,
            slot,
            output_directory=output / f"run-{index}",
            docker_sha256=docker_sha256,
            base_image_id=image_id,
            allow_shared_user_namespace=True,
            candidate_id=candidate_id,
            execution_approval=execution_approval,
        )
        execution_approval = ticket.runtime_approval.execution
        tickets.append(ticket)
    return tuple(tickets)


def trial_commands(record: OnboardedAgent, ticket, *, docker_binary: str):
    """Render create through the same Docker adapter method used by real execution."""
    docker = DockerCLI(binary=docker_binary)
    docker.additional_labels = {
        "aah.context": ticket.context.digest,
        "aah.package": ticket.context.package_sha256,
        "aah.specification": ticket.context.harness_specification_sha256,
    }
    prefix = [docker_binary, "--host", docker.endpoint]
    name = f"aah-{ticket.context.run_id}"
    tag = f"adaptive-baseline:{ticket.context.run_id}"
    return {
        "build": prefix
        + [
            "build",
            "--pull=false",
            "--force-rm",
            "--network",
            "none",
            "--platform",
            record.specification.container_platform.value,
            "--tag",
            tag,
            ".",
        ],
        "build_cwd": record.package_directory,
        "create": prefix
        + docker.create_arguments(name, "<locally-built-exact-image-id>", record.specification, {}),
        "start": prefix + ["start", "--attach", name],
        "wait": prefix + ["wait", name],
        "stop_if_needed": prefix + ["stop", "--time", "1", name],
        "kill_if_stop_fails": prefix + ["kill", name],
        "remove_container": prefix + ["rm", "--force", "--volumes", name],
        "remove_image_tag": prefix + ["image", "rm", tag],
    }


def measured_summary(results: tuple[BaselineResult, ...], *, completed_units: int):
    """Derived end-to-end throughput; never edit receipt metrics or invent CPU/peak RAM."""
    if type(completed_units) is not int or completed_units <= 0:
        raise ValueError("COMPLETED_UNITS_INVALID")
    rows = []
    for result in results:
        r, b = result.runtime, result.benchmark
        if b.execution_evidence != "MEASURED":
            raise ValueError("MEASURED_RECEIPT_REQUIRED")
        complete = ExperimentEvaluator.complete(result)
        try:
            output = json.loads(r.stdout)
            units_verified = (
                complete
                and isinstance(output, dict)
                and type(output.get("completed_hashes")) is int
                and output["completed_hashes"] == completed_units
            )
        except (ValueError, TypeError):
            units_verified = False
        metrics = {m.name: m.value for m in b.metrics if m.evidence == "MEASURED"}
        rows.append(
            {
                "run_id": str(r.run_id),
                "warmup": b.conditions.warmup,
                "workload_sha256": b.conditions.input_sha256,
                "environment_sha256": b.conditions.environment_sha256,
                "wall_seconds": r.wall_seconds,
                "cpu_seconds_final": metrics.get("cpu_seconds"),
                "cpu_seconds_observed_lower_bound": r.cpu_seconds_observed,
                "ram_lifetime_peak_bytes": metrics.get("memory_peak"),
                "ram_sample_max_bytes": max(r.memory_bytes_samples, default=None),
                "completed_units": completed_units if units_verified else None,
                "throughput_units_per_second": completed_units / r.wall_seconds
                if units_verified and r.wall_seconds and r.wall_seconds > 0
                else None,
                "amortized_latency_seconds_per_unit": r.wall_seconds / completed_units
                if units_verified and r.wall_seconds is not None
                else None,
                "latency_scope": "process wall time / fixed units, not per-operation latency",
                "execution_error_rate": None
                if r.exit_code.value is None
                else float(r.exit_code.value != 0),
                "exit_code": r.exit_code.value,
                "timeout": r.timed_out,
                "oom": r.oom_killed.value,
                "functional_status": b.functional_validation.status,
                "termination_confirmed": r.termination_confirmed,
                "cleanup_verified": r.cleanup_verified,
            }
        )
    return rows
