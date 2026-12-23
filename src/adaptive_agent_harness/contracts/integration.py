"""Source-bound integration contracts. Plans, permissions and observations stay separate."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, content_hash
from .connections import ConnectionSpecificationPlan
from .hardware_planning import HardwareHarnessPlan
from .harness import ContainerHarnessSpecification, HostPath, SafeText
from .incubation import BenchmarkResult
from .managed_execution import ManagedExecutionApproval
from .management import HarnessRegistryState
from .persistence import HostCheckpoint, ReportCheckpoint, StoredSchedule
from .profiles import AgentProfile, HostProfile, ResourceLimits, TargetProfile
from .runtime import BaselinePlan
from .runtime_recovery import ExecutionRecoveryState, OrphanObservation, execution_identity
from .scheduling import HarnessQueueRequest


class VerificationLevel(StrEnum):
    UNKNOWN = "UNKNOWN"
    STATIC = "STATIC_VERIFIED"
    MOCK = "MOCK_VERIFIED"
    LOCAL = "LOCAL_PROCESS_VERIFIED"
    CONTAINER = "CONTAINER_VERIFIED"
    SERVER = "SERVER_VERIFIED"


class IntegrationAction(StrEnum):
    SESSION_OPEN = "SESSION_OPEN"
    ANALYZE = "ANALYZE"
    PACKAGE = "PACKAGE"
    INSTALL = "INSTALL_ENVIRONMENT"
    BUILD = "BUILD_IMAGE"
    EXECUTE = "EXECUTE_AGENT"
    TOOL = "INVOKE_TOOL"
    CONNECT = "CONNECT_NETWORK"
    MODIFY_SOURCE = "MODIFY_AGENT_SOURCE"
    REPLACE = "REPLACE_OPERATIONAL_HARNESS"
    TERMINATE = "TERMINATE_AGENT"
    RECONCILE = "RECONCILE_RUNTIME"
    READ_DATA = "READ_DATA"
    WRITE_DATA = "WRITE_DATA"


class IntegrationContext(Contract):
    workflow_id: UUID = Field(default_factory=uuid4)
    agent_id: UUID
    source_sha256: SHA256
    requirement_report_sha256: SHA256
    target_id: UUID
    target_profile_sha256: SHA256
    harness_id: UUID
    harness_specification_sha256: SHA256
    package_sha256: SHA256
    environment_id: UUID
    environment_manifest_sha256: SHA256
    connection_plan_sha256: SHA256
    run_id: UUID | None = None
    execution_approval_id: UUID | None = None
    benchmark_id: UUID | None = None
    candidate_id: UUID | None = None
    report_id: UUID | None = None
    verification_level: VerificationLevel = VerificationLevel.STATIC
    execution_status: Literal[
        "PLANNED",
        "BLOCKED",
        "QUEUED",
        "RESERVED",
        "STARTING",
        "RUNNING",
        "UNKNOWN",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
    ] = "PLANNED"

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class IntegrationApproval(Contract):
    """A trusted local operator supplies this exact reviewed scope; never auto-issued."""

    approval_id: UUID = Field(default_factory=uuid4)
    action: IntegrationAction
    subject_sha256: SHA256
    approved_by: SafeText
    expires_at: AwareDatetime
    status: Literal["REQUESTED", "APPROVED"] = "REQUESTED"
    review_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)

    def require(
        self, action: IntegrationAction, subject: str, *, now: datetime | None = None
    ) -> None:
        if self.status != "APPROVED":
            raise ValueError("INTEGRATION_APPROVAL_NOT_GRANTED")
        if self.action != action or self.subject_sha256 != subject:
            raise ValueError("INTEGRATION_APPROVAL_SCOPE_MISMATCH")
        if (now or datetime.now(UTC)) >= self.expires_at:
            raise ValueError("INTEGRATION_APPROVAL_EXPIRED")


class RuntimeEnvironmentManifest(Contract):
    environment_id: UUID = Field(default_factory=uuid4)
    backend: Literal["DOCKER"] = "DOCKER"
    image_reference: SafeText
    dependencies_sha256: SHA256
    provision_result_sha256: SHA256 | None = None
    native_abi_status: Literal["UNKNOWN", "VALIDATION_REQUIRED"] = "UNKNOWN"
    readiness: Literal["TRIAL_IMAGE_REQUIRED", "ENVIRONMENT_NOT_READY"]
    blockers: tuple[SafeText, ...] = ()
    network: Literal["none"] = "none"
    source_mutation: Literal[False] = False


class OnboardedAgent(Contract):
    context: IntegrationContext
    agent: AgentProfile
    host: HostProfile
    target: TargetProfile
    hardware: HardwareHarnessPlan
    connections: ConnectionSpecificationPlan
    specification: ContainerHarnessSpecification
    package_directory: HostPath
    environment: RuntimeEnvironmentManifest
    required_actions: tuple[IntegrationAction, ...] = (
        IntegrationAction.BUILD,
        IntegrationAction.EXECUTE,
        IntegrationAction.TERMINATE,
    )
    blockers: tuple[SafeText, ...] = ()

    @model_validator(mode="after")
    def fingerprints(self) -> Self:
        c, s = self.context, self.specification
        report = self.agent.requirement_analysis
        if (
            report is None
            or c.verification_level != VerificationLevel.STATIC
            or any((c.run_id, c.execution_approval_id, c.benchmark_id, c.report_id, c.candidate_id))
            or c.execution_status not in ("PLANNED", "BLOCKED")
            or (
                self.agent.dependencies
                and s.installation.mode != "PREINSTALLED"
                and self.environment.readiness != "ENVIRONMENT_NOT_READY"
            )
            or c.agent_id != self.agent.agent_id
            or c.source_sha256 != self.agent.source.content_sha256
            or c.requirement_report_sha256 != content_hash(report.model_dump(mode="json"))
            or c.target_id != self.target.target_id
            or c.target_profile_sha256 != content_hash(self.target.model_dump(mode="json"))
            or c.harness_id != s.harness_id
            or c.harness_specification_sha256 != hashlib_specification(s)
            or c.environment_id != self.environment.environment_id
            or self.environment.image_reference != s.image.reference
            or self.environment.dependencies_sha256
            != content_hash([d.model_dump(mode="json") for d in self.agent.dependencies])
            or c.environment_manifest_sha256
            != content_hash(self.environment.model_dump(mode="json"))
            or c.connection_plan_sha256 != content_hash(self.connections.model_dump(mode="json"))
            or s.input_fingerprints["agent"] != content_hash(self.agent.model_dump(mode="json"))
            or s.input_fingerprints["host"] != content_hash(self.host.model_dump(mode="json"))
            or s.input_fingerprints["target"] != c.target_profile_sha256
            or s.agent_id != c.agent_id
            or s.agent_source_sha256 != c.source_sha256
        ):
            raise ValueError("INTEGRATION_CONTEXT_FINGERPRINT_MISMATCH")
        return self


def hashlib_specification(specification: ContainerHarnessSpecification) -> str:
    """Builder serialization is canonical_json, not the semantic profile fingerprint."""
    import hashlib
    import json

    return hashlib.sha256(
        (
            json.dumps(
                specification.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
                allow_nan=False,
            )
            + "\n"
        ).encode()
    ).hexdigest()


class IntegratedExecutionRequest(Contract):
    context: IntegrationContext
    baseline_plan: BaselinePlan
    runtime_approval: ManagedExecutionApproval
    approvals: tuple[IntegrationApproval, ...] = Field(min_length=3, max_length=3)
    output_directory: HostPath

    @property
    def subject_sha256(self) -> str:
        return content_hash(self.model_dump(mode="json", exclude={"approvals"}))

    def require_execution(self) -> None:
        if len({a.action for a in self.approvals}) != len(self.approvals):
            raise ValueError("DUPLICATE_INTEGRATION_ACTION_APPROVAL")
        for action in (
            IntegrationAction.BUILD,
            IntegrationAction.EXECUTE,
            IntegrationAction.TERMINATE,
        ):
            matches = [a for a in self.approvals if a.action == action]
            if len(matches) != 1:
                raise ValueError("SEPARATE_BUILD_EXECUTION_TERMINATION_APPROVAL_REQUIRED")
            matches[0].require(action, self.subject_sha256)
        if any(
            a.action
            not in (IntegrationAction.BUILD, IntegrationAction.EXECUTE, IntegrationAction.TERMINATE)
            for a in self.approvals
        ):
            raise ValueError("UNSUPPORTED_EXECUTION_ACTION")
        self.runtime_approval.require_current()

    @model_validator(mode="after")
    def bindings(self) -> Self:
        from .harness import reject_credentials

        reject_credentials(self.model_dump_json())
        c, a = self.context, self.runtime_approval
        if (
            c.run_id != a.run_id
            or c.execution_approval_id != a.execution.approval_id
            or c.source_sha256 != a.execution.agent_source_sha256
            or c.package_sha256 != a.execution.manifest_sha256
            or c.harness_specification_sha256 != a.execution.specification_sha256
            or a.plan_sha256 != content_hash(self.baseline_plan.model_dump(mode="json"))
            or c.verification_level != VerificationLevel.STATIC
            or c.benchmark_id is not None
            or c.report_id is not None
        ):
            raise ValueError("INTEGRATED_EXECUTION_BINDING_MISMATCH")
        return self


class StoredIntegratedRun(Contract):
    recovery: ExecutionRecoveryState | None = Field(default=None, exclude_if=lambda v: v is None)
    execution: IntegratedExecutionRequest
    queue_request: HarnessQueueRequest
    reconciliation_approvals: tuple[IntegrationApproval, ...] = Field(
        default=(), max_length=32, exclude_if=lambda v: not v
    )
    approval_consumed: bool = False
    termination_approvals: tuple[IntegrationApproval, ...] = Field(default=(), max_length=16)
    container_id: SafeText | None = None
    image_id: SafeText | None = None
    daemon_id: SafeText | None = None
    receipt_path: HostPath | None = None
    receipt_sha256: SHA256 | None = None
    benchmark: BenchmarkResult | None = None
    error_code: str | None = Field(default=None, pattern=r"^[A-Z_]{1,80}$")

    @model_validator(mode="after")
    def identity(self) -> Self:
        c = self.execution.context
        if len({a.approval_id for a in self.reconciliation_approvals}) != len(
            self.reconciliation_approvals
        ) or any(
            a.status != "APPROVED"
            or a.action != IntegrationAction.RECONCILE
            or a.subject_sha256 != self.execution.subject_sha256
            for a in self.reconciliation_approvals
        ):
            raise ValueError("RECOVERY_APPROVAL_BINDING_MISMATCH")
        if len({a.approval_id for a in self.termination_approvals}) != len(
            self.termination_approvals
        ) or any(
            a.status != "APPROVED"
            or a.action != IntegrationAction.TERMINATE
            or a.subject_sha256 != self.execution.subject_sha256
            for a in self.termination_approvals
        ):
            raise ValueError("TERMINATION_APPROVAL_BINDING_MISMATCH")
        if c.run_id != self.queue_request.run_id or c.harness_id != self.queue_request.harness_id:
            raise ValueError("INTEGRATED_QUEUE_IDENTITY_MISMATCH")
        if self.benchmark is not None and (
            self.benchmark.run_id != c.run_id
            or self.benchmark.agent_id != c.agent_id
            or self.benchmark.harness_sha256 != c.harness_specification_sha256
            or not self.receipt_sha256
            or not self.receipt_path
        ):
            raise ValueError("INTEGRATED_RESULT_WITHOUT_BOUND_RECEIPT")
        return self


class PlatformConfiguration(Contract):
    deployment: Literal["LOCAL_WSL", "LINUX_SERVER"] = "LOCAL_WSL"
    capacity: ResourceLimits
    max_concurrent: int = Field(default=1, ge=1, le=32, strict=True)
    max_harnesses: int = Field(default=32, ge=1, le=64, strict=True)
    require_separate_user_namespace: bool = True
    automatic_execution: Literal[False] = False
    automatic_deployment: Literal[False] = False
    runtime_network: Literal["none"] = "none"


def require_trial_namespace_policy(
    configuration: PlatformConfiguration, permit: ManagedExecutionApproval
) -> None:
    """Current adapter cannot attest a separate user namespace, even at planning time.

    A trial permit cannot override the platform policy. No capability is inferred
    from a Docker image or an operator's approval.
    """
    if configuration.require_separate_user_namespace:
        raise ValueError("USER_NAMESPACE_UNVERIFIED")
    if not permit.allow_shared_user_namespace:
        raise ValueError("USER_NAMESPACE_NOT_APPROVED")
    permit.require_current()


class StoredExperimentReference(Contract):
    record_id: UUID
    kind: Literal["EXPERIMENT", "INCUBATION"]
    path: HostPath
    sha256: SHA256
    run_ids: tuple[UUID, ...] = Field(max_length=200)
    candidate_id: UUID | None = None
    status: SafeText
    automatically_deployed: Literal[False] = False


class IntegratedPlatformState(Contract):
    """Same SQLite transaction/chain backend; never a relabelled Mock checkpoint."""

    orphans: tuple[OrphanObservation, ...] = Field(
        default=(), max_length=256, exclude_if=lambda v: not v
    )
    payload_kind: Literal["REAL_PLATFORM_V1"] = "REAL_PLATFORM_V1"
    clock: AwareDatetime
    configuration: PlatformConfiguration
    management: HarnessRegistryState
    host: HostCheckpoint
    reports: ReportCheckpoint
    schedules: tuple[StoredSchedule, ...] = Field(default=(), max_length=256)
    registrations: tuple[OnboardedAgent, ...] = Field(default=(), max_length=64)
    runs: tuple[StoredIntegratedRun, ...] = Field(default=(), max_length=256)
    experiments: tuple[StoredExperimentReference, ...] = Field(default=(), max_length=256)

    @model_validator(mode="after")
    def registry_bindings(self) -> Self:
        registry = {r.harness_id: r for r in self.management.registrations}
        entries = {r.context.harness_id: r for r in self.registrations}
        queues = {r.request.run_id: r for r in self.host.requests}
        if len(entries) != len(self.registrations) or set(registry) != set(entries):
            raise ValueError("PLATFORM_REGISTRY_CONTEXT_MISMATCH")
        if self.management.max_harnesses != self.configuration.max_harnesses or any(
            registry[key].agent_id != entry.context.agent_id
            or registry[key].resource_budget != entry.specification.resource_limits
            or registry[key].execution_evidence != "STATIC"
            for key, entry in entries.items()
        ):
            raise ValueError("PLATFORM_REGISTRY_BUDGET_MISMATCH")
        registration_events = [e for e in self.reports.audit if e.code == "HARNESS_REGISTERED"]
        if len(registration_events) != len(registry) or any(
            len(matches := [e for e in registration_events if e.harness_id == key]) != 1
            or matches[0].registration_sha256 != content_hash(entry.model_dump(mode="json"))
            or matches[0].agent_id != entry.agent_id
            or matches[0].host_id != entry.host_id
            for key, entry in registry.items()
        ):
            raise ValueError("PLATFORM_REGISTRY_AUDIT_MISMATCH")
        if len({r.queue_request.run_id for r in self.runs}) != len(self.runs) or set(queues) != {
            r.queue_request.run_id for r in self.runs
        }:
            raise ValueError("PLATFORM_RUN_QUEUE_MISMATCH")
        consumed = set()
        active = set()
        for row in self.runs:
            c = row.execution.context
            entry, q = entries.get(c.harness_id), queues[c.run_id]
            expected = (
                entry.context.model_copy(
                    update={
                        "run_id": c.run_id,
                        "execution_approval_id": c.execution_approval_id,
                        "candidate_id": c.candidate_id,
                        "execution_status": "PLANNED",
                    }
                )
                if entry
                else None
            )
            if (
                entry is None
                or c != expected
                or q.request != row.queue_request
                or q.request.limits != entry.specification.resource_limits
            ):
                raise ValueError("PLATFORM_RUN_REGISTRATION_MISMATCH")
            if (
                row.recovery is not None
                and row.recovery.identity.digest
                != execution_identity(
                    row.execution, self.management.host_id, self.configuration, entry.specification
                ).digest
            ):
                raise ValueError("RUNTIME_IDENTITY_BINDING_MISMATCH")
            if row.approval_consumed:
                for a in row.execution.approvals:
                    if a.approval_id in consumed:
                        raise ValueError("PLATFORM_APPROVAL_REPLAY")
                    consumed.add(a.approval_id)
            if q.reservation_held:
                if c.harness_id in active:
                    raise ValueError("PLATFORM_HARNESS_ALREADY_ACTIVE")
                active.add(c.harness_id)
        if self.host.capacity != self.configuration.capacity:
            raise ValueError("PLATFORM_RESOURCE_CONFIGURATION_MISMATCH")
        runs = {r.execution.context.run_id: r for r in self.runs}
        if len({r.record_id for r in self.experiments}) != len(self.experiments) or any(
            set(r.run_ids) - set(runs) for r in self.experiments
        ):
            raise ValueError("PLATFORM_EXPERIMENT_RUN_MISMATCH")
        for source in self.reports.sources:
            binding = source.identity.binding
            row = runs.get(binding.run_id)
            if (
                row is None
                or (
                    binding.agent_id,
                    binding.harness_id,
                    binding.request_id,
                    binding.agent_source_sha256,
                )
                != (
                    row.execution.context.agent_id,
                    row.execution.context.harness_id,
                    row.queue_request.request_id,
                    row.execution.context.source_sha256,
                )
                or source.identity.transport_evidence != "LOCAL_UNAUTHENTICATED"
            ):
                raise ValueError("PLATFORM_REPORT_RUNTIME_MISMATCH")
        sources = {s.identity.source_id: s for s in self.reports.sources}
        if set(sources) != {s.snapshot.source.source_id for s in self.schedules}:
            raise ValueError("PLATFORM_REPORT_SCHEDULE_MISMATCH")
        for schedule in self.schedules:
            source = sources[schedule.snapshot.source.source_id]
            if (
                schedule.snapshot.source != source.identity
                or schedule.snapshot.policy != source.policy
            ):
                raise ValueError("PLATFORM_REPORT_POLICY_MISMATCH")
            if schedule.snapshot.next_sequence > source.next_sequence:
                raise ValueError("PERSISTED_SENDER_RECEIVER_SEQUENCE_MISMATCH")
        if self.reports.last_clock is not None and self.clock < self.reports.last_clock:
            raise ValueError("PERSISTED_CLOCK_REVERSED")
        return self
