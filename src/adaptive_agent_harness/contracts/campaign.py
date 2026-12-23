"""Offline Harness adaptation records. These contracts cannot authorize execution."""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from .base import SHA256, Contract, content_hash
from .harness import ContainerHarnessSpecification, HostPath, relative_artifact_path
from .llm import SessionAudit
from .profiles import ResourceLimits


class ResourceProposal(Contract):
    host_sha256: SHA256
    limits: ResourceLimits | None
    available_ram_bytes: int | None = Field(default=None, ge=0)
    host_ram_bytes: int | None = Field(default=None, gt=0)
    estimated_agent_bytes: int | None = Field(default=None, ge=0)
    supervisor_collector_bytes: int = Field(ge=0)
    reasons: tuple[str, ...]
    scope: Literal["ESTIMATE_NOT_RESERVATION"] = "ESTIMATE_NOT_RESERVATION"
    execution_authority: Literal[False] = False


class AgentBinding(Contract):
    agent_source_sha256: SHA256
    hardware_sha256: SHA256
    specification_sha256: SHA256
    argv: tuple[str, ...]
    source_files: dict[str, SHA256]
    model_files: dict[str, SHA256] = Field(default_factory=dict)
    model_root: HostPath | None = None
    model_mount: Literal["READ_ONLY_PROPOSED_NOT_MOUNTED"] = "READ_ONLY_PROPOSED_NOT_MOUNTED"
    io_contract: dict[str, str] = Field(default_factory=dict)
    runtime_verified: Literal[False] = False

    @model_validator(mode="after")
    def model_scope(self):
        if self.model_files and self.model_root is None:
            raise ValueError("MODEL_BINDING_ROOT_REQUIRED")
        for name in self.model_files:
            relative_artifact_path(name)
        return self


class HarnessCandidate(Contract):
    specification: ContainerHarnessSpecification
    binding: AgentBinding
    controls: dict[str, str | int] = Field(default_factory=dict)
    parent_sha256: SHA256 | None = None
    automation: Literal["AAH_AUTOMATED"] = "AAH_AUTOMATED"
    execution_authority: Literal[False] = False

    def diff_from(self, baseline: "HarnessCandidate") -> dict:
        before = {
            "resources": baseline.specification.resource_limits.model_dump(mode="json"),
            "controls": baseline.controls,
        }
        after = {
            "resources": self.specification.resource_limits.model_dump(mode="json"),
            "controls": self.controls,
        }
        return {
            group + "." + key: {"before": before[group].get(key), "after": after[group].get(key)}
            for group in before
            for key in set(before[group]) | set(after[group])
            if before[group].get(key) != after[group].get(key)
        }

    @model_validator(mode="after")
    def bound(self):
        s, b = self.specification, self.binding
        if (
            b.specification_sha256 != content_hash(s.model_dump(mode="json"))
            or b.agent_source_sha256 != s.agent_source_sha256
            or b.hardware_sha256 != s.input_fingerprints["target"]
            or b.argv != s.argv
            or b.source_files != s.source_files
        ):
            raise ValueError("CAMPAIGN_BINDING_CHANGED")
        allowed = {
            "batch",
            "buffer",
            "checkpoint",
            "stream_rate",
            "queue",
            "runtime",
            "dependencies",
            "topic",
            "base",
        }
        from .io_adaptation import IO_CONTROLS, IO_STRING_CONTROLS, IOStrategy

        allowed |= IO_CONTROLS
        if set(self.controls) - allowed:
            raise ValueError("CAMPAIGN_HARNESS_CONTROL_FORBIDDEN")
        for name in (
            allowed
            - {"runtime", "dependencies", "topic", "base", "io_wait_seconds"}
            - IO_STRING_CONTROLS
        ):
            if name in self.controls and (
                type(self.controls[name]) is not int or self.controls[name] <= 0
            ):
                raise ValueError("CAMPAIGN_POSITIVE_CONTROL_REQUIRED")
        if any(k in self.controls for k in IO_CONTROLS):
            IOStrategy.from_controls(self.controls)
        return self


class AdaptationProblem(Contract):
    kind: Literal[
        "MEMORY",
        "CPU",
        "BUFFER",
        "BATCH",
        "CHECKPOINT",
        "IO",
        "RUNTIME",
        "DEPENDENCY",
        "TOPIC",
        "QUEUE",
        "ABI",
    ]
    evidence_sha256: SHA256
    hypothesis: str = Field(min_length=1)
    alternatives: tuple[str, ...] = ()
    scope: Literal["OFFLINE_FIXTURE", "STATIC_EVIDENCE"]


class CandidateObservation(Contract):
    candidate_sha256: SHA256
    evidence_scope: Literal["OFFLINE_FIXTURE", "STATIC_EVIDENCE"]
    gates: dict[str, StrictBool | None]
    metrics: dict[str, float | None]
    provenance_sha256: SHA256
    units: dict[str, str]
    diagnostics: dict = Field(default_factory=dict)
    runtime_verified: Literal[False] = False

    @model_validator(mode="after")
    def comparable_metrics(self):
        import math

        if set(self.metrics) != set(self.units) or any(
            v is not None and (not math.isfinite(v) or v < 0) for v in self.metrics.values()
        ):
            raise ValueError("CAMPAIGN_METRICS_INVALID")
        return self


class FixtureEnvelope(Contract):
    """Declared simulator parameters, never a claim about actual inference requirements."""

    agent_source_sha256: SHA256
    hardware_sha256: SHA256
    cpu_capacity: float = Field(gt=0)
    ram_capacity_bytes: int = Field(gt=0)
    agent_bytes: int = Field(gt=0)
    frame_bytes: int = Field(gt=0)
    overhead_bytes: int = Field(ge=0)
    frame_ms: float = Field(gt=0)
    valid_runtime: str
    valid_dependencies: str
    valid_topic: str
    valid_base: str
    maximum_checkpoint: int = Field(gt=0)
    maximum_stream_rate: int = Field(gt=0)
    scope: Literal["DECLARED_SYNTHETIC_MODEL_NOT_AGENT_MEASUREMENTS"] = (
        "DECLARED_SYNTHETIC_MODEL_NOT_AGENT_MEASUREMENTS"
    )


class AdaptationCycle(Contract):
    cycle_id: str
    problem: AdaptationProblem
    baseline: HarnessCandidate
    candidates: tuple[HarnessCandidate, ...] = Field(min_length=1)
    observations: tuple[CandidateObservation, ...]
    decision: dict
    candidate_diffs: tuple[dict, ...]
    automation: Literal["AAH_AUTOMATED"] = "AAH_AUTOMATED"
    evaluation_scope: Literal["OFFLINE_FIXTURE", "STATIC_EVIDENCE"]
    fixture: FixtureEnvelope | None = None
    approval_binding: Literal["OFFLINE_USER_AUTHORIZATION_NO_LIVE_GRANT"] = (
        "OFFLINE_USER_AUTHORIZATION_NO_LIVE_GRANT"
    )
    optimization_verified: Literal[False] = False

    @model_validator(mode="after")
    def distinct(self):
        if self.fixture is not None and (
            self.problem.evidence_sha256 != content_hash(self.fixture.model_dump(mode="json"))
            or self.fixture.agent_source_sha256 != self.baseline.binding.agent_source_sha256
            or self.fixture.hardware_sha256 != self.baseline.binding.hardware_sha256
        ):
            raise ValueError("CAMPAIGN_CALIBRATION_BINDING_CHANGED")
        base = content_hash(self.baseline.model_dump(mode="json"))
        hashes = [content_hash(c.model_dump(mode="json")) for c in self.candidates]
        if (
            base in hashes
            or len(set(hashes)) != len(hashes)
            or any(c.parent_sha256 != base for c in self.candidates)
        ):
            raise ValueError("CAMPAIGN_DISTINCT_PARENT_REQUIRED")
        if {o.candidate_sha256 for o in self.observations} != {base, *hashes}:
            raise ValueError("CAMPAIGN_OBSERVATIONS_REQUIRED")
        if any(
            c.binding.agent_source_sha256 != self.baseline.binding.agent_source_sha256
            or c.binding.hardware_sha256 != self.baseline.binding.hardware_sha256
            or c.binding.model_files != self.baseline.binding.model_files
            or c.binding.model_root != self.baseline.binding.model_root
            or c.specification.source_files != self.baseline.specification.source_files
            or c.specification.argv != self.baseline.specification.argv
            for c in self.candidates
        ):
            raise ValueError("CAMPAIGN_INPUT_REBIND_FORBIDDEN")
        if (
            not self.candidate_diffs
            or any(not d for d in self.candidate_diffs)
            or len(self.candidate_diffs) != len(self.candidates)
        ):
            raise ValueError("CAMPAIGN_EFFECTIVE_DIFF_REQUIRED")
        if self.candidate_diffs != tuple(c.diff_from(self.baseline) for c in self.candidates):
            raise ValueError("CAMPAIGN_DIFF_CHANGED")
        immutable = set(type(self.baseline.specification).model_fields) - {
            "created_at",
            "resource_limits",
            "harness_id",
            "parent_harness_id",
            "version",
        }
        for candidate in self.candidates:
            if any(
                getattr(candidate.specification, field)
                != getattr(self.baseline.specification, field)
                for field in immutable
            ):
                raise ValueError("CAMPAIGN_IMMUTABLE_HARNESS_FIELD_CHANGED")
        if (
            any(o.evidence_scope != self.evaluation_scope for o in self.observations)
            or self.problem.scope != self.evaluation_scope
            or self.decision.get("optimization_verified") is not False
            or self.decision.get("execution_authority") is not False
        ):
            raise ValueError("CAMPAIGN_EVIDENCE_SCOPE_CHANGED")
        return self


class AdaptationCampaignState(Contract):
    payload_kind: Literal["HARNESS_ADAPTATION_CAMPAIGN_V1"] = "HARNESS_ADAPTATION_CAMPAIGN_V1"
    campaign_id: str
    cycles: tuple[AdaptationCycle, ...] = Field(default=(), max_length=64)
    reports: SessionAudit = Field(default_factory=SessionAudit)
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def unique(self):
        if len({c.cycle_id for c in self.cycles}) != len(self.cycles):
            raise ValueError("CAMPAIGN_DUPLICATE_CYCLE")
        keys = [
            (
                c.baseline.binding.agent_source_sha256,
                c.baseline.binding.hardware_sha256,
                c.problem.kind,
                tuple(content_hash(d) for d in c.candidate_diffs),
            )
            for c in self.cycles
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("CAMPAIGN_REPEAT_NOT_NEW_CYCLE")
        return self
