"""Personal conversation checkpoints. Proposals and recommendations confer no authority."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .decision_advisor import AdvisorInput, HarnessCandidateProposal, HarnessCandidateProposals

Reason = Literal[
    "LOWER_MEMORY",
    "LOWER_LATENCY",
    "BALANCED_RESOURCES",
    "STABILITY_MARGIN",
    "CORE_CONSTRAINTS",
    "MEASURED_BASELINE",
    "UNCALIBRATED_SIGNAL_ONLY",
]
Assumption = Literal["PERFORMANCE_UNKNOWN", "REQUIREMENTS_DECLARED", "NO_BENCHMARK"]


class ConversationalCandidate(HarnessCandidateProposal):
    environment: Literal["INHERIT_CONFIRMED_PREPARATION"]
    reason: Reason
    assumptions: tuple[Assumption, ...] = Field(min_length=1, max_length=3)


class ConversationalCandidates(HarnessCandidateProposals):
    candidates: tuple[ConversationalCandidate, ...] = Field(min_length=1, max_length=3)


class HarnessRecommendation(Contract):
    candidate_id: UUID
    reasons: tuple[Reason, ...] = Field(min_length=1, max_length=4)
    disagrees_with_laya: bool
    unknowns: tuple[Assumption, ...] = Field(min_length=1, max_length=3)
    execution_authority: Literal[False] = False


class HarnessWorkflowState(Contract):
    workflow_id: UUID = Field(default_factory=uuid4)
    session_id: UUID
    agent_id: UUID
    target_id: UUID
    host_id: UUID
    binding_sha256: SHA256
    prompt_sha256: SHA256
    expires_at: AwareDatetime
    purpose: Literal["INITIAL", "ADAPTATION"] = "INITIAL"
    stage: Literal[
        "PROPOSING",
        "PROPOSED",
        "SCORING",
        "SCORED",
        "RECOMMENDING",
        "RECOMMENDED",
        "CONFIRMING",
        "CONFIRMED",
        "PREVIEWED",
        "SAVING",
        "SAVED",
        "BLOCKED",
    ] = "PROPOSING"
    proposals: ConversationalCandidates | None = None
    context: AdvisorInput | None = None
    advisor_record_sha256: SHA256 | None = None
    recommendation: HarnessRecommendation | None = None
    selected_candidate_id: UUID | None = None
    selected_preparation_sha256: SHA256 | None = None
    preview_sha256: SHA256 | None = None
    error_stage: (
        Literal["PROPOSING", "SCORING", "RECOMMENDING", "CONFIRMING", "PREVIEW", "SAVING"] | None
    ) = None
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def bound_candidates(self):
        if self.context is not None:
            ids = {c.candidate_id for c in self.context.candidates}
            if self.proposals is None or not ids <= {
                c.candidate_id for c in self.proposals.candidates
            }:
                raise ValueError("HARNESS_WORKFLOW_CANDIDATE_SET_CHANGED")
            proposed = {c.candidate_id: c.resources for c in self.proposals.candidates}
            if (
                self.proposals.purpose != self.purpose
                or self.context.scoring is None
                or self.context.scoring.purpose != self.purpose
                or any(c.resources != proposed[c.candidate_id] for c in self.context.candidates)
            ):
                raise ValueError("HARNESS_WORKFLOW_RESOURCES_CHANGED")
            if any(
                c.compatibility != "FIT" or c.resource_policy != "PASS"
                for c in self.context.candidates
            ):
                raise ValueError("HARNESS_WORKFLOW_CORE_REJECTED")
            if any(
                c is not None and c not in ids
                for c in (
                    self.selected_candidate_id,
                    self.recommendation.candidate_id if self.recommendation else None,
                )
            ):
                raise ValueError("HARNESS_WORKFLOW_UNKNOWN_CANDIDATE")
        return self
