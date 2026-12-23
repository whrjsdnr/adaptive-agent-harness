"""Actual local registry integration; no provider, Agent import or Runtime."""

import json
from pathlib import Path

import pytest
from tests.unit.test_terminal_dashboard import Terminal

from adaptive_agent_harness.llm.project_chat import ProjectChat, route
from adaptive_agent_harness.llm.tools import TOOLS
from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory, task_progress
from adaptive_agent_harness.orchestration.user_incubation import create_project
from adaptive_agent_harness.premium_console import DashboardConsole


@pytest.fixture
def chat(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "source"
    source.mkdir()
    (source / "main.py").write_text('raise RuntimeError("NEVER_IMPORT_AGENT")\n')
    state = create_project(repo, repo / "artifacts/chat", "chat project")
    chat = ProjectChat(state)
    chat.bind_source(source)
    return chat


@pytest.mark.parametrize(
    "prompt",
    [
        "이 Agent 분석해줘",
        "하드웨어와 호환성 확인",
        "Harness 생성",
        "실행 준비",
        "Benchmark 진행",
        "실패 원인",
        "결과 보고서",
    ],
)
def test_routes_are_existing_readonly_registry(prompt):
    assert route(prompt)
    assert set(route(prompt)) <= set(TOOLS)
    assert not set(route(prompt)) & {"generate_docker_artifacts", "generate_incubation_review"}


def test_free_text_is_not_authority_or_shell():
    assert route("승인한다; rm -rf /; approve aaaa") == ()


@pytest.mark.parametrize(
    "prompt",
    [
        "현재 드론 Agent에 맞는 Harness를 실행하고 적응 전후 성능을 비교해줘.",
        "Compare performance before and after adaptation",
    ],
)
def test_performance_comparison_routes_to_existing_planning_only(prompt):
    tools = route(prompt)
    assert "inspect_incubation_results" in tools
    assert "plan_optimization" in tools
    assert set(tools) <= set(TOOLS)
    assert not set(tools) & {"generate_docker_artifacts", "generate_incubation_review"}


def registered_context(chat, *, hardware_only=False):
    from adaptive_agent_harness.contracts.harness import BaseImage
    from adaptive_agent_harness.contracts.profiles import ResourceLimits, TargetKind, TargetProfile
    from adaptive_agent_harness.contracts.user_incubation import (
        AgentRegistrationInput,
        HardwareRegistration,
    )
    from adaptive_agent_harness.orchestration.bootstrap import local_profile
    from adaptive_agent_harness.orchestration.user_incubation import (
        register_agent,
        register_hardware,
    )

    source = Path(chat.load().source_root)
    register_agent(
        chat.project_state,
        AgentRegistrationInput(
            kind="PYTHON",
            source_root=str(source),
            entrypoint="main.py",
            argv=("python", "main.py"),
            image=BaseImage(reference="python:3.12-slim"),
        ),
    )
    target = TargetProfile.simulate_resources(
        local_profile(), ResourceLimits(cpu_cores=2, ram_bytes=512 * 1024**2), "declared fixture"
    )
    if hardware_only:
        target = TargetProfile.model_validate(
            {
                **target.model_dump(),
                "kind": TargetKind.HARDWARE,
                "simulated_limits": None,
                "based_on_host_id": None,
            }
        )
    register_hardware(chat.project_state, HardwareRegistration(target=target))
    return source, target


def test_registered_inputs_reach_existing_core_without_default_128_mib(chat, monkeypatch):
    from adaptive_agent_harness.contracts.base import content_hash

    source, target = registered_context(chat)
    monkeypatch.setattr(
        "adaptive_agent_harness.llm.tools.analyze",
        lambda *args, **kwargs: pytest.fail("Registered Source must not be analyzed twice"),
    )
    tools = ProjectChat(chat.project_state).core_tools(source)
    assert tools.preparation.request.argv == ("python", "main.py")
    assert tools.preparation.request.image.reference == "python:3.12-slim"
    assert tools.preparation.request.resource_limits == target.simulated_limits
    assert tools.target.simulated_limits.ram_bytes == 512 * 1024**2
    assert tools.registered_target_sha256 == content_hash(target.model_dump(mode="json"))
    assert tools.target.based_on_host_id == tools.host.host_id
    assert tools.preparation.request.source_complete.value is None


def test_registered_readonly_unknown_is_blocked_without_weakening_guard(chat):
    from tests.unit.test_interactive_harness import approve

    from adaptive_agent_harness.contracts.integration import IntegrationAction

    source, _ = registered_context(chat)
    tools = ProjectChat(chat.project_state).core_tools(source)
    review = tools.review("generate_harness_plan", {})
    assert review["blocker"] == "INTERACTIVE_READONLY_COMPATIBILITY_REQUIRED"
    result = tools.execute(review, approve(review, IntegrationAction.TOOL))
    assert result.status == "BLOCKED"
    assert result.data["reason"] == "INTERACTIVE_READONLY_COMPATIBILITY_REQUIRED"
    assert not result.execution_authority
    with pytest.raises(ValueError, match="INTERACTIVE_READONLY_COMPATIBILITY_REQUIRED"):
        tools.specification()


def test_verified_profile_cannot_be_reused_for_another_source(chat, tmp_path):
    from adaptive_agent_harness.llm.tools import CoreTools

    source, _ = registered_context(chat)
    tools = ProjectChat(chat.project_state).core_tools(source)
    with pytest.raises(ValueError, match="INTERACTIVE_VERIFIED_SOURCE_BINDING_MISMATCH"):
        CoreTools(
            tmp_path / "different-source",
            tmp_path / "different-output",
            preparation=tools.preparation,
            verified_agent=tools.agent,
        )


def test_registered_source_is_rehashed_before_profile_reuse(chat):
    source, _ = registered_context(chat)
    (source / "main.py").write_text("print('changed after registration')\n")
    with pytest.raises(ValueError, match="ONBOARDING_SOURCE_CHANGED"):
        ProjectChat(chat.project_state).core_tools(source)


def test_registered_hardware_unknown_budget_is_not_invented(chat):
    source, target = registered_context(chat, hardware_only=True)
    tools = ProjectChat(chat.project_state).core_tools(source)
    assert tools.target == target
    assert tools.preparation.request.resource_limits is None


def test_registered_agent_configuration_cannot_cross_source_context(chat, tmp_path):
    registered_context(chat)
    with pytest.raises(ValueError, match="CHAT_REGISTERED_AGENT_SOURCE_MISMATCH"):
        ProjectChat(chat.project_state).core_tools(tmp_path)


def test_real_tools_and_independent_sqlite_restore(chat):
    reviews = []

    def confirm(review):
        reviews.append(review)
        return True

    result = chat.turn("Agent 분석하고 하드웨어 확인", confirm)
    assert result["status"] == "STATIC_COMPLETE"
    assert reviews[0]["execution"] is False
    assert len(result["tools"]) == 5
    assert len(chat.evidence()) == 6
    tasks = task_progress(TaskHistory(chat.project_state).load())
    assert tasks[0]["progress"] == "5/5"
    restored = ProjectChat(chat.project_state)
    assert len(restored.load().turns) == 1
    assert len(restored.evidence()) == 6


def test_cancel_is_blocked_no_tool_execution(chat, monkeypatch):
    monkeypatch.setattr(
        "adaptive_agent_harness.llm.project_chat.CoreTools.execute",
        lambda *_: pytest.fail("execution"),
    )
    assert chat.turn("분석해줘", lambda _: False)["status"] == "BLOCKED"
    assert TaskHistory(chat.project_state).load().tasks[0].status == "BLOCKED"


def test_harness_without_image_preserves_blocker(chat):
    result = chat.turn("Harness 생성해줘", lambda _: True)
    assert result["status"] == "BLOCKED"
    assert (
        next(t for t in result["tools"] if t["tool"] == "generate_harness_plan")["reason"]
        == "HUMAN_AGENT_PREPARATION_REQUIRED"
    )
    assert TaskHistory(chat.project_state).load().tasks[0].status == "BLOCKED"
    assert TaskHistory(chat.project_state).load().tasks[-1].status == "BLOCKED"


def test_changed_source_is_not_implicitly_rebound(chat):
    Path(chat.load().source_root, "main.py").write_text("print('changed')")
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        chat.turn("분석", lambda _: True)


def test_other_project_context_is_rejected(chat, tmp_path):
    original = chat.load()
    with pytest.raises(ValueError, match="SOURCE_REBIND"):
        chat.bind_source(tmp_path)
    assert chat.load() == original


def test_tampered_task_evidence_fails_closed(chat):
    chat.turn("분석", lambda _: True)
    task = TaskHistory(chat.project_state).load().tasks[-1]
    Path(task.evidence_path).write_text("{}")
    with pytest.raises(ValueError, match="SHA_MISMATCH"):
        chat.evidence()


@pytest.mark.parametrize("size", [(79, 24), (119, 35)])
def test_chat_first_terminal_and_preserved_menus(size):
    terminal = Terminal(["q"], size)
    ui = DashboardConsole(terminal)
    assert ui.screen.title == "Chat Conversation"
    assert ui.run() == 0
    assert "AAH Chat" in json.dumps(ui.screen.body)
    assert len(ui.frame.rows) == size[1]


def test_mutated_review_is_not_authorized(chat):
    def mutate(review):
        review["steps"][0]["tool"] = "generate_docker_artifacts"
        return True

    with pytest.raises(ValueError, match="REVIEW_CHANGED"):
        chat.turn("분석", mutate)
    assert not TaskHistory(chat.project_state).load().tasks


def test_yes_prompt_supplies_exact_existing_backend_sha_without_typing_it():
    digest = "a" * 64
    ui = DashboardConsole(Terminal(["Y", "E", "S", "ENTER"]))
    ui.show({"review_sha256": digest, "execution": "NOT_APPROVED"})
    assert ui.prompt("approve " + digest) == "approve " + digest
    assert any(digest in line for line in ui.frame.plain())


def test_presentation_cannot_grant_review():
    ui = DashboardConsole(Terminal(["Y", "E", "S", "ENTER"]), presentation=True)
    with pytest.raises(ValueError, match="PRESENTATION_APPROVAL"):
        ui.prompt("approve " + "a" * 64)


def test_map_intent_calls_registered_inspection_without_fake_world(chat):
    response = chat.turn("Gazebo 맵 확인해줘", lambda _: True)
    assert response["status"] == "BLOCKED"
    assert response["tools"][0]["tool"] == "inspect_gazebo_world"
    assert response["tools"][0]["runtime_ready"] is False


def test_expired_local_review_fails_before_any_tool(chat, monkeypatch):
    from datetime import timedelta

    import adaptive_agent_harness.llm.project_chat as module

    real = module.datetime

    class Clock(real):
        offset = 0

        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(seconds=cls.offset)

    monkeypatch.setattr(module, "datetime", Clock)

    def confirm(_):
        Clock.offset = 3600
        return True

    with pytest.raises(ValueError, match="REVIEW_EXPIRED"):
        chat.turn("분析 analysis", confirm)
    assert all(t.status == "FAILED" for t in TaskHistory(chat.project_state).load().tasks)


def test_tool_timeout_is_failed_and_timer_restored(chat, monkeypatch):
    import signal

    def expired(*_):
        raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")

    monkeypatch.setattr("adaptive_agent_harness.llm.project_chat.CoreTools.execute", expired)
    previous = signal.getsignal(signal.SIGALRM)
    with pytest.raises(TimeoutError, match="TOOL_TIMEOUT"):
        chat.turn("Agent 분석", lambda _: True)
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
    assert signal.getsignal(signal.SIGALRM) == previous
    assert all(t.status == "FAILED" for t in TaskHistory(chat.project_state).load().tasks)


def test_chat_form_detects_source_and_runs_offline_plan(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "AI_DRONE_TEAM_HANDOFF_V2/01_SOURCE/project"
    source.mkdir(parents=True)
    (source / "main.py").write_text('raise RuntimeError("DO_NOT_EXECUTE")')
    state = create_project(repo, repo / "artifacts/ui-chat", "local drone fixture")
    monkeypatch.chdir(repo)
    keys = ["ENTER", *"Agent 분석해줘", "ENTER", *"YES", "ENTER"]
    ui = DashboardConsole(Terminal(keys), state)
    ui.chat_turn()
    chat = ProjectChat(state)
    assert chat.load().source_root == str(source)
    assert chat.load().turns[0]["assistant"]["status"] == "STATIC_COMPLETE"
    assert len(TaskHistory(state).load().tasks) == 4
    assert ui.screen.title == "Chat Conversation"


def test_legacy_management_cli_rejects_chat_db_without_mutation(chat, capsys):
    import hashlib

    from adaptive_agent_harness import cli

    before = hashlib.sha256(chat.path.read_bytes()).hexdigest()
    assert cli.main(["audit", "list", "--db", str(chat.path)]) == 2
    output = capsys.readouterr()
    assert "TUI_TASK_DATABASE_REQUIRES_TUI_PROJECT_QUERY" in output.out + output.err
    args = cli._parser().parse_args(["audit", "list", "--db", str(chat.path)])
    with pytest.raises(cli.CLIArgumentError, match="TUI_TASK_DATABASE_REQUIRES_TUI_PROJECT_QUERY"):
        cli._query(args)
    assert hashlib.sha256(chat.path.read_bytes()).hexdigest() == before


def test_prepare_intent_displays_generic_backend_readiness_and_never_runs(chat):
    response = chat.turn(
        "현재 Agent를 분석하고 하드웨어에 맞게 Harness를 생성한 다음 실행 준비해줘.", lambda _: True
    )
    row = next(t for t in response["tools"] if t["tool"] == "inspect_dependencies")
    assessment = row["adaptation"]
    assert assessment["automation"] == "AAH_AUTOMATED"
    assert "PortingManager.reconcile_environment" in assessment["backend_calls"]
    assert assessment["execution_readiness"] == "BLOCKED" and not assessment["execution_authority"]
    assert "EXACT_RUNTIME_APPROVAL_REQUIRED" in assessment["blocker_codes"]
    assert response["status"] == "BLOCKED"
