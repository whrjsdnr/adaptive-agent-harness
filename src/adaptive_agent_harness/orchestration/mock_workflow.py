"""Caller-driven Phase 7G composition, with inert handles and virtual time only."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine
from adaptive_agent_harness.contracts import OperationalRequirements, ResourceLimits, TargetProfile
from adaptive_agent_harness.contracts.connections import ConnectionBinding, MockConnectionValidation
from adaptive_agent_harness.contracts.mock_workflow import (
    MockHarnessBehavior,
    MockWorkflowContext,
    MockWorkflowEvent,
    MockWorkflowPlan,
    MockWorkflowRequest,
    MockWorkflowReview,
    MockWorkflowSnapshot,
    fingerprint,
)
from adaptive_agent_harness.contracts.reporting import ReportSourceIdentity
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.security_report import SOCBinding, SOCObservation
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.reporting import (
    CentralReportCollector,
    PeriodicReportScheduler,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.soc_runtime import MockSOCAdapter
from adaptive_agent_harness.runtime.report_transport import InMemoryReportTransport
from adaptive_agent_harness.storage.reporting import MemorySecurityReportStore

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.mock_optimization import MockOptimizationResult


class VirtualWorkflowClock:
    def __init__(self, start: datetime):
        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError("AWARE_VIRTUAL_CLOCK_REQUIRED")
        self._now = start.astimezone(UTC)
        self._persistence_guard = None

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: int) -> None:
        if self._persistence_guard is not None:
            self._persistence_guard()
        if type(seconds) is not int or not 0 <= seconds <= 86400:
            raise ValueError("INVALID_VIRTUAL_CLOCK_ADVANCE")
        self._now += timedelta(seconds=seconds)


class _InertHandle:
    """No argv, callback, process or executable adapter can be supplied."""

    def __init__(self, behavior: MockHarnessBehavior):
        self.behavior = behavior

    def start(self) -> None:
        if self.behavior.start_fails:
            raise RuntimeError("MOCK_START_FAILED")

    def stop(self) -> bool:
        return self.behavior.stop_confirmed


class _MockMailbox:
    def __init__(self):
        self.adapter = MockSOCAdapter()

    def observe(self) -> SOCObservation:
        return self.adapter.observe()


@dataclass
class _Workflow:
    request: MockWorkflowRequest
    review: MockWorkflowReview
    validation: MockConnectionValidation
    identity: ReportSourceIdentity
    mailbox: _MockMailbox
    events: list[MockWorkflowEvent] = field(default_factory=list)
    registered: bool = False


class MockHarnessWorkflow:
    """Compose existing engines. All handles/providers are local fixed Mock implementations.

    This API has no actual execution backend. A Mock review is an exact fixture selection,
    not an authenticated approval and cannot be passed to the real runtime/executor APIs.
    """

    def __init__(
        self,
        *,
        capacity: ResourceLimits,
        availability: HostResourceAvailability,
        start: datetime,
        max_workflows: int = 32,
        max_events: int = 256,
        max_concurrent: int = 1,
        transport_faults: tuple[str, ...] = (),
        store: MemorySecurityReportStore | None = None,
    ):
        if type(max_workflows) is not int or not 1 <= max_workflows <= 64:
            raise ValueError("INVALID_WORKFLOW_CAPACITY")
        if type(max_events) is not int or not 8 <= max_events <= 256:
            raise ValueError("INVALID_WORKFLOW_EVENT_CAPACITY")
        self.clock = VirtualWorkflowClock(start)
        self.host = HostHarnessManager(
            capacity, availability=availability, max_concurrent=max_concurrent
        )
        self.collector = CentralReportCollector(self.host, self.clock, store=store)
        self.transport = InMemoryReportTransport(
            self.collector, self.clock, faults=transport_faults
        )
        self.scheduler = PeriodicReportScheduler(self.collector, self.transport)
        self._entries: dict[UUID, _Workflow] = {}
        self._max_workflows, self._lock = max_workflows, RLock()
        self._max_events = max_events

    @staticmethod
    def plan(
        project: str | Path,
        target: TargetProfile,
        *,
        operational_requirements: OperationalRequirements | None = None,
        configuration_files: tuple[str, ...] = (),
    ) -> MockWorkflowPlan:
        agent = AgentAnalyzer().analyze(
            project,
            operational_requirements=operational_requirements,
            include_requirement_analysis=True,
            configuration_files=configuration_files,
        )
        target = TargetProfile.model_validate_json(target.model_dump_json())
        compatibility = CompatibilityEngine().assess_evidence(agent, target)
        hardware = HarnessSpecificationGenerator().plan_hardware(
            agent, target, compatibility=compatibility
        )
        connections = PortingManager().plan_connection_contracts(agent, target, hardware)
        return MockWorkflowPlan(
            context=MockWorkflowContext(
                agent_id=agent.agent_id,
                target_id=target.target_id,
                source_sha256=agent.source.content_sha256,
                agent_profile_sha256=fingerprint(agent),
                target_sha256=fingerprint(target),
                requirement_report_sha256=fingerprint(agent.requirement_analysis),
                harness_specification_sha256=fingerprint(hardware),
                connection_plan_sha256=fingerprint(connections),
            ),
            agent=agent,
            target=target,
            hardware=hardware,
            connections=connections,
            configuration_files=configuration_files,
        )

    @staticmethod
    def bind(plan: MockWorkflowPlan, bindings: tuple[ConnectionBinding, ...]) -> MockWorkflowPlan:
        MockHarnessWorkflow.validate(plan)
        connections = PortingManager().plan_connection_contracts(
            plan.agent, plan.target, plan.hardware, bindings=bindings
        )
        context = plan.context.model_copy(
            update={"connection_plan_sha256": fingerprint(connections)}
        )
        return MockWorkflowPlan.model_validate(
            {
                **plan.model_dump(),
                "context": context,
                "connections": connections,
            }
        )

    @staticmethod
    def validate(plan: MockWorkflowPlan) -> None:
        plan = MockWorkflowPlan.model_validate_json(plan.model_dump_json())
        HarnessSpecificationGenerator().validate_hardware_plan(
            plan.agent, plan.target, plan.hardware
        )
        PortingManager().validate_connection_plan(
            plan.agent, plan.target, plan.hardware, plan.connections
        )
        # Re-read analyzed source/configuration, never import it. Legacy source hashes alone
        # do not include every configuration file, so compare the complete analysis as well.
        current = AgentAnalyzer().analyze(
            plan.agent.source.root,
            agent_id=plan.agent.agent_id,
            operational_requirements=plan.agent.requirements,
            include_requirement_analysis=True,
            configuration_files=plan.configuration_files,
        )
        if fingerprint(current) != fingerprint(plan.agent):
            raise ValueError("WORKFLOW_SOURCE_OR_EVIDENCE_CHANGED")

    def _event(self, entry: _Workflow, stage, outcome, artifact=None) -> None:
        if len(entry.events) >= self._max_events:
            raise ValueError("WORKFLOW_EVENT_CAPACITY")
        entry.events.append(
            MockWorkflowEvent(
                sequence=len(entry.events) + 1,
                context_sha256=fingerprint(entry.request.plan.context),
                at=self.clock.now(),
                stage=stage,
                outcome=outcome,
                artifact_sha256=artifact,
            )
        )

    def _entry(self, workflow_id: UUID, *, revalidate: bool = False) -> _Workflow:
        entry = self._entries[workflow_id]
        if entry.request.digest != entry.review.request_sha256:
            raise ValueError("WORKFLOW_REQUEST_CHANGED")
        if revalidate:
            self.validate(entry.request.plan)
        return entry

    @staticmethod
    def validate_limits(plan: MockWorkflowPlan, limits: ResourceLimits) -> None:
        """Shared Mock admission bounds, without treating UNKNOWN as available capacity."""
        if plan.hardware.compatibility.report.verdict == "UNSUPPORTED":
            raise ValueError("WORKFLOW_HARDWARE_UNSUPPORTED")
        minimum, ceiling = plan.hardware.resource_limits, plan.hardware.resource_ceiling
        for name in ("cpu_cores", "ram_bytes"):
            value, low, high = (getattr(x, name, None) for x in (limits, minimum, ceiling))
            if value is None or low is None or high is None:
                raise ValueError("WORKFLOW_RESOURCE_UNKNOWN")
            if not low <= value <= high:
                raise ValueError("WORKFLOW_RESOURCE_OUT_OF_RANGE")

    def submit_optimized(
        self,
        result: "MockOptimizationResult",
        request: MockWorkflowRequest,
        review: MockWorkflowReview,
    ) -> UUID:
        """Replay the inert optimization, then require a separate exact FIFO request review."""
        from adaptive_agent_harness.orchestration.incubation import IncubationEngine

        IncubationEngine.validate_mock_result(result)
        if fingerprint(request.plan) != fingerprint(result.final_plan) or (
            fingerprint(request.limits) != fingerprint(result.final_specification.resource_limits)
        ):
            raise ValueError("MOCK_SELECTED_PLAN_MISMATCH")
        return self.submit(request, review)

    def submit(self, request: MockWorkflowRequest, review: MockWorkflowReview) -> UUID:
        with self._lock:
            request = MockWorkflowRequest.model_validate_json(request.model_dump_json())
            review = MockWorkflowReview.model_validate_json(review.model_dump_json())
            if review.request_sha256 != request.digest:
                raise ValueError("MOCK_REVIEW_MISMATCH")
            plan, context = request.plan, request.plan.context
            if context.workflow_id in self._entries:
                raise ValueError("DUPLICATE_WORKFLOW")
            if len(self._entries) >= self._max_workflows:
                raise ValueError("WORKFLOW_CAPACITY")
            self.validate(plan)
            self.validate_limits(plan, request.limits)
            observed = {
                c.connection_id
                for c in plan.connections.connections
                if c.requirement_status != "UNKNOWN"
            }
            if set(review.connection_ids) != observed:
                raise ValueError("UNREVIEWED_MOCK_CONNECTION")
            # Unknown connections are retained, not silently exercised or declared unnecessary.
            if {f.connection_id for f in request.fixtures} != observed:
                raise ValueError("MOCK_FIXTURE_SELECTION_MISMATCH")
            validation = PortingManager().validate_mock_connections(
                plan.agent,
                plan.target,
                plan.hardware,
                plan.connections,
                fixtures=request.fixtures,
            )
            if any(
                r.status != "MOCK_PASS" for r in validation.results if r.connection_id in observed
            ):
                raise ValueError("WORKFLOW_MOCK_CONNECTION_NOT_PASSED")
            binding = SOCBinding(
                agent_id=context.agent_id,
                harness_id=context.harness_id,
                run_id=context.run_id,
                request_id=context.request_id,
                agent_source_sha256=context.source_sha256,
                # Mock identity only, not a claim that this revision was executed.
                soc_revision=request.soc_revision,
                execution_evidence="SIMULATED",
            )
            entry = _Workflow(
                request,
                review,
                validation,
                ReportSourceIdentity(source_id=uuid4(), binding=binding),
                _MockMailbox(),
            )
            self.host.submit(
                HarnessQueueRequest(
                    request_id=context.request_id,
                    harness_id=context.harness_id,
                    run_id=context.run_id,
                    limits=request.limits,
                ),
                _InertHandle(request.behavior),
            )
            self._entries[context.workflow_id] = entry
            for stage, artifact in (
                ("ANALYSIS", context.requirement_report_sha256),
                ("HARDWARE", context.harness_specification_sha256),
                ("CONNECTION_PLAN", context.connection_plan_sha256),
                ("MOCK_VALIDATION", fingerprint(validation)),
                ("QUEUE", fingerprint(self.host.status(context.request_id))),
            ):
                self._event(
                    entry,
                    stage,
                    "SIMULATED" if stage in ("MOCK_VALIDATION", "QUEUE") else "STATIC",
                    artifact,
                )
            try:
                self.scheduler.register(
                    entry.identity, entry.mailbox, policy=request.reporting_policy
                )
                entry.registered = True
            except Exception:
                # Registration/audit failure must not leave an executable queued request.
                self.host.cancel(context.request_id)
                self._event(entry, "CANCEL", "BLOCKED")
                raise ValueError("WORKFLOW_REPORT_REGISTRATION_FAILED") from None
            return context.workflow_id

    def dispatch_next(self) -> UUID | None:
        with self._lock:
            waiting = self.host.queue()
            if not waiting:
                return None
            head = waiting[0].request.request_id
            key = next(
                k for k, e in self._entries.items() if e.request.plan.context.request_id == head
            )
            entry = self._entry(key, revalidate=True)
            if not entry.registered:
                raise ValueError("WORKFLOW_REPORTING_NOT_REGISTERED")
            if len(entry.events) >= self._max_events - 2:
                raise ValueError("WORKFLOW_EVENT_CAPACITY")
            result = self.host.dispatch_next()
            if result is None:
                return None  # A resource wait is not a start event.
            self._event(
                entry,
                "START",
                "SIMULATED" if result.state == "RUNNING" else "UNKNOWN",
                fingerprint(result),
            )
            # Establish the missing-report deadline at the observed Mock start, not at
            # the first later tick. Report admission remains separate from reservation.
            self.collector.snapshot(entry.identity.source_id)
            return key

    def set_observation(self, workflow_id: UUID, observation: SOCObservation | None) -> None:
        with self._lock:
            entry = self._entry(workflow_id, revalidate=True)
            adapter = MockSOCAdapter(observation)
            if observation is not None and fingerprint(adapter.observe().report.binding) != (
                fingerprint(entry.identity.binding)
            ):
                raise ValueError("WORKFLOW_REPORT_BINDING_MISMATCH")
            entry.mailbox.adapter = adapter

    def tick(self) -> tuple[MockWorkflowSnapshot, ...]:
        with self._lock:
            for key, entry in self._entries.items():
                state = self.host.status(entry.request.plan.context.request_id)
                if state.reservation_held or state.state == "QUEUED":
                    self._entry(key, revalidate=True)
                if state.state not in ("COMPLETED", "FAILED", "CANCELLED") and (
                    len(entry.events) >= self._max_events - 2
                ):
                    raise ValueError("WORKFLOW_EVENT_CAPACITY")
            before = {
                key: fingerprint(self.scheduler.snapshot(e.identity.source_id))
                for key, e in self._entries.items()
                if e.registered
            }
            self.scheduler.tick()
            for key, digest in before.items():
                entry = self._entries[key]
                current = self.scheduler.snapshot(entry.identity.source_id)
                if fingerprint(current) != digest:
                    self._event(
                        entry,
                        "REPORTING",
                        "UNKNOWN" if current.last_error else "SIMULATED",
                        fingerprint(current),
                    )
            return tuple(self.snapshot(key) for key in self._entries)

    def cancel(self, workflow_id: UUID) -> MockWorkflowSnapshot:
        with self._lock:
            entry = self._entry(workflow_id)
            key = entry.request.plan.context.request_id
            before = self.host.status(key)
            if (
                before.state not in ("COMPLETED", "FAILED", "CANCELLED")
                and not before.cancel_requested
            ):
                if len(entry.events) >= self._max_events:
                    raise ValueError("WORKFLOW_EVENT_CAPACITY")
                current = self.host.cancel(key)
                self._event(
                    entry,
                    "CANCEL",
                    "UNKNOWN" if current.reservation_held else "SIMULATED",
                    fingerprint(current),
                )
            return self.snapshot(workflow_id)

    def complete(self, workflow_id: UUID, *, exit_code: int = 0) -> MockWorkflowSnapshot:
        with self._lock:
            entry = self._entry(workflow_id)
            context = entry.request.plan.context
            view = self.host.observe_request(context.request_id)
            if (
                view.queue.state != "RUNNING"
                or view.queue.cancel_requested
                or view.runtime is None
                or view.runtime.state != "RUNNING"
                or not entry.request.behavior.stop_confirmed
            ):
                raise ValueError("MOCK_TERMINATION_NOT_CONFIRMED")
            if len(entry.events) >= self._max_events:
                raise ValueError("WORKFLOW_EVENT_CAPACITY")
            self.host.finish(context.run_id, exit_code=exit_code)
            self._event(
                entry, "FINISH", "SIMULATED", fingerprint(self.host.status(context.request_id))
            )
            return self.snapshot(workflow_id)

    def snapshot(self, workflow_id: UUID) -> MockWorkflowSnapshot:
        with self._lock:
            entry = self._entry(workflow_id)
            context = entry.request.plan.context
            view = self.host.observe_request(context.request_id)
            reporting = (
                self.collector.snapshot(
                    entry.identity.source_id,
                    record_changes=not getattr(self, "_read_only_view", False),
                )
                if entry.registered
                else None
            )
            return MockWorkflowSnapshot(
                context=context,
                request_sha256=entry.review.request_sha256,
                review_id=entry.review.review_id,
                connection_validation=entry.validation,
                queue=view.queue,
                schedule=self.scheduler.snapshot(entry.identity.source_id)
                if entry.registered
                else None,
                reporting=reporting,
                security_report_id=reporting.latest_report_id if reporting else None,
                execution_status="UNKNOWN"
                if view.runtime and view.runtime.state == "UNKNOWN"
                else view.queue.state,
                events=tuple(entry.events),
            )
