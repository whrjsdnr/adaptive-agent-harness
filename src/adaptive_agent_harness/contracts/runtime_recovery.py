"""Durable execution identity and observation, never renewed execution authority."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, content_hash
from .harness import SafeText

RecoveryDecision = Literal[
    "REATTACHABLE", "TERMINATED_CONFIRMED", "UNKNOWN", "CONFLICT", "UNAUTHORIZED"
]
JournalStage = Literal[
    "EXECUTION_INTENT",
    "RESOURCE_RESERVED",
    "START_REQUESTED",
    "CONTAINER_IDENTIFIED",
    "START_CONFIRMED",
    "STOP_REQUESTED",
    "TERMINATION_OBSERVED",
    "RESOURCE_RELEASED",
    "RECONCILIATION_REQUIRED",
]


class RuntimeIdentity(Contract):
    run_id: UUID
    harness_id: UUID
    agent_id: UUID
    host_id: UUID
    container_name: SafeText
    source_sha256: SHA256
    package_sha256: SHA256
    environment_sha256: SHA256
    approval_id: UUID
    approval_sha256: SHA256
    runtime_policy_sha256: SHA256
    reservation_sha256: SHA256
    context_sha256: SHA256

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))

    @property
    def labels(self) -> dict[str, str]:
        return {
            "aah.owner": "integrated-platform-v1",
            "aah.intent": self.digest,
            "aah.run": str(self.run_id),
            "aah.harness": str(self.harness_id),
            "aah.agent": str(self.agent_id),
            "aah.host": str(self.host_id),
            "aah.source": self.source_sha256,
            "aah.environment": self.environment_sha256,
            "aah.approval": self.approval_sha256,
            "aah.policy": self.runtime_policy_sha256,
        }


class ExecutionJournalEntry(Contract):
    sequence: int = Field(ge=1, strict=True)
    stage: JournalStage
    at: AwareDatetime
    evidence_sha256: SHA256


class RuntimeObservation(Contract):
    decision: RecoveryDecision
    reason: SafeText
    observed_at: AwareDatetime
    container_id: SafeText | None = None
    image_id: SafeText | None = None
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    exit_code: int | None = Field(default=None, strict=True)
    oom_killed: bool | None = Field(default=None, strict=True)
    evidence_sha256: SHA256 | None = None

    @model_validator(mode="after")
    def termination(self) -> Self:
        if self.decision in ("REATTACHABLE", "TERMINATED_CONFIRMED") and not all(
            (self.container_id, self.image_id, self.started_at, self.evidence_sha256)
        ):
            raise ValueError("RECOVERY_IDENTITY_EVIDENCE_REQUIRED")
        if self.decision == "TERMINATED_CONFIRMED" and (
            self.finished_at is None
            or self.exit_code is None
            or self.oom_killed is None
            or self.finished_at < self.started_at
        ):
            raise ValueError("TERMINATION_EVIDENCE_REQUIRED")
        return self


class ExecutionRecoveryState(Contract):
    identity: RuntimeIdentity
    journal: tuple[ExecutionJournalEntry, ...] = Field(default=(), max_length=256)
    observation: RuntimeObservation | None = None

    @model_validator(mode="after")
    def sequence(self) -> Self:
        if [e.sequence for e in self.journal] != list(range(1, len(self.journal) + 1)):
            raise ValueError("EXECUTION_JOURNAL_SEQUENCE")
        if self.journal and self.journal[0].stage != "EXECUTION_INTENT":
            raise ValueError("EXECUTION_INTENT_REQUIRED")
        if any(a.at > b.at for a, b in zip(self.journal, self.journal[1:], strict=False)):
            raise ValueError("EXECUTION_JOURNAL_TIME_REVERSED")
        seen = set()
        dependencies = {
            "RESOURCE_RESERVED": "EXECUTION_INTENT",
            "START_REQUESTED": "RESOURCE_RESERVED",
            "CONTAINER_IDENTIFIED": "START_REQUESTED",
            "START_CONFIRMED": "CONTAINER_IDENTIFIED",
            "TERMINATION_OBSERVED": "START_REQUESTED",
        }
        for event in self.journal:
            if event.stage in dependencies and dependencies[event.stage] not in seen:
                raise ValueError("EXECUTION_JOURNAL_STAGE_ORDER")
            seen.add(event.stage)
        return self

    def append(self, stage: JournalStage, at: datetime, evidence: str) -> Self:
        if any(e.stage == stage and e.evidence_sha256 == evidence for e in self.journal):
            return self
        entry = ExecutionJournalEntry(
            sequence=len(self.journal) + 1, stage=stage, at=at, evidence_sha256=evidence
        )
        return type(self).model_validate(self.model_dump() | {"journal": (*self.journal, entry)})


def execution_identity(execution, host_id, configuration, specification) -> RuntimeIdentity:
    c = execution.context
    return RuntimeIdentity(
        run_id=c.run_id,
        harness_id=c.harness_id,
        agent_id=c.agent_id,
        host_id=host_id,
        container_name=f"aah-{c.run_id}",
        source_sha256=c.source_sha256,
        package_sha256=c.package_sha256,
        environment_sha256=c.environment_manifest_sha256,
        approval_id=c.execution_approval_id,
        approval_sha256=content_hash(
            {
                "runtime": execution.runtime_approval.model_dump(mode="json"),
                "actions": [a.model_dump(mode="json") for a in execution.approvals],
            }
        ),
        runtime_policy_sha256=content_hash(
            {
                "platform": configuration.model_dump(mode="json"),
                "security": specification.security.model_dump(mode="json"),
            }
        ),
        reservation_sha256=content_hash(specification.resource_limits.model_dump(mode="json")),
        context_sha256=c.digest,
    )


class OrphanObservation(Contract):
    status: Literal["ORPHAN_SUSPECTED"] = "ORPHAN_SUSPECTED"
    container_id: SafeText
    image_id: SafeText
    ownership_sha256: SHA256
    resource_occupancy: Literal["UNKNOWN"] = "UNKNOWN"
    automatic_cleanup: Literal[False] = False
