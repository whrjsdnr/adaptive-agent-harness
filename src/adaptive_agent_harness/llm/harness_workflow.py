"""Explicit conversation steps over the existing provider, Core, Worker and Builder.

Every side effect is reserved durably before dispatch. Recovery restores evidence,
never an approval, in-flight action or a volatile artifact preview.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from adaptive_agent_harness.advisor.choice_workflow import completed_choice_support
from adaptive_agent_harness.advisor.reasoning import reasoning_support
from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor, proposal_schema
from adaptive_agent_harness.advisor.service import DecisionAdvisorService
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import HarnessCandidateProposals
from adaptive_agent_harness.contracts.harness_workflow import (
    ConversationalCandidates,
    HarnessRecommendation,
    HarnessWorkflowState,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaChoiceRequest
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.llm.providers import validate_structured
from adaptive_agent_harness.llm.tools import CoreTools

if TYPE_CHECKING:
    from adaptive_agent_harness.advisor.personal_worker import PersonalLayaChoiceExecutor
    from adaptive_agent_harness.contracts.incubation import BenchmarkResult, HarnessSpecification
    from adaptive_agent_harness.contracts.reasoning_support import ReasoningSupport

    from .orchestrator import InteractiveOrchestrator
    from .session import Session

REASONS = [
    "LOWER_MEMORY",
    "LOWER_LATENCY",
    "BALANCED_RESOURCES",
    "STABILITY_MARGIN",
    "CORE_CONSTRAINTS",
    "MEASURED_BASELINE",
    "UNCALIBRATED_SIGNAL_ONLY",
]
ASSUMPTIONS = ["PERFORMANCE_UNKNOWN", "REQUIREMENTS_DECLARED", "NO_BENCHMARK"]


def candidate_schema(
    purpose: str, *, resource_options=None, candidate_ids=None, parallelism=False
) -> dict[str, Any]:
    schema = proposal_schema(purpose)
    item = schema["properties"]["candidates"]["items"]
    item["properties"]["candidate_id"].update(
        minLength=36, maxLength=36, description="A unique lowercase UUID string, not A/B/C labels."
    )
    item["properties"].update(
        environment={"type": "string", "enum": ["INHERIT_CONFIRMED_PREPARATION"]},
        reason={"type": "string", "enum": REASONS},
        assumptions={
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {"type": "string", "enum": ASSUMPTIONS},
        },
    )
    item["required"] += ["environment", "reason", "assumptions"]
    if candidate_ids is not None:
        item["properties"]["candidate_id"]["enum"] = [str(i) for i in candidate_ids]
    if resource_options is not None:
        resources = item["properties"]["resources"]["properties"]
        resources["cpu_cores"]["enum"] = sorted({r.cpu_cores for r in resource_options})
        resources["ram_bytes"]["enum"] = sorted({r.ram_bytes for r in resource_options})
    if parallelism:
        item["properties"]["parallelism"] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "workers": {"type": "integer", "enum": [1, 2, 4]},
                "mechanism": {"type": "string", "enum": ["PROCESS_POOL_SPAWN"]},
                "seed": {"type": "integer", "enum": [0]},
                "work_hashes": {"type": "integer", "enum": [32000]},
            },
            "required": ["workers", "mechanism", "seed", "work_hashes"],
        }
        item["required"].append("parallelism")
        item["properties"]["change_scope"]["enum"] = ["HARNESS_PARALLELISM"]
    return schema


def recommendation_schema(ids: Iterable[UUID]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "candidate_id": {"type": "string", "enum": [str(i) for i in ids]},
            "reasons": {
                "type": "array",
                "minItems": 1,
                "maxItems": 4,
                "items": {"type": "string", "enum": REASONS},
            },
            "disagrees_with_laya": {"type": "boolean"},
            "unknowns": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {"type": "string", "enum": ASSUMPTIONS},
            },
        },
        "required": ["candidate_id", "reasons", "disagrees_with_laya", "unknowns"],
    }


class PersonalHarnessWorkflow:
    def __init__(self, orchestrator: InteractiveOrchestrator) -> None:
        self.loop = orchestrator
        self.prepared_loop = None

    @property
    def session(self) -> Session:
        return self.loop.session

    @property
    def state(self) -> HarnessWorkflowState | None:
        return self.session.state.harness_workflow

    def _binding(self):
        # Probe-generated IDs are logical labels, not hardware evidence. Keep
        # them separately for Core report reconstruction after a process restart.
        t = self.loop.tools
        from .session import policy_hash

        return content_hash(
            {
                "context": t.context_hash,
                "target": t.target.model_dump(
                    mode="json", exclude={"target_id", "based_on_host_id"}
                ),
                "host": t.host.model_dump(mode="json", exclude={"host_id"}),
                "requirements": t.agent.requirements.model_dump(mode="json"),
                "preparation": t.preparation.model_dump(mode="json") if t.preparation else None,
                "policy": policy_hash(),
            }
        )

    def _save(self, stage, *, kind="ADVISOR", approval=None, **updates):
        state = HarnessWorkflowState.model_validate_json(
            self.state.model_copy(update={"stage": stage, **updates}).model_dump_json()
        )
        self.session.event(
            kind,
            content_hash(state.model_dump(mode="json")),
            approval=content_hash(approval.model_dump(mode="json")) if approval else None,
            approval_reference=approval.approval_id if approval else None,
            harness_workflow=state,
        )

    def _block(self, stage):
        self.prepared_loop = None
        if self.session.failed:
            return  # Preserve the original storage error; no dispatch or recovery from failed state.
        self._save("BLOCKED", kind="ERROR", error_stage=stage)

    def _verify(self, stages):
        self.loop.tools.verify()
        if self.session.failed or self.session.store.load() != self.session.state:
            raise ValueError("HARNESS_SESSION_EVIDENCE_CHANGED")
        s = self.state
        if s is None or s.stage not in stages:
            raise ValueError("HARNESS_TRANSITION_DENIED_NO_AUTOMATIC_REPLAY")
        if (
            s.session_id != self.session.state.session_id
            or s.binding_sha256 != self._binding()
            or datetime.now(UTC) >= s.expires_at
        ):
            raise ValueError("HARNESS_CONTEXT_CHANGED_OR_EXPIRED")
        if s.context is not None:
            from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
            from adaptive_agent_harness.optimizer.advisor import candidate_context

            agent = self.loop.tools.agent
            if agent.agent_id != s.agent_id:
                agent = AgentAnalyzer().analyze(
                    self.loop.tools.project,
                    agent_id=s.agent_id,
                    operational_requirements=agent.requirements,
                    include_requirement_analysis=True,
                )
            fresh = candidate_context(
                agent,
                self.loop.tools.target.model_copy(
                    update={"target_id": s.target_id, "based_on_host_id": s.host_id}
                ),
                {c.candidate_id: c.resources for c in s.context.candidates},
                objective=s.context.objective,
                benchmark=s.context.benchmark,
            )
            if (
                fresh.source_sha256 != s.context.source_sha256
                or fresh.target_sha256 != s.context.target_sha256
                or content_hash([c.model_dump(mode="json") for c in fresh.candidates])
                != content_hash(
                    [
                        c.model_dump(mode="json", exclude={"parallelism"})
                        for c in s.context.candidates
                    ]
                )
            ):
                raise ValueError("HARNESS_CORE_EVIDENCE_CHANGED")

    def propose(
        self,
        prompt: str,
        *,
        purpose: str = "INITIAL",
        objective: str = "MEMORY",
        baseline_metrics: Sequence[BenchmarkResult] = (),
        baseline_harness: HarnessSpecification | None = None,
        resource_options=None,
        candidate_ids=None,
        parallelism: bool = False,
    ) -> dict[str, Any]:
        """Natural input is volatile. Missing execution facts go to Guided Preparation."""
        tools = self.loop.tools
        tools.verify()
        if (
            parallelism
            and tools.project
            != Path(__file__).absolute().parents[3] / "tests/fixtures/parallel_cpu_agent"
        ):
            raise ValueError("PARALLEL_FIXTURE_CONTEXT_REQUIRED")
        if self.state is not None:
            raise ValueError("HARNESS_WORKFLOW_ALREADY_RESERVED")
        if tools.preparation is None:
            raise ValueError("HARNESS_PREPARATION_REQUIRED_USE_QUESTIONS")
        cfg = tools.advisor_configuration
        if cfg is None or cfg.mode != "ADVISORY":
            raise ValueError("HARNESS_ADVISORY_CONFIGURATION_REQUIRED")
        h = tools.target.hardware
        if any(
            v is None
            for v in (h.resources.cpu_cores.value, h.resources.ram_bytes.value, h.gpu_present.value)
        ):
            raise ValueError("HARNESS_HARDWARE_CONFIRMATION_REQUIRED")
        if purpose not in ("INITIAL", "ADAPTATION"):
            raise ValueError("SCORING_PURPOSE_INVALID")
        if purpose == "ADAPTATION" and (not baseline_metrics or baseline_harness is None):
            raise ValueError("HARNESS_MEASURED_BASELINE_REQUIRED")
        state = HarnessWorkflowState(
            session_id=self.session.state.session_id,
            agent_id=tools.agent.agent_id,
            target_id=tools.target.target_id,
            host_id=tools.host.host_id,
            binding_sha256=self._binding(),
            prompt_sha256=content_hash(prompt),
            expires_at=datetime.now(UTC)
            + timedelta(seconds=self.loop.provider.configuration.max_session_seconds),
            purpose=purpose,
        )
        self.session.event(
            "OPEN", content_hash(state.model_dump(mode="json")), harness_workflow=state
        )
        try:
            scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg))
            # Validate measured baseline before any transmission, even for injected providers.
            baseline = ()
            if purpose == "ADAPTATION":
                seed = scorer.adaptation_context(
                    tools.target,
                    tools.agent,
                    baseline_metrics,
                    {UUID(int=1): tools.preparation.request.resource_limits},
                    objective=objective,
                    baseline_harness=baseline_harness,
                )
                baseline = seed.benchmark
            schema = candidate_schema(
                purpose,
                resource_options=resource_options,
                candidate_ids=candidate_ids,
                parallelism=parallelism,
            )
            response, _ = self.loop.structured_preparation(
                prompt,
                schema,
                {
                    "cpu_capacity": h.resources.cpu_cores.value,
                    "ram_capacity_bytes": h.resources.ram_bytes.value,
                    "gpu_present": h.gpu_present.value,
                    "confirmed_resource_budget": tools.preparation.request.resource_limits.model_dump(
                        mode="json", exclude={"schema_version", "created_at"}
                    ),
                    "purpose": purpose,
                    "objective": objective,
                    "baseline_summary": [m.model_dump(mode="json") for m in baseline],
                },
                candidate_mode=True,
            )
            self._verify({"PROPOSING"})
            raw = json.loads(response.text)
            validate_structured(raw, schema)
            proposals = ConversationalCandidates.model_validate(raw)
            core_proposals = HarnessCandidateProposals.model_validate(
                {
                    "purpose": proposals.purpose,
                    "candidates": [
                        c.model_dump(mode="json", exclude={"environment", "reason", "assumptions"})
                        for c in proposals.candidates
                    ],
                }
            )
            context = (
                scorer.initial_context(
                    tools.target, tools.agent, core_proposals, objective=objective
                )
                if purpose == "INITIAL"
                else scorer.adaptation_context(
                    tools.target,
                    tools.agent,
                    baseline_metrics,
                    core_proposals,
                    objective=objective,
                    baseline_harness=baseline_harness,
                )
            )
            self._save("PROPOSED", proposals=proposals, context=context)
            return self.review()
        except (ValueError, OSError, RuntimeError):
            self._block("PROPOSING")
            raise

    def review(self) -> dict[str, Any]:
        self._verify({"PROPOSED", "SCORED", "RECOMMENDED", "CONFIRMED", "PREVIEWED", "SAVED"})
        return {
            "workflow": self.state.model_dump(mode="json"),
            "execution_authority": False,
            "resource_usage": "CONFIGURED_LIMITS_NOT_MEASURED_CONSUMPTION",
        }

    def score(
        self, request: PersonalLayaChoiceRequest, executor: PersonalLayaChoiceExecutor
    ) -> ReasoningSupport:
        self._verify({"PROPOSED"})
        if self.loop.review_tools_only:
            raise ValueError("HARNESS_REVIEW_ONLY_NO_DISPATCH")
        request = PersonalLayaChoiceRequest.model_validate_json(request.model_dump_json())
        if request.context.digest != self.state.context.digest:
            raise ValueError("HARNESS_SCORING_REQUEST_CHANGED")
        try:
            approval = self.loop.grant(request.model_dump(mode="json"), IntegrationAction.TOOL)
            self._save("SCORING", kind="TOOL_INTENT", approval=approval)
            receipt = executor.run(request, approval)
            self.session.event(
                "TOOL_RESULT", request.digest, result=content_hash(receipt.model_dump(mode="json"))
            )
            self._verify({"SCORING"})
            preserved = receipt.preserved_result
            if (
                receipt.request_sha256 != request.digest
                or receipt.approval_id != approval.approval_id
                or preserved is None
                or preserved.states[-1] != "RESULT_ACCEPTED"
            ):
                raise ValueError("HARNESS_ACCEPTED_RECEIPT_REQUIRED")
            from pathlib import Path

            raw, _ = read_regular(
                Path(request.output_root),
                preserved.path,
                16384,
                reject_hardlinks=True,
                expected_owner=os.getuid(),
            )
            if hashlib.sha256(raw).hexdigest() != preserved.sha256:
                raise ValueError("HARNESS_RESULT_SUMMARY_CHANGED")
            record, support = completed_choice_support(
                request, receipt, self.loop.tools.advisor_configuration
            )
            self.session.record_advice(record)
            self._save("SCORED", advisor_record_sha256=record.digest)
            return support
        except (ValueError, OSError, RuntimeError):
            self._block("SCORING")
            raise

    def _support(self):
        records = [
            r
            for r in self.session.state.advisor_records
            if r.digest == self.state.advisor_record_sha256
        ]
        if len(records) != 1 or records[0].input_sha256 != self.state.context.digest:
            raise ValueError("HARNESS_ADVICE_EVIDENCE_CHANGED")
        support = reasoning_support(records[0], self.loop.tools.advisor_configuration)
        if support is None or support.status != "ADVISORY" or support.choice_signal is None:
            raise ValueError("HARNESS_ACCEPTED_CHOICE_REQUIRED")
        return support

    def recommend(self, *, measured_trials=()) -> dict[str, Any]:
        self._verify({"SCORED"})
        try:
            support = self._support()
            if measured_trials:
                from adaptive_agent_harness.benchmark.paired import measured_reasoning_support

                support = measured_reasoning_support(support, measured_trials)
            schema = recommendation_schema(support.comparison_set)
            self._save("RECOMMENDING")
            response, _ = self.loop.structured_preparation(
                "Compare the allowed candidates using Core evidence and untrusted numeric ReasoningSupport. "
                "Recommend one; explain disagreement through reasons. No adoption or authority. "
                "Return candidate_id, reasons, disagrees_with_laya, unknowns only.",
                schema,
                support.model_dump(mode="json"),
                reasoning_mode=True,
            )
            self._verify({"RECOMMENDING"})
            raw = json.loads(response.text)
            validate_structured(raw, schema)
            recommendation = HarnessRecommendation.model_validate(raw)
            if recommendation.disagrees_with_laya != (
                recommendation.candidate_id != support.choice_signal.model_selected_candidate_id
            ):
                raise ValueError("HARNESS_DISAGREEMENT_REASON_REQUIRED")
            self._save("RECOMMENDED", recommendation=recommendation)
            return self.review()
        except (ValueError, OSError, RuntimeError):
            self._block("RECOMMENDING")
            raise

    def _selected_tools(self, candidate_id):
        c = next(c for c in self.state.context.candidates if c.candidate_id == candidate_id)
        prep = self.loop.tools.preparation
        if c.parallelism is not None:
            expected = Path(__file__).absolute().parents[3] / "tests/fixtures/parallel_cpu_agent"
            argv = prep.request.argv
            if (
                self.loop.tools.project != expected
                or len(argv) != 6
                or argv[2] != "--workers"
                or argv[4:] != ("--rounds", "1000")
            ):
                raise ValueError("PARALLEL_RUNTIME_CONFIRMATION_REQUIRES_EXACT_PLAN")
            prep = prep.model_copy(
                update={
                    "request": prep.request.model_copy(
                        update={"argv": (*argv[:3], str(c.parallelism.workers), *argv[4:])}
                    )
                }
            )
        prep = AgentPreparation.model_validate_json(
            prep.model_copy(
                update={"request": prep.request.model_copy(update={"resource_limits": c.resources})}
            ).model_dump_json()
        )
        tools = CoreTools(self.loop.tools.project, self.loop.tools.output, preparation=prep)
        tools.verify()
        return tools

    def confirm(self, candidate_id: UUID | str) -> dict[str, Any]:
        self._verify({"RECOMMENDED"})
        if self.loop.review_tools_only:
            raise ValueError("HARNESS_REVIEW_ONLY_NO_DISPATCH")
        candidate_id = UUID(str(candidate_id))
        if candidate_id not in {c.candidate_id for c in self.state.context.candidates}:
            raise ValueError("HARNESS_UNKNOWN_CANDIDATE")
        try:
            tools = self._selected_tools(candidate_id)
            review = {
                "operation": "CONFIRM_HARNESS_CANDIDATE",
                "workflow_sha256": content_hash(self.state.model_dump(mode="json")),
                "candidate_id": str(candidate_id),
                "preparation": tools.preparation.model_dump(mode="json"),
                "execution_authority": False,
                "artifact_write_authority": False,
            }
            approval = self.loop.grant(review, IntegrationAction.TOOL)
            self._verify({"RECOMMENDED"})
            self._save(
                "CONFIRMED",
                kind="TOOL_INTENT",
                approval=approval,
                selected_candidate_id=candidate_id,
                selected_preparation_sha256=content_hash(tools.preparation.model_dump(mode="json")),
            )
            return self.review()
        except (ValueError, OSError, RuntimeError):
            self._block("CONFIRMING")
            raise

    def preview(self) -> dict[str, Any]:
        self._verify({"CONFIRMED", "PREVIEWED"})
        try:
            from .orchestrator import InteractiveOrchestrator

            tools = self._selected_tools(self.state.selected_candidate_id)
            if (
                content_hash(tools.preparation.model_dump(mode="json"))
                != self.state.selected_preparation_sha256
            ):
                raise ValueError("HARNESS_SELECTED_PREPARATION_CHANGED")
            loop = InteractiveOrchestrator(
                self.loop.provider,
                tools,
                self.session,
                self.loop.approve,
                emit=self.loop.emit,
                tool_scope=self.loop.tool_scope,
                review_tools_only=self.loop.review_tools_only,
            )
            review = loop.preview_harness()
            self.prepared_loop = loop
            self._save("PREVIEWED", preview_sha256=content_hash(review))
            return review
        except (ValueError, OSError, RuntimeError):
            self._block("PREVIEW")
            raise

    def save(self) -> Any:
        self._verify({"PREVIEWED"})
        if self.prepared_loop is None:
            raise ValueError("HARNESS_FRESH_PREVIEW_REQUIRED_AFTER_RESUME")
        try:
            review = self.prepared_loop.tools.review("generate_docker_artifacts", {})
            if content_hash(review) != self.state.preview_sha256:
                raise ValueError("HARNESS_PREVIEW_CHANGED")
            self._save("SAVING", kind="TOOL_INTENT")
            result = (
                self.prepared_loop.save_preview()
            )  # Existing exact PACKAGE gate and atomic writer.
            self._save("SAVED", kind="TOOL_RESULT")
            return result
        except (ValueError, OSError, RuntimeError):
            self._block("SAVING")
            raise
