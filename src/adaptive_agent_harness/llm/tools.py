"""Allowlisted Core tools: model selects names, never paths, code, commands or permissions."""

import hashlib
import json
import platform
import sys
from pathlib import Path
from uuid import UUID, uuid4

from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
from adaptive_agent_harness.contracts import AgentProfile
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.llm import ToolInput, ToolResult
from adaptive_agent_harness.contracts.profiles import ResourceLimits, TargetProfile
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.harness._utils import canonical_json, read_regular, write_package
from adaptive_agent_harness.orchestration.bootstrap import analyze, local_profile
from adaptive_agent_harness.orchestration.readiness import runtime_capability
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

PACKAGE_TOOLS = frozenset(
    {
        "generate_docker_artifacts",
        "generate_incubation_review",
        "generate_adaptation_artifacts",
        "evaluate_adaptation_campaign",
        "evaluate_io_adaptation",
    }
)

TOOLS = {
    "inspect_io_adaptation": "Read source-bound stored Storage Profile, I/O candidates, historical pressure and approval state; never execute a Payload.",
    "evaluate_io_adaptation": "Reevaluate the registered stored I/O profile/trace via existing Planner/Pareto/SQLite into a new offline artifact; never execute.",
    "evaluate_adaptation_campaign": "Evaluate eleven Harness-only OFFLINE FIXTURE scenarios using Planner/Pareto/SQLite. Never execute an Agent or claim measured performance.",
    "inspect_gazebo_world": "Inspect source-bound Gazebo resources and exact non-executable relocation candidates.",
    "diagnose_adaptation": "Reuse Resolver/Planner/Porting to classify blockers and evaluate source-bound candidates.",
    "generate_adaptation_artifacts": "Publish reviewed configuration candidates only; no image, install, simulation or Agent execution.",
    "inspect_hardware": "Read local CPU/RAM/OS capabilities without daemon or network access.",
    "analyze_agent": "Statically analyze the configured Agent. Never import or execute it.",
    "inspect_requirements": "Inspect source-bound requirement evidence, preserving UNKNOWN.",
    "compare_compatibility": "Compare static Agent evidence and the configured local Target.",
    "generate_harness_plan": "Generate a structured Harness plan; entrypoint/image must be human configured.",
    "inspect_dependencies": "Read declared dependencies; no resolution network or installation.",
    "plan_container": "Preview validated Container Builder files, hashes and creation diff.",
    "generate_docker_artifacts": "Publish the exact reviewed package to a new directory; no Docker execution.",
    "inspect_runtime_capability": "Read runtime capability; untested isolation stays UNKNOWN.",
    "inspect_incubation_results": "Read existing measured results via the existing SQLite store.",
    "plan_optimization": "Use measured Baseline receipts with existing Candidate Planner; never fabricate measurements.",
    "plan_incubation": "Review the existing measured incubation pipeline and missing prerequisites.",
    "generate_incubation_review": "Create an exact existing Baseline review, never execute it.",
    "inspect_failure": "Classify a human-selected Receipt; no automatic patch or retry.",
}


class CoreTools:
    def __init__(
        self,
        project: Path,
        output: Path,
        *,
        preparation=None,
        platform_root=None,
        receipt=None,
        incubation_input=None,
        advisor_configuration=None,
        target: TargetProfile | None = None,
        verified_agent: AgentProfile | None = None,
        io_evidence=None,
    ):
        self.advisor_configuration = advisor_configuration
        self.io_evidence = io_evidence
        self._advisor_service = None
        self.incubation_input = incubation_input
        self.incubation_preview = None
        self._diagnosis = self._diagnosis_report = self._diagnosis_files = None
        self._diagnosis_package_name = "adaptation-" + uuid4().hex
        self._campaign_name = "campaign-" + uuid4().hex
        self.project, self.output = project.absolute(), output.absolute()
        self.preparation, self.platform_root, self.receipt = preparation, platform_root, receipt
        if self.output.is_relative_to(self.project) or self.project.is_relative_to(self.output):
            raise ValueError("INTERACTIVE_OUTPUT_SOURCE_OVERLAP")
        if verified_agent is not None and (
            preparation is None
            or Path(verified_agent.source.root).absolute() != self.project
            or any(
                preparation.request.source_files.get(name) != digest
                for name, digest in verified_agent.source.file_hashes.items()
            )
            or verified_agent.requirements != preparation.requirements
        ):
            raise ValueError("INTERACTIVE_VERIFIED_SOURCE_BINDING_MISMATCH")
        # Host-side caller already rehashed this registered Source in the same request.
        # Tool arguments cannot supply this constructor-only object.
        self.agent = verified_agent or analyze(
            self.project, preparation.requirements if preparation else None
        )
        if preparation is not None and not preparation.request.source_files:
            preparation = preparation.model_copy(
                update={
                    "request": preparation.request.model_copy(
                        update={
                            "source_files": self.agent.source.file_hashes,
                        }
                    ),
                }
            )
            self.preparation = preparation
        self.host = local_profile()
        limits = preparation.request.resource_limits if preparation else None
        self.registered_target_sha256 = None
        if target is not None:
            target = TargetProfile.model_validate_json(target.model_dump_json())
            self.registered_target_sha256 = content_hash(target.model_dump(mode="json"))
            self.target = (
                TargetProfile.simulate_resources(
                    self.host,
                    target.simulated_limits,
                    "Registered local resource simulation; refreshed host observation, not device proof",
                )
                if target.simulated_limits is not None
                else target
            )
        else:
            self.target = TargetProfile.simulate_resources(
                self.host,
                limits or ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2),
                "interactive configured budget; not measured requirement",
            )
        self.plan = self.files = self.manifest = None
        self._source = self.agent.source.content_sha256
        self.requirements_hash = content_hash(
            self.agent.requirement_analysis.model_dump(mode="json")
        )
        self.context_hash = content_hash(
            {
                **self._advisor_binding(),
                "source": self._source,
                "requirements": self.agent.requirement_analysis.analyzed_files,
                "incubation_input": incubation_input.model_dump(mode="json")
                if incubation_input
                else None,
                "platform_root": str(platform_root) if platform_root else None,
                "receipt": str(receipt) if receipt else None,
                "host": {
                    "os": platform.system(),
                    "architecture": platform.machine(),
                    "python": platform.python_version(),
                },
                "preparation": preparation.model_dump(mode="json") if preparation else None,
                "registered_target_sha256": self.registered_target_sha256,
                "output": str(self.output),
                "policy": "INTERACTIVE_NO_EXECUTION_V1",
                **({"io_evidence": io_evidence} if io_evidence is not None else {}),
            }
        )
        self._planning_fingerprint = self.planning_fingerprint()

    def _advisor_binding(self):
        cfg = self.advisor_configuration
        return (
            {
                "decision_advisor": cfg.model_dump(mode="json"),
                "advisor_hardware": {
                    "platform": self.host.hardware.platform.model_dump(mode="json"),
                    "cpu": self.host.hardware.resources.cpu_cores.model_dump(mode="json"),
                    "ram": self.host.hardware.resources.ram_bytes.model_dump(mode="json"),
                    "gpu": self.host.hardware.gpu_present.model_dump(mode="json"),
                },
            }
            if cfg is not None and cfg.mode != "DISABLED"
            else {}
        )

    def advise_candidates(self, candidates, *, objective="UNKNOWN", benchmark=(), failures=()):
        """Independent sidecar over the current Core context; never selects or executes a candidate."""
        from adaptive_agent_harness.advisor.service import DecisionAdvisorService
        from adaptive_agent_harness.optimizer.advisor import candidate_context

        self.verify()
        if self._advisor_service is None:
            self._advisor_service = DecisionAdvisorService(self.advisor_configuration)
        context = candidate_context(
            self.agent,
            self.target,
            candidates,
            objective=objective,
            benchmark=benchmark,
            failures=failures,
        )
        return self._advisor_service.evaluate_candidates(context)

    def score_initial_harness(self, candidates, *, objective="UNKNOWN"):
        from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
        from adaptive_agent_harness.advisor.service import DecisionAdvisorService

        self.verify()
        if self._advisor_service is None:
            self._advisor_service = DecisionAdvisorService(self.advisor_configuration)
        return HarnessScoringAdvisor(self._advisor_service).score_initial_harness(
            self.target, self.agent, candidates, objective=objective
        )

    def score_adaptation_candidates(self, baseline_metrics, candidates, *, objective="UNKNOWN"):
        """Explicit measured Optimizer sidecar; does not change plans or run candidates."""
        from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
        from adaptive_agent_harness.advisor.service import DecisionAdvisorService

        self.verify()
        if self._advisor_service is None:
            self._advisor_service = DecisionAdvisorService(self.advisor_configuration)
        return HarnessScoringAdvisor(self._advisor_service).score_adaptation_candidates(
            self.target, self.agent, baseline_metrics, candidates, objective=objective
        )

    def close_advisor(self):
        if self._advisor_service:
            self._advisor_service.close()
            self._advisor_service = None

    def planning_fingerprint(self):
        from .session import policy_hash

        return content_hash(
            {
                **self._advisor_binding(),
                "target": self.target.model_dump(mode="json"),
                "host": self.host.model_dump(mode="json"),
                "preparation": self.preparation.model_dump(mode="json")
                if self.preparation
                else None,
                "policy": policy_hash(),
            }
        )

    def preparation_proposal(self):
        """Local evidence only; never fabricate an executable request from static imports."""
        return {
            "source_sha256": self._source,
            "requirement_report_sha256": self.requirements_hash,
            "suggestions": {
                "source_files": self.agent.source.file_hashes,
                "entrypoint_candidates": [
                    e.model_dump(mode="json") for e in self.agent.entrypoints
                ],
                "declared_dependencies": [
                    d.model_dump(mode="json") for d in self.agent.dependencies
                ],
            },
            "human_confirmation_required": []
            if self.preparation
            else [
                "image_digest",
                "argv",
                "cpu_ram_budget",
                "network_policy",
                "credential_requirement",
                "installation_mode",
                "read_only_rootfs_compatibility",
            ],
            "status": "DECLARED" if self.preparation else "BLOCKED",
            "runtime_requirements": "UNKNOWN_UNTIL_CONFIRMED",
            "execution_authority": False,
        }

    def verify(self):
        if self.planning_fingerprint() != self._planning_fingerprint:
            raise ValueError("INTERACTIVE_PLANNING_CONTEXT_CHANGED")

        # Re-probe capacity, not transient free RAM or observation timestamps.
        # Local profiling does not query Docker or execute the Agent.
        def capacity(host):
            h = host.hardware
            return (
                h.platform.os.value,
                h.platform.architecture.value,
                h.resources.cpu_cores.value,
                h.resources.ram_bytes.value,
                h.gpu_present.value,
            )

        if capacity(local_profile()) != capacity(self.host):
            raise ValueError("INTERACTIVE_HARDWARE_CHANGED")
        current = analyze(self.project, self.preparation.requirements if self.preparation else None)
        if current.source.content_sha256 != self._source:
            raise ValueError("INTERACTIVE_SOURCE_CHANGED")
        # Compare analyzed files as well; generated timestamps/IDs are not source evidence.
        if (
            current.requirement_analysis.analyzed_files
            != self.agent.requirement_analysis.analyzed_files
        ):
            raise ValueError("INTERACTIVE_EVIDENCE_CHANGED")

    def catalog(self) -> list[dict]:
        return [
            {
                "name": name,
                "description": description,
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
                "output_schema": ToolResult.model_json_schema(),
                "permission": "PACKAGE" if name in PACKAGE_TOOLS else "INVOKE_TOOL",
                "side_effect": name in PACKAGE_TOOLS,
                "timeout_seconds": 30,
                "cost": 0,
                "evidence_required": True,
            }
            for name, description in TOOLS.items()
        ]

    def public_summary(self, result: ToolResult) -> dict:
        """Small typed facts only, independently selected by the host (not by the LLM)."""
        summary = {
            "tool": result.tool,
            "status": result.status,
            "evidence_sha256": result.evidence_sha256,
            "execution_authority": False,
        }
        if result.tool == "inspect_hardware":
            h = self.host.hardware
            summary["hardware"] = {
                "cpu_cores": h.resources.cpu_cores.value,
                "ram_bytes": h.resources.ram_bytes.value,
                "gpu_present": h.gpu_present.value,
                "os": h.platform.os.value
                if h.platform.os.value in ("Linux", "Windows", "Darwin")
                else "UNKNOWN",
                "architecture": h.platform.architecture.value
                if h.platform.architecture.value in ("x86_64", "aarch64", "arm64")
                else "UNKNOWN",
                "gpu_runtime": "UNKNOWN",
                "user_namespace": "UNKNOWN",
            }
        elif result.tool in ("analyze_agent", "inspect_dependencies", "inspect_requirements"):
            summary["dependency_count"] = len(self.agent.dependencies)
            summary["analyzed_file_count"] = len(self.agent.requirement_analysis.analyzed_files)
            summary["runtime_verified"] = False
            if result.tool == "inspect_dependencies":
                assessment = result.data.get("adaptation_assessment", {})
                summary["adaptation"] = {
                    "automation": assessment.get("automation", "UNKNOWN"),
                    "execution_readiness": assessment.get("execution_readiness", "UNKNOWN"),
                    "dependency_status": assessment.get("dependency_result", {}).get(
                        "status", "UNKNOWN"
                    ),
                    "backend_calls": assessment.get("backend_calls", []),
                    "blocker_codes": [b["code"] for b in assessment.get("blockers", [])],
                    "execution_authority": False,
                }
            if result.tool == "inspect_requirements":
                summary["human_confirmation_required"] = self.preparation_proposal()[
                    "human_confirmation_required"
                ]
        elif result.tool == "inspect_failure":
            summary["observations"] = result.data.get("observations", {})
            summary["cause"] = "UNKNOWN"
        elif result.tool == "compare_compatibility":
            verdict = result.data.get("verdict") or result.data.get("report", {}).get("verdict")
            summary["compatibility"] = (
                verdict
                if verdict in ("FIT", "ADAPT_REQUIRED", "UNSUPPORTED", "UNKNOWN")
                else "UNKNOWN"
            )
            if "decision_advice" in result.data:
                from adaptive_agent_harness.advisor.reasoning import reasoning_support
                from adaptive_agent_harness.contracts.decision_advisor import AdvisorRecord

                self.verify()
                record = AdvisorRecord.model_validate(result.data["decision_advice"])
                if (
                    record.context.source_sha256 != self._source
                    or record.context.target_sha256
                    != content_hash(self.target.model_dump(mode="json"))
                    or self.advisor_configuration is None
                ):
                    raise ValueError("REASONING_CORE_CONTEXT_CHANGED")
                support = reasoning_support(record, self.advisor_configuration)
                if support is not None:
                    summary["reasoning_support"] = support.model_dump(mode="json")
        if result.tool in {
            "inspect_gazebo_world",
            "diagnose_adaptation",
            "generate_adaptation_artifacts",
        }:
            platform = result.data.get("platform_constraints")
            if platform is not None:
                summary["platform_constraints"] = {
                    key: platform[key]
                    for key in (
                        "target_os",
                        "scope",
                        "findings",
                        "cpu_cli_declarations",
                        "runtime_verified",
                    )
                }
            summary["runtime_ready"] = False
            summary["evaluation_complete"] = result.data.get("evaluation_complete", False)
            summary["candidate_files"] = result.data.get(
                "candidate_files", result.data.get("gazebo", {}).get("candidate_files", 0)
            )
            if "package" in result.data:
                summary["package"] = result.data["package"]
            if "candidate_error" in result.data:
                summary["candidate_error"] = result.data["candidate_error"]
        summary["local_details_available"] = True
        return summary

    def schemas(self):
        return [
            {
                "name": name,
                "description": desc,
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            }
            for name, desc in TOOLS.items()
        ]

    def specification(self):
        if self.plan is None:
            if self.preparation is None:
                raise ValueError("HUMAN_AGENT_PREPARATION_REQUIRED")
            request = self.preparation.request
            if (
                request.mounts
                or request.environment_references
                or request.allowed_host_paths
                or request.network.effective_network_mode != "none"
            ):
                raise ValueError("INTERACTIVE_EXTERNAL_BINDING_DENIED")
            if request.installation.mode not in ("NONE", "PREINSTALLED"):
                raise ValueError("INTERACTIVE_INSTALLATION_REVIEW_REQUIRED")
            if request.security.read_only_rootfs_compatible.value is not True:
                raise ValueError("INTERACTIVE_READONLY_COMPATIBILITY_REQUIRED")
            compatibility = CompatibilityEngine().assess(self.agent, self.target)
            hardware = HarnessSpecificationGenerator().plan_hardware(self.agent, self.target)
            connections = PortingManager().plan_connection_contracts(
                self.agent, self.target, hardware
            )
            support = {
                "dependency-manifest.json": canonical_json(
                    {
                        "declared": [d.model_dump(mode="json") for d in self.agent.dependencies],
                        "resolved": False,
                    }
                ),
                "compatibility-report.json": canonical_json(compatibility.model_dump(mode="json")),
                "connection-plan.json": canonical_json(connections.model_dump(mode="json")),
                "runtime-specification.json": canonical_json(
                    {
                        "image": request.image.model_dump(mode="json"),
                        "argv": request.argv,
                        "resources": request.resource_limits.model_dump(mode="json")
                        if request.resource_limits
                        else None,
                        "execution": "NOT_APPROVED",
                    }
                ),
                "approval-review.json": canonical_json(
                    {
                        "status": "REQUESTED",
                        "execution_authority": False,
                        "required": ["BUILD_IMAGE", "EXECUTE_AGENT"],
                        "security_policy": "Existing platform policy; separate user namespace remains required by default",
                    }
                ),
                "test-plan.json": canonical_json(
                    {
                        "static": ["builder.verify", "source fingerprints"],
                        "requires_separate_approval": ["image build", "baseline", "candidate runs"],
                        "unmeasured_cpu_and_ram": "UNKNOWN",
                    }
                ),
            }
            request = request.model_copy(
                update={
                    "source_files": request.source_files or self.agent.source.file_hashes,
                    "support_files": {n: hashlib.sha256(b).hexdigest() for n, b in support.items()},
                }
            )
            self.plan = HarnessSpecificationGenerator().generate(
                self.agent,
                self.target,
                self.host,
                compatibility,
                request,
                operational_requirements=self.preparation.requirements,
            )
            self.files, self.manifest = ContainerHarnessBuilder().render(
                self.plan, self.agent, self.target, self.host, support_files=support
            )
        return self.plan

    def review(self, name: str, arguments: dict):
        if name not in TOOLS:
            raise ValueError("INTERACTIVE_TOOL_NOT_ALLOWLISTED")
        # Empty schema genuinely means no model-supplied path or policy fields.
        if arguments:
            raise ValueError("INTERACTIVE_TOOL_ARGUMENTS_FORBIDDEN")
        ToolInput.model_validate(arguments)
        self.verify()
        review = {
            "tool": name,
            "arguments": {},
            "context_sha256": self.context_hash,
            "source_sha256": self._source,
            "timeout_seconds": 30,
            "max_output_bytes": 64 * 1024**2,
            "action": "PACKAGE" if name in PACKAGE_TOOLS else "INVOKE_TOOL",
            "side_effect": name in PACKAGE_TOOLS,
            "network": False,
            "execution": False,
            "evidence_required": True,
            "cost": 0,
            "planning_sha256": self._planning_fingerprint,
        }
        if name == "evaluate_adaptation_campaign":
            review["output"] = str(self.output / self._campaign_name)
            review["evaluation_scope"] = "OFFLINE_FIXTURE"
            review["maximum_cycles"] = 11
            review["runtime_execution"] = False
            if self.preparation:
                try:
                    review["baseline_sha256"] = content_hash(
                        self.specification().model_dump(mode="json")
                    )
                except ValueError as error:
                    review["blocker"] = str(error)
        if name in {"inspect_io_adaptation", "evaluate_io_adaptation"}:
            doc = self.io_evidence_document()
            review["io_evidence_sha256"] = content_hash(doc) if doc else None
            if doc is None:
                review["blocker"] = "SOURCE_BOUND_IO_EVIDENCE_REQUIRED"
            if name == "evaluate_io_adaptation":
                review["output"] = str(self.output / (self._campaign_name + "-io"))
        if name == "generate_harness_plan" and self.preparation is not None:
            try:
                self.specification()
            except ValueError as error:
                if str(error) not in {
                    "INTERACTIVE_READONLY_COMPATIBILITY_REQUIRED",
                    "INTERACTIVE_EXTERNAL_BINDING_DENIED",
                    "INTERACTIVE_INSTALLATION_REVIEW_REQUIRED",
                }:
                    raise
                review["blocker"] = str(error)
        if name in {"inspect_gazebo_world", "diagnose_adaptation", "generate_adaptation_artifacts"}:
            self.diagnosis().verify()
            review["support_sha256"] = self._diagnosis.fingerprint
            review["support_root"] = str(self._diagnosis.root)
            if name == "generate_adaptation_artifacts":
                review["output"] = str(self.output / self._diagnosis_package_name)
                review["output_root"] = str(self.output)
                review["max_artifact_bytes"] = 256 * 1024**2
                review["artifact_bytes"] = sum(len(b) for b, _ in self._diagnosis_files.values())
                if review["artifact_bytes"] > review["max_artifact_bytes"]:
                    raise ValueError("INTERACTIVE_ADAPTATION_ARTIFACT_LIMIT")
                review["files"] = {
                    n: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
                    for n, (b, _) in self._diagnosis_files.items()
                }
                review["configuration_changes"] = self._diagnosis.changes
                review["runtime_ready"] = False
                if Path(review["output"]).exists():
                    raise ValueError("INTERACTIVE_OUTPUT_EXISTS")
        if name in ("plan_container", "generate_docker_artifacts"):
            self.specification()
            review["output"] = str(self.output / ("harness-" + str(self.plan.harness_id)))
            review["files"] = {
                n: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
                for n, (b, _) in self.files.items()
            }
            review["runtime_review"] = {
                "argv": self.preparation.request.argv,
                "resources": self.preparation.request.resource_limits.model_dump(mode="json")
                if self.preparation.request.resource_limits
                else None,
                "network": self.preparation.request.network.effective_network_mode,
                "execution_authority": False,
                "unknown": [
                    "actual_runtime_compatibility",
                    "user_namespace",
                    "measured_performance",
                ],
                "blockers": ["IMAGE_BUILD_APPROVAL_REQUIRED", "AGENT_EXECUTION_APPROVAL_REQUIRED"],
            }
            # Review generated text locally. Source copies are represented by exact hashes only.
            review["diff"] = {
                n: "--- /dev/null\n+++ "
                + n
                + "\n"
                + "".join("+" + line + "\n" for line in b.decode().splitlines())
                for n, (b, _) in self.files.items()
                if not n.startswith("agent/")
            }
            if Path(review["output"]).exists():
                raise ValueError("INTERACTIVE_OUTPUT_EXISTS")
        if name == "generate_incubation_review":
            self.prepare_incubation()
            path, data = self.incubation_preview
            review["output"] = str(path)
            review["review_sha256"] = content_hash(data)
            review["diff"] = {path.name: canonical_json(data).decode()}
            if path.exists():
                raise ValueError("INTERACTIVE_OUTPUT_EXISTS")
        return review

    def execute(self, review, approval, *, progress=None):
        name = review["tool"]
        fresh = self.review(name, review["arguments"])
        if "durable_intent_sha256" in review:
            from pydantic import TypeAdapter

            from adaptive_agent_harness.contracts.base import SHA256

            digest = TypeAdapter(SHA256).validate_python(review["durable_intent_sha256"])
            fresh = {**fresh, "durable_intent_sha256": digest}
        if content_hash(fresh) != content_hash(review):
            raise ValueError("INTERACTIVE_REVIEW_CHANGED")
        action = IntegrationAction.PACKAGE if name in PACKAGE_TOOLS else IntegrationAction.TOOL
        approval.require(action, content_hash(review))
        if name in {"inspect_io_adaptation", "evaluate_io_adaptation"}:
            doc = self.io_evidence_document()
            if doc is None:
                data = {
                    "status": "BLOCKED",
                    "reason": "SOURCE_BOUND_IO_EVIDENCE_REQUIRED",
                    "runtime_ready": False,
                }
            else:
                data = {
                    "status": "STATIC_VERIFIED",
                    "scope": doc["input"]["evidence_scope"],
                    "storage": doc["input"]["profile"],
                    "candidate_count": len(doc["cycle"]["candidates"]),
                    "decision": doc["cycle"]["decision"],
                    "runtime_ready": False,
                    "approval": "NEW_EXACT_SHA_REQUIRED",
                }
                if name == "evaluate_io_adaptation":
                    from adaptive_agent_harness.contracts.campaign import HarnessCandidate
                    from adaptive_agent_harness.orchestration.adaptation_campaign import (
                        HarnessAdaptationCampaign,
                    )
                    from adaptive_agent_harness.porting.vision_standalone_review import save_once

                    destination = Path(review["output"])
                    destination.mkdir(mode=0o700, parents=True)
                    cycle = HarnessAdaptationCampaign(
                        destination / "campaign.sqlite", self.context_hash
                    ).evaluate_io(
                        "io-storage",
                        HarnessCandidate.model_validate(doc["cycle"]["baseline"]),
                        doc["input"],
                        progress=progress,
                    )
                    save_once(
                        destination / "proposal.json",
                        {
                            "protocol": "IO_ADAPTATION_PROPOSAL_V1",
                            "input": doc["input"],
                            "cycle": cycle.model_dump(mode="json"),
                            "execution_authority": False,
                        },
                    )
                    data.update(
                        proposal=str(destination / "proposal.json"),
                        candidate_count=len(cycle.candidates),
                        decision=cycle.decision,
                    )
        elif name == "evaluate_adaptation_campaign":
            if self.preparation is None or review.get("blocker"):
                data = {
                    "status": "BLOCKED",
                    "reason": review.get("blocker", "HUMAN_AGENT_PREPARATION_REQUIRED"),
                    "evaluation_scope": "OFFLINE_FIXTURE",
                    "evaluated_cycles": 0,
                    "execution_authority": False,
                }
            else:
                from adaptive_agent_harness.harness._utils import no_symlink_ancestors
                from adaptive_agent_harness.orchestration.adaptation_campaign import (
                    fixture_campaign,
                )

                no_symlink_ancestors(self.output)
                self.output.mkdir(mode=0o700, parents=True, exist_ok=True)
                destination = Path(review["output"])
                destination.mkdir(mode=0o700)
                state = fixture_campaign(
                    self.specification(),
                    self.agent,
                    self.target,
                    path=destination / "campaign.sqlite",
                    campaign_id=self.context_hash,
                    on_start=(
                        lambda cycle_id, kind: progress(
                            {"event": "cycle-start", "cycle_id": cycle_id, "problem": kind}
                        )
                    )
                    if progress
                    else None,
                    progress=(
                        lambda c: progress(
                            {
                                "event": "cycle-completed",
                                "cycle_id": c.cycle_id,
                                "decision": c.decision,
                                "scope": "OFFLINE_FIXTURE",
                                "evidence_sha256": content_hash(c.model_dump(mode="json")),
                            }
                        )
                    )
                    if progress
                    else None,
                )
                data = {
                    "status": "OFFLINE_VERIFIED",
                    "evaluation_scope": "OFFLINE_FIXTURE",
                    "evaluated_cycles": len(state.cycles),
                    "checkpoint": str(destination / "campaign.sqlite"),
                    "execution_authority": False,
                    "optimization_verified": False,
                    "cycles": [
                        {
                            "cycle_id": c.cycle_id,
                            "problem": c.problem.kind,
                            "diffs": c.candidate_diffs,
                            "decision": c.decision,
                            "evidence_sha256": content_hash(c.model_dump(mode="json")),
                            "actual_cpu_ram_fps": "UNKNOWN",
                        }
                        for c in state.cycles
                    ],
                }
        elif name == "inspect_gazebo_world":
            data = self.diagnosis().world_report()
        elif name == "diagnose_adaptation":
            self.diagnosis()
            data = self._diagnosis_report
        elif name == "generate_adaptation_artifacts":
            self.diagnosis().verify()
            self.output.mkdir(mode=0o700, exist_ok=True)
            directory = write_package(
                self.output, self._diagnosis_package_name, self._diagnosis_files, private=True
            )
            revalidation = {
                "status": "BLOCKED",
                "reason": self._diagnosis.map_error or "WORLD_SELECTION_REQUIRED",
            }
            if (directory / "maps/world.sdf").exists():
                from adaptive_agent_harness.porting.user_world import inspect_world_resources

                try:
                    inspected = inspect_world_resources(directory / "maps", "world.sdf")
                    revalidation = {
                        "status": "STATIC_RESOURCE_VALIDATED",
                        "report": inspected.model_dump(mode="json"),
                    }
                except ValueError as error:
                    revalidation = {"status": "BLOCKED", "reason": str(error)}
            # Verify all published bytes, including those not referenced by the SDF inspector.
            for name_in_package, (expected, _) in self._diagnosis_files.items():
                actual, _ = read_regular(
                    directory, name_in_package, 64 * 1024**2, reject_hardlinks=True
                )
                if actual != expected:
                    raise ValueError("INTERACTIVE_PACKAGE_MISMATCH")
            data = {
                "package": str(directory),
                "evaluation_complete": True,
                "candidate_files": len(self._diagnosis_files),
                "map_revalidation": revalidation,
                "runtime_ready": False,
                "execution": "NOT_APPROVED",
            }
        elif name == "inspect_hardware":
            data = self.host.model_dump(mode="json")
        elif name == "analyze_agent":
            data = self.agent.model_dump(mode="json")
        elif name == "inspect_requirements":
            data = self.agent.requirement_analysis.model_dump(mode="json")
            data["preparation_proposal"] = self.preparation_proposal()
        elif name == "inspect_dependencies":
            data = {
                "dependencies": [d.model_dump(mode="json") for d in self.agent.dependencies],
                "installed": "UNKNOWN",
                "adaptation_assessment": self.adaptation_assessment(),
            }
        elif name == "compare_compatibility":
            data = (
                CompatibilityEngine()
                .assess_evidence(self.agent, self.target)
                .model_dump(mode="json")
            )
            if (
                self.advisor_configuration is not None
                and self.advisor_configuration.mode != "DISABLED"
            ):
                from uuid import NAMESPACE_URL, uuid5

                limits = self.target.simulated_limits
                if limits is not None:
                    advice = self.score_initial_harness(
                        {uuid5(NAMESPACE_URL, self.context_hash): limits}
                    )
                    data["decision_advice"] = advice.model_dump(mode="json")
        elif name == "generate_harness_plan":
            data = (
                self.specification().model_dump(mode="json")
                if self.preparation and not review.get("blocker")
                else {
                    "status": "BLOCKED",
                    "reason": review.get("blocker", "HUMAN_AGENT_PREPARATION_REQUIRED"),
                    "preparation_proposal": self.preparation_proposal(),
                }
            )
        elif name == "plan_container":
            data = {
                "files": review["files"],
                "output": review["output"],
                "execution": "NOT_APPROVED",
            }
        elif name == "generate_docker_artifacts":
            self.verify()
            directory = write_package(
                self.output, "harness-" + str(self.plan.harness_id), self.files, private=True
            )
            manifest = ContainerHarnessBuilder().verify(directory)
            if content_hash(manifest.model_dump(mode="json")) != content_hash(
                self.manifest.model_dump(mode="json")
            ):
                raise ValueError("INTERACTIVE_PACKAGE_MISMATCH")
            data = {
                "package": str(directory),
                "manifest_sha256": content_hash(manifest.model_dump(mode="json")),
                "execution": "NOT_APPROVED",
            }
        elif name == "inspect_runtime_capability":
            data = runtime_capability(query_daemon=False).model_dump(mode="json")
        elif name in ("inspect_incubation_results", "plan_incubation"):
            data = self.incubation()
        elif name == "generate_incubation_review":
            from adaptive_agent_harness.storage.baseline import publish_private_json

            path, data = self.incubation_preview
            publish_private_json(path, data)
            data = {
                "review": str(path),
                "review_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "status": data["status"],
                "execution": "NOT_APPROVED",
            }
        elif name == "plan_optimization":
            data = self.optimization()
        elif name == "inspect_failure":
            data = self.failure()
        status = "GENERATED" if name in PACKAGE_TOOLS else "STATIC_VERIFIED"
        if name == "evaluate_adaptation_campaign" and data.get("status") == "OFFLINE_VERIFIED":
            status = "STATIC_VERIFIED"
        if data.get("status") in ("BLOCKED", "UNKNOWN", "MEASURED_REFERENCE"):
            status = data["status"]
        if name == "inspect_runtime_capability":
            status = "UNKNOWN"
        return ToolResult(tool=name, status=status, evidence_sha256=content_hash(data), data=data)

    def io_evidence_document(self):
        if self.io_evidence is None:
            return None
        from adaptive_agent_harness.contracts.campaign import AdaptationCycle
        from adaptive_agent_harness.orchestration.tui_evidence import read_pin

        doc = read_pin(Path(self.io_evidence["path"]), self.io_evidence["sha256"])
        cycle = AdaptationCycle.model_validate(doc["cycle"])
        from adaptive_agent_harness.contracts.io_adaptation import IOAdaptationInput

        context = IOAdaptationInput.model_validate(doc["input"])
        if (
            doc.get("protocol") != "IO_ADAPTATION_PROPOSAL_V1"
            or doc.get("execution_authority") is not False
            or cycle.baseline.binding.agent_source_sha256 != self._source
            or context.agent_source_sha256 != self._source
            or context.target_hardware_sha256 != cycle.baseline.binding.hardware_sha256
            or cycle.problem.evidence_sha256 != content_hash(context.model_dump(mode="json"))
        ):
            raise ValueError("CHAT_IO_SOURCE_BINDING")
        return doc

    def adaptation_assessment(self):
        """Same Manager composition used by CLI/offline callers; no map or shell."""
        from packaging.tags import sys_tags

        from adaptive_agent_harness.contracts.environment import CompatibilityTarget

        machine = platform.machine()
        if sys.platform not in {"linux", "win32", "darwin"} or machine not in {
            "x86_64",
            "aarch64",
            "arm64",
            "AMD64",
        }:
            return {
                "scope": "STATIC_ONLY",
                "execution_readiness": "UNKNOWN",
                "reason": "TARGET_CONTEXT_UNKNOWN",
                "execution_authority": False,
            }
        context = CompatibilityTarget(
            python_version=platform.python_version(),
            sys_platform=sys.platform,
            architecture=machine,
            compatible_tags=tuple(str(t) for t in sys_tags()),
        )
        return (
            PortingManager()
            .assess_agent_adaptation(
                self.agent,
                self.target,
                context=context,
            )
            .model_dump(mode="json")
        )

    def diagnosis(self):
        if self._diagnosis is None:
            from adaptive_agent_harness.porting.agent_diagnosis import AgentDiagnosis

            self._diagnosis = AgentDiagnosis(self.project, self.agent, self.target)
            self._diagnosis_report = self._diagnosis.report()
            self._diagnosis_files = self._diagnosis.package(self._diagnosis_report)
        return self._diagnosis

    def prepare_incubation(self):
        if self.platform_root is None or self.incubation_input is None:
            raise ValueError("HUMAN_INCUBATION_INPUT_REQUIRED")
        from adaptive_agent_harness.contracts.integration import OnboardedAgent
        from adaptive_agent_harness.contracts.runtime import BaselinePlan
        from adaptive_agent_harness.orchestration.bootstrap import load_profile
        from adaptive_agent_harness.orchestration.personal_incubation import prepare_review
        from adaptive_agent_harness.porting.onboarding import verify_onboarding

        config = self.incubation_input

        def load(name, model):
            path = Path(name).absolute()
            raw, _ = read_regular(path.parent, path.name, 16 * 1024**2, reject_hardlinks=True)
            return model.model_validate_json(raw)

        record = load(config.registration_file, OnboardedAgent)
        baseline = load(config.baseline_plan_file, BaselinePlan)
        if record.context.source_sha256 != self._source:
            raise ValueError("INTERACTIVE_INCUBATION_SOURCE_MISMATCH")
        verify_onboarding(PortingManager(), record)
        input_hash = content_hash(
            {
                "record": record.model_dump(mode="json"),
                "baseline": baseline.model_dump(mode="json"),
                "profile": load_profile(self.platform_root).model_dump(mode="json"),
            }
        )
        if self.incubation_preview is None:
            self.incubation_preview = prepare_review(
                self.platform_root,
                record,
                baseline,
                docker_sha256=config.docker_sha256,
                image_id=config.image_id,
                max_seconds=config.max_seconds,
                publish=False,
            )
            self.incubation_input_hash = input_hash
        elif input_hash != self.incubation_input_hash:
            raise ValueError("INTERACTIVE_INCUBATION_INPUT_CHANGED")

    def incubation(self):
        if self.platform_root is None:
            return {
                "status": "BLOCKED",
                "reason": "HUMAN_PLATFORM_ROOT_REQUIRED",
                "baseline": "UNKNOWN",
            }
        from adaptive_agent_harness.porting.incubation_review import read_baseline

        with SQLiteHarnessStateStore(self.platform_root / "state.sqlite", read_only=True) as store:
            state = store.load()
            if state is None or not hasattr(state, "runs"):
                return {"status": "BLOCKED", "baseline": "UNKNOWN"}
            ids = tuple(row.execution.context.run_id for row in state.runs)
        if not ids:
            return {"status": "BLOCKED", "reason": "MEASURED_BASELINE_REQUIRED"}
        _, results = read_baseline(
            self.platform_root / "state.sqlite", tuple(UUID(str(i)) for i in ids)
        )
        return {
            "status": "MEASURED_REFERENCE",
            "results": [r.model_dump(mode="json") for r in results],
            "execution_path": "aah incubate --review ... --approved-sha256 ... --execute-approved",
            "candidate_path": "aah incubation candidates",
            "automatic_execution": False,
        }

    def optimization(self):
        config = self.incubation_input
        if (
            self.platform_root is None
            or config is None
            or not config.baseline_run_ids
            or config.max_latency_seconds is None
        ):
            return {
                "status": "BLOCKED",
                "reason": "MEASURED_BASELINE_AND_HUMAN_COMPARISON_POLICY_REQUIRED",
            }
        from adaptive_agent_harness.contracts.integration import OnboardedAgent
        from adaptive_agent_harness.contracts.optimization import ComparisonPolicy, ExperimentBudget
        from adaptive_agent_harness.orchestration.personal_incubation import observed_candidates
        from adaptive_agent_harness.porting.onboarding import verify_onboarding

        path = Path(config.registration_file).absolute()
        raw, _ = read_regular(path.parent, path.name, 16 * 1024**2, reject_hardlinks=True)
        record = OnboardedAgent.model_validate_json(raw)
        if record.context.source_sha256 != self._source:
            raise ValueError("INTERACTIVE_INCUBATION_SOURCE_MISMATCH")
        verify_onboarding(PortingManager(), record)
        plans, findings, rejected = observed_candidates(
            self.platform_root,
            record,
            config.baseline_run_ids,
            max_latency_seconds=config.max_latency_seconds,
            policy=ComparisonPolicy(),
            budget=ExperimentBudget(max_runs=4, max_total_seconds=config.max_seconds),
        )
        return {
            "plans": [p.model_dump(mode="json") for p in plans],
            "findings": findings.model_dump(mode="json")
            if hasattr(findings, "model_dump")
            else [f.model_dump(mode="json") for f in findings],
            "rejected": list(rejected),
            "execution": "SEPARATE_CANDIDATE_APPROVAL_REQUIRED",
            "selection": "BASELINE_UNCHANGED",
        }

    def failure(self):
        if self.receipt is None:
            return {"status": "BLOCKED", "reason": "HUMAN_RECEIPT_REQUIRED"}
        raw, _ = read_regular(
            self.receipt.parent, self.receipt.name, 1048576, reject_hardlinks=True
        )
        data = json.loads(raw)
        # No raw stderr/source/credential values leave this classifier.
        known = {
            key: data.get(key)
            for key in ("timeout", "oom_killed", "container_exit_code", "backend_exit_code")
            if isinstance(data.get(key), (bool, int))
        }
        return {
            "receipt_sha256": hashlib.sha256(raw).hexdigest(),
            "observations": known,
            "cause": "UNKNOWN",
            "proposal": "Review configured limits and exact failure evidence; no automatic patch/retry",
            "requires_new_approval": True,
        }
