"""Local guided setup. Only terminal answers can confirm; no model/execution tools."""

import re
import shlex
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.harness import (
    BaseImage,
    ContainerHarnessRequest,
    DependencyInstallation,
    SecuritySettings,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.preparation import (
    PreparationAnswer,
    PreparationCandidate,
    PreparationDraft,
    PreparationEvidence,
    PreparationField,
    PreparationQuestion,
    PreparationSessionState,
    PreparationValidationResult,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.harness._utils import read_regular

from .privacy import redact

QUESTIONS = {
    "entrypoint": "실행할 프로젝트 내 Python 파일과 인자를 입력하세요 (예: src/main.py --count 2).",
    "image": "검토한 이미지의 정확한 repository@sha256:digest를 입력하세요. 자동 선택하지 않습니다.",
    "python": "해당 이미지의 Python 버전을 확인해 입력하세요 (예: 3.12.14).",
    "resources": "CPU와 RAM 예산을 입력하세요 (예: CPU 2코어, RAM 2GB). GB는 10^9, GiB는 2^30 bytes입니다.",
    "gpu": "GPU가 필요하지 않음을 확인하려면 none/없음. 필요한 경우 별도 Porting 검토가 필요합니다.",
    "paths": "외부 데이터·모델 경로가 필요하지 않으면 none/없음. 외부 경로는 별도 Binding 검토 대상입니다.",
    "network": "외부 네트워크·Tool 권한이 불필요하면 none/없음. 자동 권한 부여는 없습니다.",
    "credentials": "Credential이 불필요하면 none/없음. 키 원문을 입력하지 마세요. 참조가 필요하면 별도 검토합니다.",
    "installation": "의존성 없음: none, 이미지에 의존성이 이미 준비됨: preinstalled. 실제 설치는 수행하지 않습니다.",
    "readonly": "이미지의 python 실행 파일, 읽기 전용 Root, 네트워크 차단, /opt/agent 작업 경로, 전체 선택 소스 포함을 확인하면 yes/예.",
}


def hardware_fingerprint(tools):
    h = tools.host.hardware
    return content_hash(
        {
            "os": h.platform.os.value,
            "architecture": h.platform.architecture.value,
            "cpu_capacity": h.resources.cpu_cores.value,
            "ram_capacity": h.resources.ram_bytes.value,
            "gpu": h.gpu_present.value,
        }
    )


class PreparationAssistant:
    def __init__(self, tools, session):
        self.tools, self.session = tools, session

    @property
    def state(self):
        return self.session.state.preparation

    def save(self, state, **session_updates):
        allowed = {
            "DISCOVERING": {"NEEDS_INPUT", "CONFLICT", "EXPIRED", "CANCELLED"},
            "NEEDS_INPUT": {"NEEDS_INPUT", "VALIDATING", "CONFLICT", "EXPIRED", "CANCELLED"},
            "VALIDATING": {"READY_FOR_REVIEW", "BLOCKED", "CONFLICT", "EXPIRED"},
            "READY_FOR_REVIEW": {
                "READY_FOR_REVIEW",
                "VALIDATING",
                "USER_APPROVED",
                "NEEDS_INPUT",
                "CONFLICT",
                "EXPIRED",
                "CANCELLED",
            },
            "USER_APPROVED": {"MATERIALIZED", "NEEDS_INPUT", "CONFLICT", "EXPIRED"},
            "MATERIALIZED": {"NEEDS_INPUT", "CONFLICT", "EXPIRED", "CANCELLED"},
            "BLOCKED": {"NEEDS_INPUT", "VALIDATING", "CONFLICT", "EXPIRED", "CANCELLED"},
            "CONFLICT": {"CANCELLED"},
            "EXPIRED": {"CANCELLED"},
            "CANCELLED": set(),
        }
        if self.state is not None and state.status not in allowed.get(self.state.status, set()):
            raise ValueError("PREPARATION_TRANSITION_DENIED")
        state = PreparationSessionState.model_validate_json(state.model_dump_json())
        self.session.event(
            "OPEN",
            content_hash(state.model_dump(mode="json")),
            preparation=state,
            **session_updates,
        )

    def start(self):
        if self.state is not None:
            raise ValueError("PREPARATION_ALREADY_EXISTS_USE_RESUME")
        self.tools.verify()
        evidence, candidates = [], []
        for item in self.tools.agent.requirement_analysis.requirements:
            evidence.append(
                PreparationEvidence(
                    evidence_id=str(item.requirement_id),
                    source_hash=self.tools._source,
                    source_file=item.source_file,
                    source_file_hash=item.source_sha256,
                    source_location=item.source_location.model_dump_json()
                    if item.source_location
                    else None,
                    kind=item.verification_status,
                )
            )
        for e in self.tools.agent.entrypoints:
            if redact(e.value, include_paths=False) != e.value:
                continue
            # Candidate strings remain static proposals, never executable argv.
            eid = content_hash(e.model_dump(mode="json"))
            evidence.append(
                PreparationEvidence(
                    evidence_id=eid,
                    source_hash=self.tools._source,
                    source_file=e.source,
                    kind="STATIC_OBSERVED",
                )
            )
            candidates.append(
                PreparationCandidate(value=e.value, evidence_id=eid, confidence="STATIC")
            )
        fields = tuple(
            PreparationField(
                field_id=k,
                name=v,
                source_hash=self.tools._source,
                candidates=tuple(candidates) if k == "entrypoint" else (),
            )
            for k, v in QUESTIONS.items()
        )
        draft = PreparationDraft(
            project_reference=str(self.tools.project),
            source_hash=self.tools._source,
            hardware_fingerprint=hardware_fingerprint(self.tools),
            fields=fields,
            evidence=tuple(evidence),
        )
        self.save(
            PreparationSessionState(
                draft=draft, status="DISCOVERING", expires_at=datetime.now(UTC) + timedelta(hours=1)
            )
        )
        self.save(self.state.model_copy(update={"status": "NEEDS_INPUT"}))

    def verify(self):
        if self.state is None:
            raise ValueError("PREPARATION_NOT_STARTED")
        if tuple(f.field_id for f in self.state.draft.fields) != tuple(QUESTIONS):
            raise ValueError("PREPARATION_DRAFT_FIELDS_INVALID")
        if self.state.status in ("CANCELLED", "EXPIRED", "CONFLICT"):
            raise ValueError("PREPARATION_INACTIVE")
        if datetime.now(UTC) >= self.state.expires_at:
            self.save(self.state.model_copy(update={"status": "EXPIRED", "approval_sha256": None}))
            raise ValueError("PREPARATION_EXPIRED")
        try:
            self.tools.verify()
            if (
                self.state.draft.source_hash != self.tools._source
                or self.state.draft.hardware_fingerprint != hardware_fingerprint(self.tools)
            ):
                raise ValueError("PREPARATION_CONTEXT_CHANGED")
        except ValueError:
            self.save(self.state.model_copy(update={"status": "CONFLICT", "approval_sha256": None}))
            raise ValueError("PREPARATION_CONTEXT_CHANGED") from None

    def question(self):
        self.verify()
        for f in self.state.draft.fields:
            if not f.user_confirmed:
                return PreparationQuestion(
                    field_id=f.field_id, prompt=QUESTIONS[f.field_id], candidates=f.candidates
                )
        return None

    def answer(self, answer: PreparationAnswer):
        self.verify()
        if self.state.status not in ("NEEDS_INPUT", "BLOCKED"):
            raise ValueError("PREPARATION_TRANSITION_DENIED")
        q = self.question()
        if answer.origin != "HUMAN" or q is None or q.field_id != answer.field_id:
            raise ValueError("PREPARATION_HUMAN_ANSWER_REQUIRED")
        value = answer.value.strip()
        if redact(value, include_paths=False) != value:
            raise ValueError("PREPARATION_SENSITIVE_INPUT_DENIED")
        if value.lower() in ("skip", "unknown", "보류"):
            return q
        self.apply_answers((answer,))
        return self.question()

    def apply_answers(self, answers, **session_updates):
        """Validate the entire human-confirmed batch before a single SQLite transaction."""
        self.verify()
        if self.state.status not in ("NEEDS_INPUT", "BLOCKED"):
            raise ValueError("PREPARATION_TRANSITION_DENIED")
        updates, evidence = {}, list(self.state.draft.evidence)
        for answer in answers:
            answer = PreparationAnswer.model_validate_json(answer.model_dump_json())
            if (
                answer.origin != "HUMAN"
                or answer.field_id not in QUESTIONS
                or answer.field_id in updates
            ):
                raise ValueError("PREPARATION_HUMAN_ANSWER_REQUIRED")
            value = answer.value.strip()
            if redact(value, include_paths=False) != value:
                raise ValueError("PREPARATION_SENSITIVE_INPUT_DENIED")
            value = self.validate_answer(answer.field_id, value)
            eid = content_hash(
                {"field": answer.field_id, "value": value, "source": self.tools._source}
            )
            evidence.append(
                PreparationEvidence(
                    evidence_id=eid, source_hash=self.tools._source, kind="DECLARED"
                )
            )
            updates[answer.field_id] = dict(
                value=value,
                status="USER_CONFIRMED",
                user_confirmed=True,
                unknown_reason=None,
                evidence_id=eid,
                confidence="DECLARED",
            )
        if not updates:
            raise ValueError("PREPARATION_EMPTY_ANSWER_BATCH")
        fields = tuple(
            f.model_copy(update=updates.get(f.field_id, {})) for f in self.state.draft.fields
        )
        self.save(
            self.state.model_copy(
                update={
                    "draft": self.state.draft.model_copy(
                        update={"fields": fields, "evidence": tuple(evidence)}
                    ),
                    "status": "NEEDS_INPUT",
                    "approval_sha256": None,
                    "review_sha256": None,
                    "validation": None,
                }
            ),
            **session_updates,
        )

    def validate_answer(self, field, value):
        if field == "entrypoint":
            argv = shlex.split(value)
            if not argv or len(argv) > 32:
                raise ValueError("PREPARATION_ARGV_INVALID")
            path = PurePosixPath(argv[0])
            if path.is_absolute() or ".." in path.parts or path.suffix != ".py" or "\\" in argv[0]:
                raise ValueError("PREPARATION_ENTRYPOINT_INVALID")
            if argv[0] not in self.tools.agent.source.file_hashes:
                raise ValueError("PREPARATION_ENTRYPOINT_NOT_IN_SOURCE")
            read_regular(self.tools.project, argv[0], 4 * 1024**2, reject_hardlinks=True)
            if any(not re.fullmatch(r"[A-Za-z0-9_./=:+-]+", a) for a in argv[1:]):
                raise ValueError("PREPARATION_ARGUMENT_REVIEW_REQUIRED")
            if any(a.startswith("/") or ".." in a.split("/") for a in argv[1:]):
                raise ValueError("PREPARATION_ARGUMENT_PATH_DENIED")
            return shlex.join(argv)
        if field == "image":
            BaseImage(reference=value)
            if "@sha256:" not in value:
                raise ValueError("PREPARATION_IMAGE_DIGEST_REQUIRED")
        elif field == "python":
            if not re.fullmatch(r"3\.\d+\.\d+", value):
                raise ValueError("PREPARATION_PYTHON_INVALID")
        elif field == "resources":
            if len(value) > 80:
                raise ValueError("PREPARATION_RESOURCE_FORMAT")
            m = re.fullmatch(
                r"(?:CPU\s*)?(\d+(?:\.\d+)?)\s*(?:코어)?\s*[, ]+\s*(?:RAM\s*)?(\d+(?:\.\d+)?)\s*(GiB|MiB|GB|MB)",
                value,
                re.I,
            )
            if not m:
                raise ValueError("PREPARATION_RESOURCE_FORMAT")
            cpu = float(m[1])
            ram = int(
                float(m[2]) * {"gib": 2**30, "mib": 2**20, "gb": 10**9, "mb": 10**6}[m[3].lower()]
            )
            limits = ResourceLimits(cpu_cores=cpu, ram_bytes=ram)
            h = self.tools.host.hardware.resources
            if (
                h.cpu_cores.value is None
                or h.ram_bytes.value is None
                or cpu > h.cpu_cores.value
                or ram > h.ram_bytes.value
            ):
                raise ValueError("PREPARATION_RESOURCE_CAPACITY_UNKNOWN_OR_EXCEEDED")
            return f"{limits.cpu_cores} {limits.ram_bytes}"
        elif field in ("gpu", "paths", "network", "credentials"):
            if value.lower() not in ("none", "없음", "불필요", "아니요"):
                raise ValueError("PREPARATION_EXTERNAL_BINDING_REVIEW_REQUIRED")
            return "none"
        elif field == "installation":
            if value.lower() not in ("none", "preinstalled"):
                raise ValueError("PREPARATION_INSTALLATION_REVIEW_REQUIRED")
            if value.lower() == "none" and self.tools.agent.dependencies:
                raise ValueError("PREPARATION_DEPENDENCIES_UNRESOLVED")
            return value.lower()
        elif field == "readonly":
            if value.lower() not in ("yes", "예", "네"):
                raise ValueError("PREPARATION_READONLY_REQUIRED")
            return "yes"
        return value

    def build(self):
        self.verify()
        if any(not f.user_confirmed for f in self.state.draft.fields):
            raise ValueError("PREPARATION_REQUIRED_FIELDS_UNKNOWN")
        v = {f.field_id: f.value for f in self.state.draft.fields}
        # Revalidate persisted values, including source paths and budgets.
        for k, value in v.items():
            if k != "resources":
                self.validate_answer(k, value)
        cpu, ram = v["resources"].split()
        self.validate_answer("resources", f"CPU {cpu} RAM {float(ram) / (2**20)} MiB")
        argv = shlex.split(v["entrypoint"])
        request = ContainerHarnessRequest(
            image=BaseImage(
                reference=v["image"],
                python_version=known(v["python"], "user confirmed image metadata"),
                dependencies_preinstalled=known(
                    v["installation"] == "preinstalled", "user declaration"
                ),
            ),
            argv=("python", "/opt/agent/" + argv[0], *argv[1:]),
            working_directory=known("/opt/agent", "confirmed packaging path"),
            resource_limits=ResourceLimits(cpu_cores=float(cpu), ram_bytes=int(ram)),
            source_files=self.tools.agent.source.file_hashes,
            source_complete=known(True, "user confirmed selected source inventory"),
            network_required=known(False, "user confirmed offline Agent"),
            security=SecuritySettings(read_only_rootfs_compatible=known(True, "user declaration")),
            installation=DependencyInstallation(mode=v["installation"].upper()),
        )
        return AgentPreparation(request=request, requirements=self.tools.agent.requirements)

    def review(self):
        if self.state and self.state.status == "MATERIALIZED":
            raise ValueError("PREPARATION_ALREADY_MATERIALIZED")
        preparation = self.build()
        self.save(self.state.model_copy(update={"status": "VALIDATING", "approval_sha256": None}))
        from .tools import CoreTools

        prepared = CoreTools(self.tools.project, self.tools.output, preparation=preparation)
        try:
            plan = prepared.review("plan_container", {})
        except (ValueError, OSError):
            self.save(
                self.state.model_copy(
                    update={
                        "status": "BLOCKED",
                        "validation": PreparationValidationResult(
                            status="BLOCKED", blockers=("CORE_PREVIEW_REJECTED",)
                        ),
                    }
                )
            )
            raise
        self.save(
            self.state.model_copy(
                update={
                    "status": "READY_FOR_REVIEW",
                    "validation": PreparationValidationResult(status="READY_FOR_REVIEW"),
                }
            )
        )
        # Static core IDs are fresh; approval binds stable input, not random render IDs.
        review = {
            "operation": "CONFIRM_GUIDED_PREPARATION",
            "draft_sha256": content_hash(self.state.draft.model_dump(mode="json")),
            "preparation": preparation.model_dump(mode="json"),
            "source_hash": self.tools._source,
            "hardware_fingerprint": hardware_fingerprint(self.tools),
            "execution_authority": False,
            "preview_files": list(plan["files"]),
            "artifact_preview": plan,
            "policy": "EXISTING_CORE_NO_EXECUTION",
        }
        self.save(self.state.model_copy(update={"review_sha256": content_hash(review)}))
        return review

    def confirm(self, review, approval):
        self.verify()
        if self.state.status != "READY_FOR_REVIEW":
            raise ValueError("PREPARATION_TRANSITION_DENIED")
        if self.state.review_sha256 != content_hash(review):
            raise ValueError("PREPARATION_REVIEW_CHANGED")
        preparation = self.build()
        if review["draft_sha256"] != content_hash(
            self.state.draft.model_dump(mode="json")
        ) or content_hash(review["preparation"]) != content_hash(
            preparation.model_dump(mode="json")
        ):
            raise ValueError("PREPARATION_REVIEW_CHANGED")
        approval.require(IntegrationAction.TOOL, content_hash(review))
        self.save(
            self.state.model_copy(
                update={
                    "status": "USER_APPROVED",
                    "approval_sha256": content_hash(approval.model_dump(mode="json")),
                }
            )
        )
        self.save(self.state.model_copy(update={"status": "MATERIALIZED"}))
        return preparation

    def back(self):
        self.verify()
        fields = list(self.state.draft.fields)
        indices = [i for i, f in enumerate(fields) if f.user_confirmed]
        if indices:
            i = indices[-1]
            fields[i] = fields[i].model_copy(
                update={
                    "value": None,
                    "status": "UNKNOWN",
                    "user_confirmed": False,
                    "unknown_reason": "User revised answer",
                    "evidence_id": None,
                    "confidence": "UNKNOWN",
                }
            )
        self.save(
            self.state.model_copy(
                update={
                    "draft": self.state.draft.model_copy(update={"fields": tuple(fields)}),
                    "status": "NEEDS_INPUT",
                    "approval_sha256": None,
                    "validation": None,
                }
            )
        )

    def cancel(self):
        if self.state is None:
            raise ValueError("PREPARATION_NOT_STARTED")
        self.save(self.state.model_copy(update={"status": "CANCELLED", "approval_sha256": None}))

    def resume(self):
        self.verify()
        self.save(
            self.state.model_copy(
                update={"status": "NEEDS_INPUT", "approval_sha256": None, "validation": None}
            )
        )
        return self.question()
