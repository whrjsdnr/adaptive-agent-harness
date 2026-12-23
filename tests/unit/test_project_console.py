"""Actual static Backend integration; no Agent, Docker, QEMU, network or installer."""

import json
from pathlib import Path

import pytest
from tests.unit import test_integrated_platform as integration_tests
from tests.unit import test_user_incubation as existing

from adaptive_agent_harness import cli
from adaptive_agent_harness.contracts.tui import UITaskState
from adaptive_agent_harness.orchestration import user_incubation as workflow
from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory, task_progress
from adaptive_agent_harness.project_console import ProjectConsole, approve_platform, terminal_text
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


@pytest.fixture
def project(container_inputs, tmp_path):
    return existing.project.__wrapped__(container_inputs, tmp_path)


def console(path, answers=()):
    values = iter(answers)
    output = []
    return ProjectConsole(path, ask=lambda _: next(values), write=output.append), output


def test_entrypoint_tty_and_noninteractive_preservation(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert cli.main(["tui"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "TUI_REQUIRES_INTERACTIVE_TERMINAL"
    assert cli.main(["tui", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["menus"]) == 9
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.unified_main", lambda argv: 17)
    assert cli.main([]) == 17
    assert cli.main(["tui"]) == 17
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.main", lambda argv: 19)
    assert cli.main(["chat"]) == 19


def test_menu_project_creation_selection_and_exit(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    answers = iter(["1", "1", str(root), "드론 프로젝트", "0"])
    ui = ProjectConsole(ask=lambda _: next(answers), write=lambda _: None)
    assert ui.run() == 0
    assert workflow.load_project(ui.state_path).objective == "드론 프로젝트"
    before = ui.state_path.read_bytes()
    restored, _ = console(ui.state_path, ["0"])
    assert restored.run() == 0
    assert ui.state_path.read_bytes() == before
    assert not (ui.state_path.parent / "tui-tasks.sqlite").exists()


def test_agent_form_autodetection_dispatch_and_evidence(project):
    path, request, _, _ = project
    source = Path(request.source_root)
    original = (source / "app.py").read_bytes()
    ui, _ = console(path, [str(source), "", "", "", request.image.reference, "0"])
    ui.onboarding("agent", "register")
    state = workflow.load_project(path)
    assert state.agent.entrypoint == "app.py"
    assert (source / "app.py").read_bytes() == original
    tasks = TaskHistory(path).load()
    assert tasks.tasks[-1].status == "COMPLETED"
    assert tasks.tasks[-1].evidence_sha256


def test_hardware_form_uses_declarations_not_host_claims(project):
    path, _, _, _ = project
    ui, _ = console(path, ["drone", "aarch64", "4", "8", "Linux", "0"])
    ui.onboarding("hardware", "register")
    hardware = workflow.load_project(path).hardware
    assert hardware.target.hardware.platform.architecture.value == "aarch64"
    assert hardware.actual_device_verified is False


def test_harness_ui_generates_real_static_package(project, monkeypatch):
    path, request, hardware, host = project
    workflow.register_agent(path, request)
    workflow.register_hardware(path, hardware)
    monkeypatch.setattr(workflow, "local_profile", lambda: host)
    ui, _ = console(path, ["2", "1024", "0"])
    ui.onboarding("harness", "generate")
    state = workflow.load_project(path)
    assert Path(state.harness.package_directory, "Dockerfile").is_file()
    assert state.execution_authority is False
    assert workflow.project_view(state, "/harness")["data"]["resources_enforced"] is False


def test_task_expansion_and_unknown_running_on_restore(project):
    path, _, _, _ = project
    history = TaskHistory(path)
    assert not history.path.exists()
    assert history.load().tasks == ()
    assert not history.path.exists()
    parent = history.start("workflow", expanding=True)
    first = history.start("analysis", parent=parent)
    history.finish(first, {"static": True})
    assert task_progress(history.load())[0]["percent"] is None
    second = history.start("generated child", parent=parent)
    rows = task_progress(TaskHistory(path).load())
    assert rows[0]["progress"] == "INDETERMINATE"
    assert rows[-1]["current_liveness"] == "UNKNOWN"
    assert rows[-1]["recorded_status"] == "RUNNING"
    history.finish(second, error="ValueError")
    history.finish(parent, error="ValueError")
    assert task_progress(history.load())[0]["percent"] == 50
    with pytest.raises(ValueError):
        history.finish(second, {})
    with SQLiteHarnessStateStore(history.path, read_only=True) as store:
        assert isinstance(store.load(), UITaskState)


def test_backend_failure_checkpoint_and_explicit_recovery_child(project):
    path, _, _, _ = project
    ui, _ = console(path)
    with pytest.raises(ValueError, match="MISSING_INPUT"):
        ui.perform("failure", lambda: (_ for _ in ()).throw(ValueError("MISSING_INPUT")))
    history = TaskHistory(path)
    assert history.load().tasks[-1].status == "FAILED"
    assert history.load().tasks[-1].error_code == "MISSING_INPUT"
    parent = history.start("manual recovery", expanding=True)
    ui.perform("repair", lambda: {"repaired": True}, parent=parent)
    history.finish(parent, {"manual": True})
    assert history.load().tasks[0].status == "FAILED"


def test_evidence_mutation_is_rejected(project):
    path, _, _, _ = project
    ui, _ = console(path, ["2"])
    ui.perform("static", lambda: {"value": 7})
    task = TaskHistory(path).load().tasks[-1]
    Path(task.evidence_path).write_text("{}")
    with pytest.raises(ValueError, match="UI_EVIDENCE_CHANGED"):
        ui.evidence()


def test_terminal_control_sequences_never_render_as_controls():
    rendered = terminal_text({"name": "\x1b[2J\u009b31m\u202e"})
    assert "\x1b" not in rendered
    assert "\u009b" not in rendered
    assert "\u202e" not in rendered


def test_menus_require_project_without_creating_anything(tmp_path):
    ui = ProjectConsole(ask=lambda _: "1", write=lambda _: None)
    with pytest.raises(ValueError, match="PROJECT_SELECTION_REQUIRED"):
        ui.monitor()
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def execution_request(container_inputs, tmp_path):
    yield from integration_tests.integrated.__wrapped__(container_inputs, tmp_path)


def test_approval_denial_never_calls_backend(execution_request, tmp_path, monkeypatch):
    _, request, _, _, _ = execution_request
    path = tmp_path / "request.json"
    path.write_text(request.model_dump_json())
    monkeypatch.setattr(
        "adaptive_agent_harness.project_console.cli_result",
        lambda *a, **k: pytest.fail("denied request dispatched"),
    )
    shown = []
    result = approve_platform(path, tmp_path / "db", ask=lambda _: "", show=shown.append)
    assert result == {"status": "DENIED", "executed": False}
    assert shown[0]["review"]["runtime_approval"]


def test_exact_approval_calls_original_api_route_only(execution_request, tmp_path, monkeypatch):
    import hashlib

    _, request, _, _, _ = execution_request
    path = tmp_path / "request.json"
    path.write_text(request.model_dump_json())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    calls = []
    monkeypatch.setattr(
        "adaptive_agent_harness.project_console.cli_result",
        lambda args, **kw: calls.append(args) or {"scope": "DISPATCH_SPY_NOT_RUNTIME"},
    )
    approve_platform(path, tmp_path / "db", ask=lambda _: "approve " + digest, show=lambda _: None)
    assert len(calls) == 1
    assert calls[0][:2] == ["platform", "run"]
    assert calls[0][calls[0].index("--approved-sha256") + 1] == digest
    assert "--execute-approved" in calls[0]


def test_changed_review_during_confirmation_is_rejected(execution_request, tmp_path, monkeypatch):
    import hashlib

    _, request, _, _, _ = execution_request
    path = tmp_path / "request.json"
    path.write_text(request.model_dump_json())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    def changed(_):
        path.write_text(path.read_text() + "\n")
        return "approve " + digest

    monkeypatch.setattr(
        "adaptive_agent_harness.project_console.cli_result",
        lambda *a, **k: pytest.fail("changed review dispatched"),
    )
    with pytest.raises(ValueError, match="APPROVAL_REVIEW_CHANGED"):
        approve_platform(path, tmp_path / "db", ask=changed, show=lambda _: None)


def test_approval_target_mismatch_and_expiry_block_before_prompt(execution_request, tmp_path):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    _, request, _, _, _ = execution_request
    path = tmp_path / "request.json"
    path.write_text(request.model_dump_json())

    def never(_):
        pytest.fail("invalid request asked for approval")

    with pytest.raises(ValueError, match="UI_EXECUTION_PROJECT_HARNESS_MISMATCH"):
        approve_platform(path, tmp_path / "db", ask=never, show=never, harness_id=uuid4())
    data = json.loads(path.read_text())
    data["runtime_approval"]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        approve_platform(path, tmp_path / "db", ask=never, show=never)


def test_terminal_paths_remain_visible_for_local_review():
    assert "/home/operator/project/work" in terminal_text({"mount": "/home/operator/project/work"})


def test_arm64_unknown_target_is_deferred(project):
    path, _, _, _ = project
    with pytest.raises(ValueError, match="ARM64_DEFERRED"):
        ProjectConsole.require_x86(workflow.load_project(path))


def test_automatic_static_workflow_has_real_children_and_no_live(project, monkeypatch):
    path, request, hardware, host = project
    workflow.register_agent(path, request)
    workflow.register_hardware(path, hardware)
    monkeypatch.setattr(workflow, "local_profile", lambda: host)
    ui, _ = console(path, ["2", "1024", "0"])
    ui.automatic()
    state = workflow.load_project(path)
    assert state.harness is not None and state.porting_manifest_path
    plan = workflow.load_adaptation_plan(state)
    assert set(plan.dimensions) == {
        "CORE_FIT",
        "DATA_FIT",
        "ABI_FIT",
        "RESOURCE_FIT",
        "RUNTIME_FIT",
        "PORTABILITY_FIT",
    }
    assert plan.dimensions["ABI_FIT"].verdict == "UNKNOWN"
    assert not state.execution_authority
    tasks = TaskHistory(path).load()
    assert len(tasks.tasks) == 4
    assert all(t.parent_task_id == tasks.tasks[0].task_id for t in tasks.tasks[1:])
    assert task_progress(tasks)[0]["percent"] == 100


def test_noninteractive_project_query_is_readonly(project, capsys):
    path, _, _, _ = project
    history = TaskHistory(path)
    task = history.start("interrupted")
    before = history.path.read_bytes()
    assert cli.main(["tui", "--state", str(path), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["read_only"] is True
    assert result["tasks"][0]["task_id"] == str(task)
    assert result["tasks"][0]["current_liveness"] == "UNKNOWN"
    assert history.path.read_bytes() == before
    assert cli.main(["status", "--db", str(history.path), "--json"]) == 2
    assert "TUI_TASK_DATABASE_REQUIRES_TUI_PROJECT_QUERY" in capsys.readouterr().err


def test_ui_required_data_mismatch_blocks_generator(project, monkeypatch):
    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.contracts.sensors import DroneDataProfile, SensorRequirement

    path, request, hardware, host = project
    workflow.register_agent(path, request)
    state = workflow.register_hardware(path, hardware)
    state = state.model_copy(
        update={
            "sensor_requirements": (SensorRequirement(name="camera", kind="IMAGE"),),
            "data_profile": DroneDataProfile(inventory_complete=known(True, "fixture")),
        }
    )
    with SQLiteHarnessStateStore(path) as store:
        store.save(state, operation="CHECKPOINT")
    workflow.prepare_adaptation(path)
    monkeypatch.setattr(workflow, "local_profile", lambda: host)
    ui, _ = console(path, ["2", "1024", "0"])
    with pytest.raises(ValueError, match="EDGE_COMPATIBILITY_HARNESS_BLOCKED"):
        ui.onboarding("harness", "generate")
    assert workflow.load_project(path).harness is None
    assert TaskHistory(path).load().tasks[-1].status == "FAILED"


def test_progress_denominator_changes_and_parent_cannot_finish_early(project):
    history = TaskHistory(project[0])
    parent = history.start("known stages")
    first = history.start("one", parent=parent)
    history.finish(first, {})
    assert task_progress(history.load())[0]["percent"] == 100
    second = history.start("derived task", parent=parent)
    assert task_progress(history.load())[0]["percent"] == 50
    with pytest.raises(ValueError, match="UI_TASK_CHILDREN_NOT_COMPLETE"):
        history.finish(parent, {})
    history.finish(second, {})
    history.finish(parent, {})


def test_sensor_forms_share_backend_parser(project):
    path, request, hardware, _ = project
    workflow.register_agent(path, request)
    workflow.register_hardware(path, hardware)
    ui, _ = console(path, ["camera", "IMAGE", "0"])
    ui.sensor_form("require")
    state = workflow.load_project(path)
    assert state.sensor_requirements[0].name == "camera"


def test_analysis_without_runtime_image_preserves_source(project):
    path, request, _, _ = project
    source = Path(request.source_root)
    before = (source / "app.py").read_bytes()
    ui, _ = console(path, ["5", str(source)])
    ui.menu(2)
    assert workflow.load_project(path).agent is None
    assert (source / "app.py").read_bytes() == before
    task = TaskHistory(path).load().tasks[-1]
    result = json.loads(Path(task.evidence_path).read_bytes())["result"]
    assert result["requirement_analysis"]["agent_source_sha256"]
