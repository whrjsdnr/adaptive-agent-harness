"""Local terminal workflow adapter over CoreTools; no provider or shell dispatch."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest, DependencyInstallation
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.tui import ProjectChatState
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.llm.orchestrator import deadline
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.llm.session import policy_hash
from adaptive_agent_harness.llm.tools import CoreTools
from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory
from adaptive_agent_harness.orchestration.user_incubation import load_project
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def route(prompt: str) -> tuple[str, ...]:
    """Only registered no-argument tools. A request is never an execution grant."""
    text = prompt.casefold()
    if any(word in text for word in ("i/o", "io 적응", "저장장치", "스토리지", "storage profile")):
        return (
            ("inspect_io_adaptation", "evaluate_io_adaptation")
            if any(word in text for word in ("평가", "생성", "적응", "evaluate"))
            else ("inspect_io_adaptation",)
        )
    if any(
        w in text
        for w in ("적응 후보", "적응후보", "adaptation campaign", "후보를 최소", "후보 10")
    ):
        return ("analyze_agent", "inspect_hardware", "evaluate_adaptation_campaign")
    groups = (
        (
            ("분석", "analy", "요구사항", "requirement"),
            ("analyze_agent", "inspect_requirements", "inspect_dependencies"),
        ),
        (
            ("하드웨어", "hardware", "호환", "compatib"),
            ("inspect_hardware", "compare_compatibility"),
        ),
        (
            ("gazebo", "가제보", "맵", "world", "시뮬레이션"),
            ("inspect_gazebo_world", "diagnose_adaptation"),
        ),
        (("적응", "차단", "호환", "진단", "adapt", "diagnos"), ("diagnose_adaptation",)),
        (("패키징", "packag"), ("diagnose_adaptation", "generate_adaptation_artifacts")),
        (
            ("harness", "하네스"),
            ("inspect_dependencies", "compare_compatibility", "generate_harness_plan"),
        ),
        (
            ("실행", "준비", "runtime", "preflight"),
            ("inspect_dependencies", "inspect_runtime_capability", "plan_incubation"),
        ),
        (
            ("benchmark", "벤치", "최적화", "optim", "성능", "performance"),
            ("inspect_incubation_results", "plan_optimization"),
        ),
        (("실패", "오류", "failure", "error"), ("inspect_failure",)),
        (("보고", "report", "결과", "result"), ("inspect_incubation_results",)),
    )
    return tuple(
        dict.fromkeys(
            tool for words, names in groups if any(w in text for w in words) for tool in names
        )
    )


def dependencies(name, selected):
    # Independent diagnosis/inspection must survive a Harness readiness blocker.
    rules = {
        "plan_incubation": ("generate_harness_plan",),
        "plan_container": ("generate_harness_plan",),
        "generate_docker_artifacts": ("generate_harness_plan", "plan_container"),
        "generate_incubation_review": ("generate_harness_plan",),
    }
    return tuple(n for n in rules.get(name, ()) if n in selected)


class ProjectChat:
    """Project-bound checkpoints and explicit local review, reusing existing stores."""

    def __init__(self, project_state: Path):
        self.project_state = project_state.absolute()
        self.project = load_project(self.project_state)
        self.root = Path(self.project.workspace_root)
        self.path = self.root / "project-chat.sqlite"

    def load(self):
        if not self.path.exists():
            return ProjectChatState(project_state=str(self.project_state))
        with SQLiteHarnessStateStore(self.path, read_only=True) as store:
            state = store.load()
        if not isinstance(state, ProjectChatState) or state.project_state != str(
            self.project_state
        ):
            raise ValueError("CHAT_PROJECT_BINDING_MISMATCH")
        return state

    def core_tools(self, source: Path) -> CoreTools:
        """Reuse registered operator inputs; never infer an image, command or budget."""
        project = load_project(self.project_state)
        agent = project.agent
        if agent is None or project.hardware is None:
            return CoreTools(source, self.root / "chat-packages")
        if source.absolute() != Path(agent.source_root).absolute():
            raise ValueError("CHAT_REGISTERED_AGENT_SOURCE_MISMATCH")
        from adaptive_agent_harness.orchestration.user_incubation import verify_agent

        verified_agent = verify_agent(agent)
        target = project.hardware.target
        if project.harness is not None:
            spec = project.harness.specification.model_dump(mode="json")
            request = ContainerHarnessRequest.model_validate(
                {
                    k: v
                    for k, v in spec.items()
                    if k in ContainerHarnessRequest.model_fields
                    and k not in {"schema_version", "created_at"}
                }
            )
        else:
            request = ContainerHarnessRequest(
                image=agent.image,
                argv=agent.argv,
                resource_limits=target.simulated_limits,
                source_files=agent.analysis.source.file_hashes | agent.supplemental_files,
                source_complete=agent.source_complete,
                network_required=agent.network_required,
                installation=DependencyInstallation(
                    mode="PREINSTALLED" if agent.analysis.dependencies else "NONE"
                ),
                **(
                    {"working_directory": agent.working_directory}
                    if agent.working_directory
                    else {}
                ),
            )
        return CoreTools(
            source,
            self.root / "chat-packages",
            # verify_agent rehashes Source and may refresh source-derived Fact timestamps.
            # Bind the preparation to that exact verified analysis, retaining strict Core checks.
            preparation=AgentPreparation(request=request, requirements=verified_agent.requirements),
            target=target,
            verified_agent=verified_agent,
            io_evidence=self.io_reference(),
        )

    def io_reference(self):
        from adaptive_agent_harness.orchestration.tui_evidence import PREFIX, read_pin

        project = load_project(self.project_state)
        names = [n for n in project.artifacts if n.startswith(PREFIX)]
        if not names:
            return None
        doc = read_pin(Path(project.workspace_root) / names[-1], project.artifacts[names[-1]])
        return doc["references"].get("io_adaptation")

    def commit(self, change, kind="TOOL_RESULT"):
        with SQLiteHarnessStateStore(self.path) as store:
            old = store.load() or ProjectChatState(project_state=str(self.project_state))
            if not isinstance(old, ProjectChatState) or old.project_state != str(
                self.project_state
            ):
                raise ValueError("CHAT_PROJECT_BINDING_MISMATCH")
            updated = ProjectChatState.model_validate({**old.model_dump(), **change})
            event = SessionEvent(
                sequence=len(old.reports.audit) + 1,
                kind=kind,
                subject_sha256=content_hash(updated.model_dump(mode="json")),
            )
            updated = updated.model_copy(
                update={"reports": SessionAudit(audit=(*old.reports.audit, event))}
            )
            store.save(updated, operation="CHECKPOINT")
        return updated

    def bind_source(self, source: Path):
        # The local path picker supplies this path; natural-language text cannot replace it.
        source = source.resolve(strict=True)
        old = self.load()
        if old.source_root and old.source_root != str(source):
            raise ValueError("CHAT_SOURCE_REBIND_REQUIRES_NEW_PROJECT")
        with deadline(30):
            tools = CoreTools(source, self.root / "chat-packages")
        return self.commit({"source_root": str(source), "source_sha256": tools._source}, "OPEN")

    def conversation(self):
        state = self.load()
        from adaptive_agent_harness.orchestration.tui_evidence import linked_platform_evidence

        linked = linked_platform_evidence(self.project_state)
        linked_summary = {"scope": "STORED_EVIDENCE_NOT_LIVE"} if linked else {}
        if linked.get("adaptation"):
            linked_summary["adaptation"] = {
                k: v for k, v in linked["adaptation"].items() if k != "cycles_detail"
            }
        if linked.get("harness"):
            linked_summary["harness"] = linked["harness"]["status"]
        if linked.get("runtime_result"):
            linked_summary["last_payload_status"] = linked["runtime_result"].get(
                "status", "UNKNOWN"
            )
        if linked.get("io_adaptation"):
            io = linked["io_adaptation"]
            linked_summary["io_adaptation"] = {
                "scope": io["scope"],
                "storage_fingerprint": io["storage_fingerprint"],
                "candidate_count": io["candidate_count"],
                "decision": io["decision"],
                "runtime_ready": False,
                "approval": io["approval"],
            }
        campaign = "UNKNOWN"
        name = "adaptation-campaign-summary.json"
        if name in self.project.artifacts:
            raw, _ = read_regular(self.root, name, 256 * 1024, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != self.project.artifacts[name]:
                raise ValueError("CHAT_CAMPAIGN_EVIDENCE_CHANGED")
            campaign = json.loads(raw)
            if (
                campaign.get("agent_source_sha256") != state.source_sha256
                or campaign.get("scope") != "OFFLINE_FIXTURE"
                or campaign.get("execution_authority") is not False
                or campaign.get("optimization_verified") is not False
            ):
                raise ValueError("CHAT_CAMPAIGN_SOURCE_OR_SCOPE_CHANGED")
        return {
            "provider": "LOCAL_RULES · no API",
            "source": state.source_root or "UNKNOWN",
            "scope": "Static local control profile; drone device fit UNKNOWN",
            "linked_evidence": linked_summary,
            "conversation": list(state.turns),
            "context": {
                "project_id": str(self.project.session_id),
                "project_sha256": content_hash(self.project.model_dump(mode="json")),
                "hardware": self.project.hardware.model_dump(mode="json")
                if self.project.hardware
                else "UNKNOWN",
                "world": self.project.world.model_dump(mode="json")
                if self.project.world
                else "UNKNOWN",
                "harness": str(self.project.harness.context.harness_id)
                if self.project.harness
                else "UNKNOWN",
                "evidence_references": dict(self.project.artifacts),
                "adaptation_campaign": campaign,
                "approval_history": [t["assistant"].get("review_sha256") for t in state.turns],
                "automatic_resume": False,
            },
            "execution_authority": False,
            "next": "c Chat · m Menus · q Quit",
        }

    def turn(self, prompt: str, confirm, *, progress=None):
        old = self.load()
        if not old.source_root:
            raise ValueError("CHAT_SOURCE_SELECTION_REQUIRED")
        if len(prompt) > 4096:
            raise ValueError("CHAT_PROMPT_TOO_LONG")
        with deadline(30):
            tools = self.core_tools(Path(old.source_root))
        if tools._source != old.source_sha256:
            raise ValueError("CHAT_SOURCE_CHANGED_REVIEW_REQUIRED")
        names = route(prompt)
        reviews = []
        for name in names:
            with deadline(30):
                reviews.append(tools.review(name, {}))
        review = {
            "purpose": "Local static workflow",
            "steps": reviews,
            "workflow": [
                {
                    "tool": name,
                    "depends_on": list(dependencies(name, names)),
                    "input": "source-bound project context",
                    "output": "hash-bound TaskHistory result",
                    "completion": "Backend result persisted; BLOCKED remains BLOCKED",
                }
                for name in names
            ],
            "policy_sha256": policy_hash(),
            "project_sha256": content_hash(self.project.model_dump(mode="json")),
            "target_scope": "LOCAL_RESOURCE_SIMULATION · actual drone fit UNKNOWN",
            "static_comparison_limits": tools.target.simulated_limits.model_dump(mode="json")
            if tools.target.simulated_limits is not None
            else None,
            "source_sha256": old.source_sha256,
            "project_state": str(self.project_state),
            "network": False,
            "execution": False,
            "downloads": 0,
            "installation": False,
            "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        }
        review["sha256"] = content_hash(review)
        # This callback belongs to the terminal operator, never a model/tool response.
        reviewed_digest = content_hash(review)
        accepted = bool(reviews) and confirm(review) is True
        if (
            content_hash(review) != reviewed_digest
            or policy_hash() != review["policy_sha256"]
            or content_hash(load_project(self.project_state).model_dump(mode="json"))
            != review["project_sha256"]
        ):
            raise ValueError("CHAT_REVIEW_CHANGED")
        results = []
        history = TaskHistory(self.project_state)
        parent = history.start("Chat workflow", expanding=True)
        blocked = False
        failed_tools = set()
        try:
            if not names:
                results.append(
                    {
                        "status": "UNKNOWN",
                        "reason": "No registered intent. Gazebo map inspection requires the existing project source/evidence view; no simulation was executed.",
                    }
                )
                blocked = True
            elif not accepted:
                results.append({"status": "BLOCKED", "reason": "LOCAL_REVIEW_NOT_APPROVED"})
                blocked = True
            else:
                if datetime.now(UTC) >= datetime.fromisoformat(review["expires_at"]):
                    raise ValueError("CHAT_REVIEW_EXPIRED")
                for item in reviews:
                    task = history.start(
                        item["tool"],
                        parent=parent,
                        expanding=item["tool"]
                        in {"evaluate_adaptation_campaign", "evaluate_io_adaptation"},
                    )
                    cycle_tasks = {}
                    if any(n in failed_tools for n in dependencies(item["tool"], names)):
                        failed_tools.add(item["tool"])
                        history.finish(task, error="PREDECESSOR_BLOCKED", blocked=True)
                        results.append(
                            {
                                "tool": item["tool"],
                                "status": "BLOCKED",
                                "reason": "PREDECESSOR_BLOCKED",
                            }
                        )
                        continue
                    if progress:
                        progress(
                            {
                                "stage": item["tool"],
                                "recorded_status": "RUNNING",
                                "metrics": "UNKNOWN",
                            }
                        )
                    try:
                        grant = IntegrationApproval(
                            action=IntegrationAction.PACKAGE
                            if item["action"] == "PACKAGE"
                            else IntegrationAction.TOOL,
                            subject_sha256=content_hash(item),
                            approved_by="local-terminal-operator",
                            expires_at=datetime.fromisoformat(review["expires_at"]),
                            status="APPROVED",
                        )
                        with deadline(item["timeout_seconds"]):
                            if item["tool"] in {
                                "evaluate_adaptation_campaign",
                                "evaluate_io_adaptation",
                            }:

                                def campaign_progress(event, *, owner=task, children=cycle_tasks):
                                    key = event["cycle_id"]
                                    if event["event"] == "cycle-start":
                                        children[key] = history.start(
                                            "OFFLINE · " + key, parent=owner
                                        )
                                    else:
                                        history.finish(children[key], event)
                                        del children[key]
                                    if progress:
                                        progress(
                                            {
                                                "stage": key,
                                                "recorded_status": "RUNNING"
                                                if event["event"] == "cycle-start"
                                                else "COMPLETED_OFFLINE",
                                                "metrics": "UNKNOWN_ACTUAL_RUNTIME",
                                            }
                                        )

                                result = tools.execute(item, grant, progress=campaign_progress)
                            else:
                                result = tools.execute(item, grant)
                        summary = tools.public_summary(result)
                        if item["tool"] == "evaluate_adaptation_campaign":
                            summary["evaluation_scope"] = "OFFLINE_FIXTURE"
                            summary["evaluated_cycles"] = result.data.get("evaluated_cycles", 0)
                        if result.data.get("reason"):
                            summary["reason"] = result.data["reason"]
                        history.finish(
                            task,
                            {
                                "tool_result": result.model_dump(mode="json"),
                                "review": item,
                                "approval": grant.model_dump(mode="json"),
                            },
                            error="BACKEND_BLOCKED" if result.status == "BLOCKED" else None,
                            blocked=result.status == "BLOCKED",
                        )
                        results.append(summary)
                        blocked |= result.status == "BLOCKED"
                        if result.status == "BLOCKED":
                            failed_tools.add(item["tool"])
                    except Exception:
                        for child in cycle_tasks.values():
                            history.finish(child, error="CAMPAIGN_INTERRUPTED")
                        history.finish(task, error="CHAT_TOOL_FAILED")
                        raise
            response = {
                "status": "BLOCKED" if blocked else "STATIC_COMPLETE",
                "tools": results,
                "execution_authority": False,
                "live_metrics": "UNKNOWN",
                "review_sha256": review["sha256"],
            }
            history.finish(
                parent,
                {"response": response, "review": review},
                error="WORKFLOW_BLOCKED" if blocked else None,
                blocked=blocked,
            )
        except Exception:
            history.finish(parent, error="CHAT_WORKFLOW_FAILED")
            raise
        turns = (
            *old.turns,
            {
                "user": redact(prompt, include_paths=False),
                "assistant": response,
                "recorded_at": datetime.now(UTC).isoformat(),
                "task_id": str(parent),
            },
        )
        self.commit({"turns": turns[-64:]})
        return response

    def evidence(self):
        """Restore only exact hash-bound UI evidence, with bounded/no-follow reads."""
        rows = []
        for task in TaskHistory(self.project_state).load().tasks:
            if task.evidence_path and task.evidence_sha256:
                path = Path(task.evidence_path)
                if path.parent != self.root:
                    raise ValueError("CHAT_EVIDENCE_PATH_ESCAPE")
                data, _ = read_regular(self.root, path.name, 16 * 1024**2, reject_hardlinks=True)
                if hashlib.sha256(data).hexdigest() != task.evidence_sha256:
                    raise ValueError("CHAT_EVIDENCE_SHA_MISMATCH")
                rows.append(json.loads(data))
        return rows
