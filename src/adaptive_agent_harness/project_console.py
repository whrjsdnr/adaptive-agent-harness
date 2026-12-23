"""Project forms for the existing terminal UI and Backend dispatchers.

No shell commands, LLM, network, Docker discovery or automatic runtime admission.
"""

import argparse
import hashlib
import io
import json
import re
import shlex
import sys
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.user_incubation import IncubationProject
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.orchestration import user_incubation as workflow
from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory, task_progress

MENUS = (
    "프로젝트 생성·선택",
    "Agent 등록·분석",
    "Hardware Profile",
    "Harness 생성·적응",
    "실행·시뮬레이션",
    "Benchmark·최적화",
    "실행 현황·로그",
    "결과·증거·보고서",
    "설정·보안·승인",
)


def terminal_text(value: object) -> str:
    text = redact(json.dumps(value, ensure_ascii=False, indent=2), include_paths=False)
    # JSON escapes C0; also escape DEL/C1 and bidi controls from external filenames.
    return "".join(
        f"\\u{ord(c):04x}"
        if 0x7F <= ord(c) <= 0x9F or 0x202A <= ord(c) <= 0x202E or 0x2066 <= ord(c) <= 0x2069
        else c
        for c in text
    )


def cli_result(values: list[str], *, progress: Callable[[dict], None] | None = None) -> dict:
    """Call the original CLI in-process with an explicit argument list."""
    from adaptive_agent_harness.cli import main

    output, errors = io.StringIO(), io.StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        if values[:1] == ["platform"] and progress is not None:
            from adaptive_agent_harness.platform_cli import main as platform_main

            status = platform_main(values[1:], progress=progress)
        else:
            status = main(values)
    if status:
        try:
            failure = json.loads(errors.getvalue() or output.getvalue())
            error = failure.get("error", {})
            code = error.get("code") if isinstance(error, dict) else None
        except (ValueError, AttributeError):
            code = None
        raise ValueError(
            code
            if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,100}", code)
            else "BACKEND_COMMAND_FAILED"
        )
    return json.loads(output.getvalue())


def read_evidence(path: Path, maximum=16 * 1024**2) -> tuple[bytes, str]:
    path = path.absolute()
    raw, _ = read_regular(path.parent, path.name, maximum, reject_hardlinks=True)
    return raw, hashlib.sha256(raw).hexdigest()


def failure_code(error: BaseException) -> str:
    code = str(getattr(error, "code", str(error)))
    return code if re.fullmatch(r"[A-Z0-9_]{1,100}", code) else type(error).__name__


def approve_platform(
    path: Path,
    database: Path,
    *,
    ask: Callable[[str], str],
    show: Callable[[dict], None],
    harness_id: UUID | None = None,
) -> dict:
    """Existing platform acceptance API is reached only after exact local consent."""
    from adaptive_agent_harness.contracts.integration import IntegratedExecutionRequest

    raw, digest = read_evidence(path)
    request = IntegratedExecutionRequest.model_validate_json(raw)
    request.runtime_approval.require_current()
    if harness_id is not None and str(request.context.harness_id) != str(harness_id):
        raise ValueError("UI_EXECUTION_PROJECT_HARNESS_MISMATCH")
    show(
        {
            "purpose": "실제 Harness 실행 / Scheduler / Runtime",
            "approval_file_sha256": digest,
            "request_subject_sha256": request.subject_sha256,
            "review": json.loads(raw),
            "limits_notice": "명령·Mount·Artifact·CPU/RAM/PID·Network·Timeout·만료 및 보호 조건을 확인하세요",
            "additional_downloads_or_installations": "승인된 Backend 계약 이외 추가 작업 없음",
        }
    )
    if ask("승인하려면 approve " + digest + " 입력 (Enter: 거부): ").strip() != "approve " + digest:
        return {"status": "DENIED", "executed": False}
    if read_evidence(path)[1] != digest:
        raise ValueError("APPROVAL_REVIEW_CHANGED")
    return cli_result(
        [
            "platform",
            "run",
            "--db",
            str(database.absolute()),
            "--request",
            str(path.absolute()),
            "--approved-sha256",
            digest,
            "--execute-approved",
        ],
        progress=show,
    )


def approve_camera_review(path: Path, project_state: Path, *, ask, show) -> dict:
    """Human consent → existing exact approval API → existing camera dispatcher.

    No shell, alternate runtime, authority reset or copied SHA from the operator.
    """
    import os
    import runpy
    from datetime import datetime

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.contracts.vision_input import camera_file_agent
    from adaptive_agent_harness.contracts.wheel_policy import CredentialContentApproval
    from adaptive_agent_harness.porting.camera_live_review import validate_camera_review
    from adaptive_agent_harness.porting.vision_standalone_review import save_once
    from adaptive_agent_harness.runtime.vision_standalone import approval_subjects

    path = path.absolute()
    raw, digest = read_evidence(path, maximum=32 * 1024**2)
    review = json.loads(raw)
    scope = review["scope"]
    state = workflow.load_project(project_state)
    profile = camera_file_agent(scope)
    if (
        profile is None
        or scope.get("protocol") != "CAMERA_VISION_E2E_DEV_TEST_V1"
        or state.agent is None
        or profile.binding.agent_source_sha256 != state.agent.analysis.source.content_sha256
        or state.hardware is None
        or profile.binding.hardware_sha256
        != content_hash(state.hardware.target.model_dump(mode="json"))
        or state.project_root != scope["project_root"]
    ):
        raise ValueError("UI_CAMERA_PROJECT_SOURCE_MISMATCH")
    show(
        {
            "purpose": "기존 Gazebo Camera → 등록된 FILE_CLI Agent → Collector",
            "sha256": digest,
            "status": review["status"],
            "execution": {
                key: scope.get(key)
                for key in (
                    "image_id",
                    "harness_id",
                    "agent_argv",
                    "mounts",
                    "environment",
                    "session_seconds",
                    "camera_attempts",
                    "container_seconds",
                    "agent_process_seconds",
                    "storage",
                    "resource_policy",
                    "expires_at",
                    "network_contract",
                )
            },
            "agent_source_sha256": profile.binding.agent_source_sha256,
            "model_sha256": profile.binding.model_files,
            "guest_uid_gid": [profile.guest_uid, profile.guest_gid],
            "input": {
                "transport": "FILE_CLI",
                "capture_frames": 120,
                "processed_frame_indices": list(profile.sample_indices),
            },
            "output_schema": profile.document_schema.model_dump(mode="json"),
            "content_policy": scope.get("agent_runtime_policy"),
            "downloads_installations": "0; network none; existing read-only image/artifacts",
            "review_artifact": str(path),
            "metrics": "UNKNOWN_BEFORE_EXECUTION",
        }
    )
    if review.get("status") == "BLOCKED_NOT_REQUESTED":
        completion = scope.get("agent_payload_completion")
        if completion and Path(completion).is_file():
            from adaptive_agent_harness.orchestration.tui_evidence import (
                PREFIX,
                link_platform_evidence,
                read_pin,
            )
            from adaptive_agent_harness.porting.camera_live_review import (
                finalize_camera_file_review,
            )

            target, checksum = finalize_camera_file_review(path, digest)
            references = [name for name in state.artifacts if name.startswith(PREFIX)]
            if references:
                previous = read_pin(
                    Path(state.workspace_root) / references[-1], state.artifacts[references[-1]]
                )
                link_platform_evidence(
                    project_state,
                    {
                        **previous["references"],
                        "camera_review": {"path": str(target), "sha256": checksum},
                    },
                )
            return approve_camera_review(target, project_state, ask=ask, show=show)
        return {
            "status": "BLOCKED",
            "executed": False,
            "reasons": review.get("blocking_gates", ["CAMERA_RUNTIME_PREREQUISITES"]),
        }
    validate_camera_review(path, digest)
    if (
        ask("표시된 정확한 검토 범위를 승인하려면 '실행 승인' 입력 (Enter: 거부): ").strip()
        != "실행 승인"
    ):
        return {"status": "DENIED", "executed": False}
    if read_evidence(path, maximum=32 * 1024**2)[1] != digest:
        raise ValueError("APPROVAL_REVIEW_CHANGED")
    validate_camera_review(path, digest)
    expiry = datetime.fromisoformat(scope["expires_at"])
    authorization = {
        "grants": [
            IntegrationApproval(
                action=action,
                subject_sha256=subject,
                approved_by="EXPLICIT_LOCAL_TUI_CAMERA_USER",
                expires_at=expiry,
                status="APPROVED",
                review_sha256=digest,
            ).model_dump(mode="json")
            for action, subject in approval_subjects(scope).items()
        ],
        "content": CredentialContentApproval(
            approved_by="EXPLICIT_LOCAL_TUI_CAMERA_USER",
            expires_at=expiry,
            decision="APPROVE",
            review_sha256=review["content_approval"]["review_sha256"],
            environment_sha256=review["environment_sha256"],
            risk_acknowledgement="Only displayed exact files, hashes, environment and read-only runtime scope",
        ).model_dump(mode="json"),
        "payload_reuse": {
            "approved": True,
            "environment_sha256": review["environment_sha256"],
            "runtime_manifest_sha256": scope["runtime_manifest_sha256"],
            "files": 2599,
            "pandas_files": 396,
        },
    }
    auth = path.parent / "authorization.json"
    save_once(auth, authorization)
    script = Path(scope["project_root"]) / "scripts/run_vision_integrated_review.py"
    names = (
        "AAH_CAMERA_REVIEW_PATH",
        "AAH_CAMERA_REVIEW_SHA256",
        "AAH_CAMERA_AUTHORIZATION",
        "AAH_EDGE_REVIEW_PATH",
        "AAH_ARM64_REVIEW_PATH",
        "AAH_STANDALONE_REVIEW_PATH",
    )
    previous = {name: os.environ.get(name) for name in names}
    cwd = Path.cwd()
    try:
        for name in names:
            os.environ.pop(name, None)
        os.environ.update(
            AAH_CAMERA_REVIEW_PATH=str(path),
            AAH_CAMERA_REVIEW_SHA256=digest,
            AAH_CAMERA_AUTHORIZATION=str(auth),
        )
        os.chdir(scope["project_root"])
        dispatcher = runpy.run_path(str(script), run_name="aah_existing_camera_dispatch")
        # Backend progress uses the existing terminal output adapter. Raw prints
        # cannot escape the fullscreen terminal renderer or corrupt its cursor.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            dispatcher["main"](progress=show)
    finally:
        os.chdir(cwd)
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    result_path = Path(scope["execution_root"]) / "live-execution-assessment.json"
    result, result_sha = read_evidence(result_path)
    return {
        "status": json.loads(result)["status"],
        "executed": True,
        "review_sha256": digest,
        "result_path": str(result_path),
        "result_sha256": result_sha,
        "result": json.loads(result),
    }


class ProjectConsole:
    def __init__(
        self,
        state: Path | None = None,
        *,
        ask: Callable[[str], str] | None = None,
        write: Callable[[str], None] | None = None,
        remember: bool = False,
    ) -> None:
        self.ask = ask or input
        stream = sys.stdout
        self.write = write or (lambda value: print(value, file=stream, flush=True))
        self.state_path = None
        self.remember = remember
        self.selection_notice = None
        if state is not None:
            self.select(state)
        elif remember:
            from adaptive_agent_harness.orchestration.tui_workspace import selected_project

            try:
                saved = selected_project()
                if saved is not None:
                    self.state_path = saved
            except (OSError, ValueError, RuntimeError):
                self.selection_notice = (
                    "저장된 프로젝트를 읽을 수 없습니다. 기존 DB는 수정하지 않았습니다."
                )

    def show(self, value: object) -> None:
        self.write(terminal_text(value))

    def select(self, path: Path) -> None:
        workflow.load_project(path.absolute())
        self.state_path = path.absolute()
        if self.remember:
            from adaptive_agent_harness.orchestration.tui_workspace import remember_project

            try:
                remember_project(self.state_path)
            except (OSError, ValueError, RuntimeError):
                self.selection_notice = (
                    "프로젝트는 선택됐지만 다음 실행을 위한 선택 기록은 저장하지 못했습니다."
                )

    def select_existing_project(self) -> None:
        from adaptive_agent_harness.orchestration.tui_workspace import project_candidates

        try:
            candidates = project_candidates(include_repository=self.remember)
        except (OSError, ValueError, RuntimeError):
            candidates = project_candidates(include_repository=False)
        labels = []
        for path in candidates:
            try:
                state = workflow.load_project(path)
                labels.append(
                    terminal_text(state.objective)
                    + (" · Agent 등록됨" if state.agent else " · Agent 미등록")
                )
            except (OSError, ValueError, RuntimeError):
                labels.append(terminal_text(path.parent.name) + " · 체크포인트 확인 필요")
        selected = self.choose("프로젝트 선택", labels + ["다른 Workspace 폴더 탐색"])
        if selected is None:
            return
        if selected > len(candidates):
            root = Path(self.field("Workspace 폴더", str(Path.cwd()), required=True)).absolute()
            candidates = project_candidates(include_repository=False, extra_roots=(root,))
            if not candidates:
                self.show({"status": "BLOCKED", "reason": "WORKSPACE_PROJECTS_NOT_FOUND"})
                return
            selected = self.choose(
                "프로젝트 선택", [terminal_text(p.parent.name) for p in candidates]
            )
            if selected is None:
                return
        path = candidates[selected - 1]
        self.select(path)
        self.view("/project")

    def project(self) -> IncubationProject:
        if self.state_path is None:
            raise ValueError("PROJECT_SELECTION_REQUIRED")
        return workflow.load_project(self.state_path)

    def choose(self, title: str, labels: list[str]) -> int | None:
        self.write(title)
        for index, label in enumerate(labels, 1):
            self.write(f"{index}. {label}")
        answer = self.ask("선택 (0: 돌아가기): ").strip()
        if answer in {"", "0"}:
            return None
        if not answer.isdecimal() or not 1 <= int(answer) <= len(labels):
            raise ValueError("MENU_SELECTION_INVALID")
        return int(answer)

    def field(self, label: str, default: object = None, *, required: bool = False) -> str:
        while True:
            prompt = label + (" [" + str(default) + "]" if default is not None else "") + ": "
            value = self.ask(prompt).strip()
            if not value and default is not None:
                value = str(default)
            if value or not required:
                return value
            self.write("필수 입력입니다. Ctrl-C로 취소할 수 있습니다.")

    def perform(
        self, label: str, callback: Callable[[], object], *, parent: UUID | None = None
    ) -> object:
        self.project()
        history = TaskHistory(self.state_path)
        task = history.start(label, parent=parent)
        self.show({"task_id": str(task), "stage": label, "progress": "INDETERMINATE"})
        try:
            result = callback()
        except (Exception, KeyboardInterrupt, SystemExit) as error:
            # Preserve the interruption; no implicit retry, scheduler stop or resource release.
            history.finish(task, error=failure_code(error))
            raise
        if (
            isinstance(result, dict)
            and result.get("executed") is False
            and result.get("status") in {"BLOCKED", "DENIED"}
        ):
            history.finish(task, error=result["status"], blocked=True)
            self.show(result)
            return result
        if isinstance(result, dict) and result.get("status") in {
            "HALTED",
            "FAILED",
            "FAILED_RETRYABLE",
        }:
            history.finish(task, error=result["status"])
            self.show(result)
            return result
        history.finish(task, result)
        self.show(result)
        return result

    def view(self, command: str) -> None:
        result = workflow.project_view(self.project(), command)
        evidence = self.linked_evidence()
        if evidence:
            result["linked_read_only_evidence"] = evidence
        self.show(result)

    def linked_evidence(self) -> dict:
        if self.state_path is None:
            return {}
        from adaptive_agent_harness.orchestration.tui_evidence import linked_platform_evidence

        return linked_platform_evidence(self.state_path)

    def select_campaign_candidate(self) -> None:
        from adaptive_agent_harness.orchestration.tui_evidence import campaign_selections

        self.project()
        pairs = campaign_selections(self.state_path)
        if not pairs:
            self.show({"status": "BLOCKED", "reason": "NO_VERIFIED_OFFLINE_SELECTION"})
            return
        selected = self.choose(
            "AAH Evaluator 채택 후보 · OFFLINE ONLY",
            [pair["cycle_id"] + " · " + ", ".join(pair["candidate_diff"]) for pair in pairs],
        )
        if selected is not None:
            self.perform("기존 AAH 선정 후보 고정 · 실행 권한 없음", lambda: pairs[selected - 1])

    def form(self, command: str, action: str | None = None) -> list[str]:
        """Render Backend argparse fields rather than duplicating their contracts."""
        from adaptive_agent_harness.onboarding_cli import parser

        sub = next(a for a in parser()._actions if isinstance(a, argparse._SubParsersAction))
        leaf = sub.choices[command]
        if command == "data":
            nested = next(a for a in leaf._actions if isinstance(a, argparse._SubParsersAction))
            leaf = nested.choices[action]
        fields = [a for a in leaf._actions if a.option_strings and a.dest != "help"]
        for arg in fields:
            if (
                command == "maps" and action == "select" and arg.dest in {"world", "runtime_state"}
            ) or (command == "simulation" and action == "prepare" and arg.dest == "runtime_state"):
                arg.required = True
        values = [command] + ([action] if action else [])
        defaults = {}
        if command == "agent":
            source = Path(self.field("Agent 소스 디렉터리", required=True)).absolute()
            values += ["--source", str(source)]
            entry = next(
                (
                    p
                    for p in ("src/main.py", "main.py", "app.py", "__main__.py")
                    if (source / p).is_file()
                ),
                None,
            )
            defaults = {
                "kind": "PYTHON",
                "entrypoint": entry,
                "argv": shlex.join(["python", entry]) if entry else None,
            }
            fields = [a for a in fields if a.dest != "source"]
        if command == "harness":
            hardware = self.project().hardware
            capacity = hardware.target.hardware.resources if hardware else None
            cores = capacity.cpu_cores.value if capacity else None
            ram = capacity.ram_bytes.value if capacity else None
            defaults = {
                "cpu": str(min(2, cores or 2)),
                "ram_mib": str(min(3072, ram // 2**20 if ram else 3072)),
            }

        def collect(arg):
            default = defaults.get(arg.dest)
            if (
                default is None
                and arg.default not in (None, argparse.SUPPRESS, [])
                and not isinstance(arg.default, bool)
            ):
                default = arg.default
            label = arg.dest.replace("_", " ")
            if arg.choices:
                label += " (" + "/".join(str(v) for v in arg.choices) + ")"
            if isinstance(arg, argparse._StoreTrueAction):
                if self.field(label + " (yes/no)", "no") == "yes":
                    values.append(arg.option_strings[0])
                return
            value = self.field(label, default, required=arg.required)
            if value:
                if isinstance(arg, argparse._AppendAction):
                    for item in value.split(";"):
                        values.extend([arg.option_strings[0], item.strip()])
                else:
                    values.extend([arg.option_strings[0], value])

        for arg in fields:
            if arg.required:
                collect(arg)
        optional = [a for a in fields if not a.required and a.dest != "state"]
        while optional:
            selected = self.choose(
                "추가 입력 (모델/resource file·입출력·센서·Runtime 설정; 생략은 UNKNOWN)",
                [a.dest.replace("_", " ") for a in optional],
            )
            if selected is None:
                break
            collect(optional.pop(selected - 1))
        return values

    def onboarding(
        self, command: str, action: str | None = None, *, parent: UUID | None = None
    ) -> object:
        from adaptive_agent_harness.onboarding_cli import dispatch

        args = self.form(command, action)
        return self.perform(
            command, lambda: dispatch(args, state_path=self.state_path), parent=parent
        )

    def projects(self) -> None:
        selection = self.choose(
            "프로젝트", ["새 프로젝트 생성", "기존 state.sqlite 선택", "현재 프로젝트"]
        )
        if selection == 1:
            root = Path(self.field("AAH 프로젝트 경로", str(Path.cwd()))).absolute()
            name = self.field("프로젝트명", required=True)
            slug = re.sub(r"[^\w-]", "-", name)[:60] or "project"
            output = root / "artifacts" / ("tui-" + slug + "-" + uuid4().hex[:8])
            self.select(workflow.create_project(root, output, name))
            self.show(
                {
                    "project_state": str(self.state_path),
                    "next": "Agent·Hardware·입출력·모델·World/센서는 각 메뉴에서 등록",
                }
            )
        elif selection == 2:
            self.select_existing_project()
        elif selection == 3:
            self.view("/project")

    def automatic(self) -> None:
        """Offline sequence only; runtime requires its own displayed exact review."""
        from adaptive_agent_harness.onboarding_cli import dispatch

        self.project()
        history = TaskHistory(self.state_path)
        parent = history.start("분석 → Compatibility → Harness → Resolver/Porting", expanding=True)
        try:
            if self.project().agent is None:
                self.onboarding("agent", "register", parent=parent)
            if self.project().hardware is None:
                self.onboarding("hardware", "register", parent=parent)
            self.perform(
                "Compatibility·적응 계획",
                lambda: dispatch(["adaptation", "prepare"], state_path=self.state_path),
                parent=parent,
            )
            if self.project().harness is None:
                self.onboarding("harness", "generate", parent=parent)
            if self.project().porting_manifest_path is None:
                self.perform(
                    "Dependency·Porting 패키지",
                    lambda: dispatch(["porting", "prepare"], state_path=self.state_path),
                    parent=parent,
                )
            history.finish(
                parent,
                {
                    "static_preparation": "COMPLETED",
                    "runtime": "REVIEW_REQUIRED",
                    "benchmark": "NOT_EXECUTED",
                },
            )
        except (Exception, KeyboardInterrupt) as error:
            history.finish(parent, error=failure_code(error))
            raise

    def query_database(self, command: list[str]) -> None:
        path = self.field("기존 Backend SQLite 경로 (조회로 생성·복구하지 않음)", required=True)
        self.show(cli_result([*command, "--db", path, "--json"]))

    def monitor(self) -> None:
        self.project()
        history = TaskHistory(self.state_path)
        self.show(
            {
                "tasks": task_progress(history.load()),
                "runtime_metrics": {
                    name: "UNKNOWN" for name in ("CPU", "RAM", "FPS", "Latency", "Queue", "Cleanup")
                },
                "scope": "RECORDED_CHECKPOINT_NOT_CURRENT_LIVENESS",
            }
        )

    def evidence(self) -> None:
        selection = self.choose(
            "결과·증거",
            [
                "프로젝트 결과·Audit",
                "작업·증거 SHA 확인",
                "외부 증거 파일 연결 (실행 성공 판정 없음)",
                "연결된 Harness·적응·실행 증거 조회",
            ],
        )
        if selection == 1:
            self.view("/history")
        elif selection == 2:
            state = TaskHistory(self.state_path).load()
            for task in state.tasks:
                if task.evidence_path:
                    if read_evidence(Path(task.evidence_path))[1] != task.evidence_sha256:
                        raise ValueError("UI_EVIDENCE_CHANGED")
            self.monitor()
        elif selection == 3:
            path = Path(self.field("이미지·로그·그래프 파일 경로", required=True)).absolute()
            run = self.field("원본 실행 ID", required=True)
            _, digest = read_evidence(path, 64 * 1024**2)
            self.perform(
                "발표 증거 연결",
                lambda: {
                    "run_id": run,
                    "path": str(path),
                    "sha256": digest,
                    "verification": "USER_REFERENCE_NOT_EXECUTION_VERIFICATION",
                },
            )
        elif selection == 4:
            self.show(self.linked_evidence())

    def execution(self) -> None:
        from adaptive_agent_harness.onboarding_cli import dispatch

        selection = self.choose(
            "실행·시뮬레이션",
            [
                "현재 실행 준비 상태",
                "World 목록·센서 확인",
                "World 선택",
                "실행 검토 준비",
                "정확한 Platform 검토 승인·실행",
                "Standalone 검토·기존 승인 파일로 실행",
                "Scheduler Stop·Cleanup (기존 정확한 종료 승인 필요)",
                "등록된 Agent·기존 Gazebo Camera 검토·실행",
            ],
        )
        if selection == 1:
            self.view("/simulation")
        elif selection == 2:
            self.perform(
                "World 목록", lambda: dispatch(["maps", "list"], state_path=self.state_path)
            )
        elif selection == 3:
            from adaptive_agent_harness.contracts.user_world import GazeboWorldCapabilities
            from adaptive_agent_harness.porting.user_world import discover_user_worlds

            state = self.project()
            try:
                worlds = discover_user_worlds(Path(state.project_root))
            except ValueError as error:
                self.show(
                    {
                        "status": "BLOCKED",
                        "reason": failure_code(error),
                        "next": "결과·증거 메뉴에서 원본 World와 경로·Plugin 진단을 확인하세요.",
                        "simulation_executed": False,
                    }
                )
                return
            if not worlds:
                self.show({"status": "BLOCKED", "reason": "WORLD_SELECTION_REQUIRED"})
                return
            selected = self.choose("World 선택", list(worlds))
            if selected is not None:
                self.perform(
                    "World 선택",
                    lambda: workflow.bind_user_map(
                        self.state_path, worlds[selected - 1], GazeboWorldCapabilities()
                    ),
                )
        elif selection == 4:
            if self.project().harness is None:
                self.show(
                    {
                        "status": "BLOCKED",
                        "reason": "GENERATE_HARNESS_BEFORE_NEW_SIMULATION",
                        "next": "Harness 검토·Payload·의존성·Mount 조건을 먼저 충족해야 합니다.",
                        "simulation_executed": False,
                    }
                )
                return
            self.onboarding("simulation", "prepare")
        elif selection == 5:
            state = self.project()
            self.require_x86(state)
            if state.harness is None:
                raise ValueError("PROJECT_HARNESS_REQUIRED")
            review = Path(self.field("IntegratedExecutionRequest 검토 파일", required=True))
            db = Path(self.field("기존 Platform SQLite", required=True))
            self.perform(
                "승인 검토·Harness 실행",
                lambda: approve_platform(
                    review,
                    db,
                    ask=self.ask,
                    show=self.show,
                    harness_id=state.harness.context.harness_id,
                ),
            )
        elif selection == 6:
            state = self.project()
            self.require_x86(state)
            if not state.simulation_review_path:
                raise ValueError("STANDALONE_REVIEW_REQUIRED")
            path = Path(state.simulation_review_path)
            raw, digest = read_evidence(path)
            self.show({"purpose": "Standalone Live", "sha256": digest, "review": json.loads(raw)})
            approvals = self.field(
                "현재 검토에 결합된 승인 JSON 파일 (새 권한 자동 발급 없음)", required=True
            )
            if self.ask("승인하려면 approve " + digest + ": ").strip() != "approve " + digest:
                self.show({"status": "DENIED"})
                return
            if read_evidence(path)[1] != digest:
                raise ValueError("APPROVAL_REVIEW_CHANGED")
            self.perform(
                "Standalone Live",
                lambda: dispatch(
                    ["simulation", "run", "--approvals", approvals, "--review-sha256", digest],
                    state_path=self.state_path,
                ),
            )
        elif selection == 7:
            db = self.field("기존 Platform SQLite", required=True)
            run_id = self.field("중단할 실행 ID", required=True)
            approval = Path(self.field("정확한 종료 승인 JSON", required=True))
            digest = self.confirm_existing_review(approval, "Scheduler Stop·Drain·Cleanup")
            if digest is not None:
                self.perform(
                    "Scheduler Stop",
                    lambda: cli_result(
                        [
                            "platform",
                            "cancel",
                            "--db",
                            db,
                            "--run-id",
                            run_id,
                            "--approval",
                            str(approval.absolute()),
                            "--approved-sha256",
                            digest,
                        ]
                    ),
                )
        elif selection == 8:
            self.require_x86(self.project())
            reference = self.linked_evidence().get("camera_review")
            if reference is None:
                self.show(
                    {
                        "status": "BLOCKED",
                        "reason": "SOURCE_BOUND_CAMERA_REVIEW_REQUIRED",
                        "executed": False,
                    }
                )
                return
            path = Path(reference["path"])
            if read_evidence(path, maximum=32 * 1024**2)[1] != reference["sha256"]:
                raise ValueError("TUI_CAMERA_REVIEW_CHANGED")
            self.perform(
                "기존 Gazebo·등록 Agent 실행 검토",
                lambda: approve_camera_review(path, self.state_path, ask=self.ask, show=self.show),
            )

    @staticmethod
    def require_x86(state: IncubationProject) -> None:
        if (
            state.hardware is None
            or state.hardware.target.hardware.platform.architecture.value != "x86_64"
        ):
            raise ValueError("ARM64_DEFERRED_OR_TARGET_ARCHITECTURE_UNKNOWN")

    def confirm_existing_review(self, path: Path, purpose: str) -> str | None:
        raw, digest = read_evidence(path)
        self.show({"purpose": purpose, "sha256": digest, "review": json.loads(raw)})
        if (
            self.ask("승인하려면 approve " + digest + " (Enter: 거부): ").strip()
            != "approve " + digest
        ):
            self.show({"status": "DENIED", "executed": False})
            return None
        if read_evidence(path)[1] != digest:
            raise ValueError("APPROVAL_REVIEW_CHANGED")
        return digest

    def menu(self, selection: int) -> None:
        if selection == 1:
            return self.projects()
        if selection == 2:
            sub = self.choose(
                "Agent",
                [
                    "등록·분석·Requirement",
                    "등록 결과·소스 지문",
                    "입력 Sensor 계약",
                    "출력/입력 등 추가 계약은 등록 폼에서 지정",
                    "Runtime 이미지 없이 소스·Requirement만 분석",
                ],
            )
            if sub == 1:
                self.onboarding("agent", "register")
            elif sub == 2:
                self.view("/agent")
            elif sub == 3:
                self.sensor_form("require")
            elif sub == 4:
                self.show(
                    {
                        "input_output": "등록 폼의 input/output transport·field·topic 사용",
                        "model_files": "resource file에서 명시적으로 선택; 자동 다운로드·실행 없음",
                    }
                )
            elif sub == 5:
                from adaptive_agent_harness.analyzer import AgentAnalyzer

                source = Path(self.field("Agent 소스 디렉터리", required=True)).absolute()
                self.perform(
                    "Agent 요구사항 분석",
                    lambda: (
                        AgentAnalyzer()
                        .analyze(source, include_requirement_analysis=True)
                        .model_dump(mode="json")
                    ),
                )
        elif selection == 3:
            sub = self.choose("Hardware", ["프로파일 등록", "등록 결과", "Sensor 제공 계약"])
            if sub == 1:
                self.onboarding("hardware", "register")
            elif sub == 2:
                self.view("/hardware")
            elif sub == 3:
                self.sensor_form("provide")
        elif selection == 4:
            sub = self.choose(
                "Harness·환경 적응",
                [
                    "오프라인 자동 준비",
                    "Harness 생성",
                    "Compatibility·Resolver·적응 계획",
                    "Harness 결과",
                    "Porting 준비 상태 (ARM64 실행 DEFERRED)",
                    "AAH Evaluator 채택 후보 선택 (오프라인 검토)",
                    "Storage·I/O 적응 후보·준비 상태 (오프라인)",
                ],
            )
            if sub == 1:
                self.automatic()
            elif sub == 2:
                self.onboarding("harness", "generate")
            elif sub == 3:
                self.onboarding("adaptation", "prepare")
            elif sub == 4:
                self.view("/harness")
            elif sub == 5:
                self.view("/porting-status")
            elif sub == 6:
                self.select_campaign_candidate()
            elif sub == 7:
                data = self.linked_evidence().get("io_adaptation")
                if data is None:
                    self.show({"status": "UNKNOWN", "reason": "No source-bound I/O evidence"})
                else:
                    from adaptive_agent_harness.contracts.io_adaptation import IOStrategy

                    storage = data["storage"]["identity"]
                    original_io = IOStrategy.from_controls(data["baseline"]["controls"])
                    selected = data["decision"].get("review_candidate_sha256")
                    self.show(
                        {
                            "scope": "OFFLINE · Payload NOT executed",
                            "candidate_count": data["candidate_count"],
                            "runtime_ready": False,
                            "approval": data["approval"],
                            "storage": {
                                k: storage.get(k, "UNKNOWN")
                                for k in ("filesystem", "block_device", "windows_mount")
                            },
                            "historical_readiness": data["decision"]["historical_readiness"],
                            "selected_for_review_only": next(
                                (c["settings"] for c in data["candidates"] if c["id"] == selected),
                                None,
                            ),
                            "candidates": [
                                c["id"][:12]
                                + " · "
                                + (
                                    "REJECT"
                                    if any(v is False for v in c["gates"].values())
                                    else "HOLD"
                                    if any(v is None for v in c["gates"].values())
                                    else "REVIEW"
                                    if c["id"] == selected
                                    else "ELIGIBLE"
                                )
                                + " · "
                                + ", ".join(
                                    f"{k}={v}"
                                    for k, v in c["settings"].items()
                                    if v != getattr(original_io, k)
                                )
                                for c in data["candidates"]
                            ],
                            "storage_fingerprint": data["storage_fingerprint"],
                            "performance": "UNKNOWN · no measured improvement",
                        }
                    )
        elif selection == 5:
            self.execution()
        elif selection == 6:
            sub = self.choose(
                "Benchmark·최적화",
                [
                    "프로젝트 Benchmark·적응 결과",
                    "기존 ABBA SQLite 결과",
                    "기존 Optimization 결과",
                    "Benchmark 실행 검토 준비",
                    "Benchmark 검토·기존 승인 파일로 실행",
                ],
            )
            if sub == 1:
                self.view("/benchmark")
                self.view("/adaptation")
            elif sub in (2, 3):
                self.query_database(
                    ["benchmark", "paired"] if sub == 2 else ["optimization", "list"]
                )
            elif sub == 4:
                state = self.project()
                if not state.simulation_state_path:
                    raise ValueError("SIMULATION_CHECKPOINT_REQUIRED")
                output = self.field("새 검토 출력 디렉터리", required=True)
                self.perform(
                    "Benchmark 검토 준비",
                    lambda: cli_result(
                        [
                            "simulation",
                            "prepare-benchmark",
                            "--state",
                            state.simulation_state_path,
                            "--output",
                            output,
                        ]
                    ),
                )
            elif sub == 5:
                self.require_x86(self.project())
                review = Path(self.field("Benchmark 검토 JSON", required=True))
                approvals = self.field("현재 검토의 승인 JSON 파일", required=True)
                if self.confirm_existing_review(review, "Benchmark Live") is not None:
                    self.perform(
                        "Benchmark Live",
                        lambda: cli_result(
                            [
                                "simulation",
                                "run-benchmark",
                                "--review",
                                str(review.absolute()),
                                "--approvals",
                                approvals,
                            ]
                        ),
                    )
        elif selection == 7:
            sub = self.choose(
                "실행 현황·로그",
                [
                    "작업 진행률·복원",
                    "Scheduler·예약 checkpoint",
                    "Runtime checkpoint",
                    "Audit checkpoint",
                ],
            )
            if sub == 1:
                self.monitor()
            elif sub:
                self.query_database(
                    {2: ["status"], 3: ["runtime", "list"], 4: ["audit", "list"]}[sub]
                )
        elif selection == 8:
            self.evidence()
        elif selection == 9:
            sub = self.choose(
                "설정·보안·승인",
                [
                    "개인용 CLI 환경 초기화",
                    "Doctor (Docker·외부 도구 probe 없음)",
                    "승인·보안 정책",
                    "기존 LLM/고급 콘솔",
                ],
            )
            if sub in (1, 2):
                root = self.field("Personal CLI 저장 경로", ".aah")
                values = ["init", "--mode", "personal"] if sub == 1 else ["doctor"]
                self.show(cli_result([*values, "--root", root, "--json"]))
            elif sub == 3:
                self.show(
                    {
                        "Live": "정확한 SHA·만료·Revision·명령·Mount·자원·유효 세션 필요",
                        "ARM64": "DEFERRED",
                        "Phase6A": "BLOCKED / INCONCLUSIVE",
                        "optimization": "HOLD",
                        "approval": "실행 메뉴에서 검토 전체 표시 후 approve <SHA>; Enter 거부",
                    }
                )
            elif sub == 4:
                self.write("기존 고급 콘솔: aah chat. 통합 TUI는 LLM/API 없이 동작합니다.")

    def sensor_form(self, action: str) -> None:
        self.onboarding("data", action)

    def run(self) -> int:
        if self.remember and self.state_path is None:
            self.select_existing_project()
        while True:
            try:
                self.write("\nAAH | 프로젝트 중심 TUI | ARM64 DEFERRED")
                if self.state_path:
                    self.show({"project": str(self.state_path)})
                choice = self.choose("메인 메뉴", list(MENUS))
                if choice is None:
                    return 0
                self.menu(choice)
            except EOFError:
                return 0
            except KeyboardInterrupt:
                self.write(
                    "현재 입력/작업 중단. Runtime 종료·자원 반환은 Backend 증거를 확인하세요."
                )
            except (OSError, ValueError, RuntimeError) as error:
                self.show(
                    {
                        "error": type(error).__name__,
                        "code": str(error)
                        if re.fullmatch(r"[A-Z0-9_]{1,100}", str(error))
                        else "BACKEND_VALIDATION_FAILED",
                        "automatic_retry": False,
                    }
                )
            except SystemExit:
                # Backend argparse diagnostics must not close the entire console.
                self.write("입력 형식 오류; 프로젝트와 실행 권한을 확인하세요.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aah tui", description="프로젝트 중심 통합 TUI")
    parser.add_argument("--state", type=Path, help="기존 onboarding state.sqlite")
    parser.add_argument("--json", action="store_true", help="비대화형 메뉴·기능 조회만")
    parser.add_argument("--plain", action="store_true", help="기존 줄 단위 터미널 폼 사용")
    parser.add_argument(
        "--presentation", action="store_true", help="터미널 발표 모드: 민감 경로·값 마스킹"
    )
    args = parser.parse_args(argv)
    if args.json:
        result = {"menus": MENUS, "execution_authority": False, "ARM64": "DEFERRED"}
        if args.state is not None:
            try:
                state = workflow.load_project(args.state.absolute())
                result.update(
                    project=workflow.project_view(state),
                    tasks=task_progress(TaskHistory(args.state).load()),
                    read_only=True,
                    current_liveness="UNKNOWN",
                )
            except (OSError, ValueError, RuntimeError):
                print(json.dumps({"error": "PROJECT_CHECKPOINT_UNAVAILABLE"}))
                return 2
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(
            json.dumps(
                {
                    "error": "TUI_REQUIRES_INTERACTIVE_TERMINAL",
                    "hint": "Use CLI subcommands or tui --json",
                }
            )
        )
        return 2
    try:
        if args.plain:
            if args.presentation:
                print(json.dumps({"error": "PRESENTATION_REQUIRES_DASHBOARD"}))
                return 2
            return ProjectConsole(args.state, remember=True).run()
        from adaptive_agent_harness.premium_console import run_dashboard

        return run_dashboard(args.state, presentation=args.presentation)
    except (OSError, ValueError, RuntimeError):
        print(json.dumps({"error": "PROJECT_CHECKPOINT_UNAVAILABLE"}))
        return 2
