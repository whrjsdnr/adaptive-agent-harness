"""BaselineRunner-compatible host admission for the existing CandidateExecutor.

Every repetition needs its own reviewed ticket; candidate approval is not Docker
execution authority. No ticket creation, direct runtime call, or operating promotion.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts import AgentProfile, HostProfile, TargetProfile
    from adaptive_agent_harness.contracts.adaptation import (
        ApprovedCandidateRequest,
        ExecutableCandidatePlan,
        ExperimentOutcome,
        IncubationReport,
    )
    from adaptive_agent_harness.contracts.runtime import BaselineResult, ExecutionApproval
    from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
    from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
import time
from pathlib import Path
from threading import Lock

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.integration import IntegratedExecutionRequest, OnboardedAgent
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import validate_patch
from adaptive_agent_harness.orchestration.incubation import CandidateExecutor
from adaptive_agent_harness.porting.manager import CandidatePackage, validate_candidate_data


class ExecutionReconciliationRequired(RuntimeError):
    """Abort the whole adaptation session; do not hide an unknown external effect."""


class HostBaselineRunner:
    def __init__(
        self,
        platform: IntegratedHarnessPlatform,
        tickets: tuple[IntegratedExecutionRequest, ...],
        *,
        availability: Callable[[], HostResourceAvailability],
        stop_on_failed_run: bool = False,
    ) -> None:
        self.platform, self.availability = platform, availability
        if type(stop_on_failed_run) is not bool:
            raise ValueError("INVALID_FAILURE_STOP_POLICY")
        self.stop_on_failed_run = stop_on_failed_run
        self.tickets = tuple(
            IntegratedExecutionRequest.model_validate_json(t.model_dump_json()) for t in tickets
        )
        if len(self.tickets) > 200 or len({t.context.run_id for t in self.tickets}) != len(
            self.tickets
        ):
            raise ValueError("DUPLICATE_OR_EXCESSIVE_RUN_TICKETS")
        self._used = set()
        self._lock = Lock()

    def run(
        self,
        package: Path,
        *,
        approval: ExecutionApproval,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        plan: BaselinePlan,
        bindings: dict[str, str] | None = None,
        max_total_seconds: float | None = None,
        run_id: UUID | None = None,
    ) -> tuple[BaselineResult, ...]:
        if bindings or run_id is not None:
            raise ValueError("HOST_RUNNER_UNSUPPORTED_BINDINGS")
        if not self._lock.acquire(blocking=False):
            raise ValueError("HOST_BASELINE_ALREADY_RUNNING")
        try:
            return self._run(package, approval, agent, host, target, plan, max_total_seconds)
        finally:
            self._lock.release()

    def _run(self, package, approval, agent, host, target, plan, max_total_seconds):
        from adaptive_agent_harness.orchestration.baseline import integrate

        spec, _, _ = integrate(package, approval, agent, host, target, {})
        manifest_sha = hashlib.sha256((package / "manifest.json").read_bytes()).hexdigest()
        # Resolve the ENTIRE batch before any execution. Missing approval cannot leave
        # an unexpectedly partial experiment or be replaced with an automatic grant.
        selected = []
        for index in range(plan.warmups + plan.repetitions):
            warmup = index < plan.warmups
            repetition = index + 1 if warmup else index - plan.warmups + 1
            slot = BaselinePlan.model_validate(
                {
                    **plan.model_dump(),
                    "repetitions": 1,
                    "warmups": 0,
                    "measurement_repetition": repetition,
                    "measurement_warmup": warmup,
                }
            )
            matches = [
                t
                for t in self.tickets
                if t.context.run_id not in self._used
                and t not in selected
                and t.context.package_sha256 == manifest_sha
                and content_hash(t.runtime_approval.execution.model_dump(mode="json"))
                == content_hash(approval.model_dump(mode="json"))
                and content_hash(t.baseline_plan.model_dump(mode="json"))
                == content_hash(slot.model_dump(mode="json"))
            ]
            if len(matches) != 1:
                raise ValueError("EXACT_EXECUTION_TICKET_REQUIRED")
            matches[0].require_execution()
            selected.append(matches[0])
        if not 1 <= len(selected) <= 200:
            raise ValueError("EXPERIMENT_RUN_BUDGET_INVALID")
        if max_total_seconds is not None and not 0 < max_total_seconds <= 86400:
            raise ValueError("EXPERIMENT_TIME_BUDGET_INVALID")
        seconds = (
            max_total_seconds
            if max_total_seconds is not None
            else min(
                86400,
                1
                + sum(
                    t.baseline_plan.timeout_seconds + t.baseline_plan.build_timeout_seconds + 30
                    for t in selected
                ),
            )
        )
        deadline = time.monotonic() + seconds
        results = []
        for ticket in selected:
            # Never start an approved fixed-duration trial when the remaining
            # session cannot cover build/run/cleanup. Do not silently change its plan.
            needed = (
                ticket.baseline_plan.build_timeout_seconds
                + ticket.baseline_plan.timeout_seconds
                + 30
            )
            if time.monotonic() + needed > deadline:
                break
            if spec.harness_id not in self.platform._registrations:
                self._register_derived(package, spec, ticket)
            self._used.add(ticket.context.run_id)  # Failure consumes the local attempt too.
            self.platform.submit(ticket)
            selected_request = self.platform.dispatch_next(
                availability=self.availability(), expected_run_id=ticket.context.run_id
            )
            if selected_request is None:
                # No process started. Keep the approved request queued; do not spin
                # until timeout or infer resource availability.
                raise ExecutionReconciliationRequired("HOST_ADMISSION_DEFERRED")
            while True:
                receipt = self.platform.poll(ticket.context.run_id)
                if receipt is not None:
                    results.append(receipt.result)
                    break
                state = self.platform.host.observe_request(
                    self.platform._runs[ticket.context.run_id].queue_request.request_id
                )
                if state.runtime and state.runtime.state == "UNKNOWN":
                    raise ExecutionReconciliationRequired("EXECUTION_OUTCOME_UNKNOWN")
                if time.monotonic() >= deadline:
                    self.platform.cancel(ticket.context.run_id)
                    raise ExecutionReconciliationRequired("EXPERIMENT_BUDGET_EXHAUSTED")
                time.sleep(0.02)
            if receipt.result.runtime.cleanup_errors:
                raise ExecutionReconciliationRequired("EXPERIMENT_CLEANUP_UNCONFIRMED")
            if self.stop_on_failed_run and not ExperimentEvaluator.complete(receipt.result):
                # The receipt is already durable. Explicit review requires stopping
                # the whole batch, not retrying or turning an incomplete batch into success.
                raise ExecutionReconciliationRequired("APPROVED_TRIAL_FAILED")
        return tuple(results)

    def _register_derived(self, package, spec, ticket):
        originals = [
            r
            for r in self.platform._registrations.values()
            if r.context.agent_id == spec.agent_id
            and r.context.harness_id == spec.parent_harness_id
            and r.context.source_sha256 == spec.agent_source_sha256
            and r.context.target_profile_sha256 == ticket.context.target_profile_sha256
        ]
        if len(originals) != 1 or ticket.context.candidate_id is None:
            raise ValueError("REGISTERED_CANDIDATE_PARENT_REQUIRED")
        parent = originals[0]
        context = ticket.context.model_copy(
            update={
                "run_id": None,
                "execution_approval_id": None,
                "candidate_id": None,
                "execution_status": "PLANNED",
            }
        )
        derived = OnboardedAgent.model_validate(
            {
                **parent.model_dump(),
                "context": context,
                "specification": spec,
                "package_directory": str(package),
            }
        )
        self.platform.register(derived)


class ReviewedCandidatePorting:
    """Use immutable packages already produced by PortingManager for exact review.

    CandidateExecutor still compares every field to the approved structured patch.
    Rebuilding after review would change the manifest and invalidate the ticket.
    """

    def __init__(self, packages: dict[UUID, CandidatePackage]) -> None:
        self.packages = dict(packages)

    def materialize(
        self,
        plan: ExecutableCandidatePlan,
        baseline: Path,
        *,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        **kwargs,
    ) -> CandidatePackage:
        builder = ContainerHarnessBuilder()
        original = builder.verify(baseline)
        if original.specification_sha256 != plan.experiment.baseline.harness_sha256:
            raise ValueError("BASELINE_PACKAGE_MISMATCH")
        original_spec = ContainerHarnessSpecification.model_validate_json(
            (baseline / "harness.yaml").read_bytes()
        )
        binding = builder.data_binding(baseline, original_spec)
        validate_patch(
            plan.patch,
            original_spec,
            kwargs["runtime_plan"],
            agent,
            target,
            buffer_records=binding.specification.limits.buffer_records if binding else None,
        )
        try:
            package = self.packages[plan.candidate.candidate_id]
        except KeyError:
            raise ValueError("CANDIDATE_PACKAGE_REVIEW_REQUIRED") from None
        if not isinstance(package, CandidatePackage):
            raise ValueError("REVIEWED_CANDIDATE_PACKAGE_REQUIRED")
        validate_candidate_data(plan, binding, package.prepared_data)
        manifest = ContainerHarnessBuilder().verify(package.directory)
        spec = ContainerHarnessSpecification.model_validate_json(
            (package.directory / "harness.yaml").read_bytes()
        )
        if (
            spec != package.specification
            or spec.harness_id != plan.candidate.resulting_harness_id
            or spec.agent_source_sha256 != agent.source.content_sha256
            or spec.input_fingerprints["target"] != content_hash(target.model_dump(mode="json"))
            or spec.input_fingerprints["host"] != content_hash(host.model_dump(mode="json"))
            or manifest.specification_sha256
            != hashlib.sha256((package.directory / "harness.yaml").read_bytes()).hexdigest()
        ):
            raise ValueError("CANDIDATE_PACKAGE_FINGERPRINT_MISMATCH")
        return package


class PlatformExperimentStore:
    """Immutable existing JSON store plus validated SQLite references.

    A DB failure leaves an unindexed immutable result for manual reconciliation;
    it never deletes experimental evidence or advertises a successful publication.
    """

    def __init__(self, platform: IntegratedHarnessPlatform, directory: Path) -> None:
        from adaptive_agent_harness.storage.experiments import JsonExperimentStore

        self.platform, self.json = platform, JsonExperimentStore(directory)

    def save(self, record: ExperimentOutcome | IncubationReport) -> Path:
        path = self.json.save(record)
        return self.platform.record_experiment(record, path)


# The planner/evaluator/iteration engine is unchanged. This adapter only tightens
# the input provenance at the existing execution boundary.
class HostCandidateExecutor(CandidateExecutor):
    def __init__(
        self,
        platform: IntegratedHarnessPlatform,
        runner: HostBaselineRunner,
        porting: ReviewedCandidatePorting,
        store: PlatformExperimentStore,
    ) -> None:
        super().__init__(
            runner, porting, store, evaluator=ExperimentEvaluator(require_resource_evidence=True)
        )
        self.platform = platform

    def execute(
        self, request: ApprovedCandidateRequest, *, baseline: Sequence[BaselineResult], **kwargs
    ) -> ExperimentOutcome:
        records = tuple(baseline)
        verified = self.platform.baseline_results(tuple(r.runtime.run_id for r in records))
        if verified != records:
            raise ValueError("BASELINE_HOST_RECEIPT_MISMATCH")
        if kwargs.get("comparison_baseline") is not None:
            comparison = tuple(kwargs["comparison_baseline"])
            if (
                self.platform.baseline_results(tuple(r.runtime.run_id for r in comparison))
                != comparison
            ):
                raise ValueError("COMPARISON_BASELINE_RECEIPT_MISMATCH")
        return super().execute(request, baseline=records, **kwargs)
