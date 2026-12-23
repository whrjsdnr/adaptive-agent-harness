"""Guided local preparation with real static Core, no provider or process execution."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from tests.unit.test_conversational_workflow import context as context_fixture
from tests.unit.test_interactive_harness import approve

from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.llm import LLMConfiguration
from adaptive_agent_harness.contracts.preparation import PreparationAnswer
from adaptive_agent_harness.llm.preparation import PreparationAssistant
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools


@pytest.fixture
def guided(container_inputs, tmp_path, monkeypatch):
    tools = context_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)
    session = Session(
        tools.output / "guided.sqlite", tools, LLMConfiguration(provider="ollama", model="fixture")
    )
    assistant = PreparationAssistant(tools, session)
    assistant.start()
    yield assistant
    session.close()


def answer(a, value, origin="HUMAN"):
    return a.answer(PreparationAnswer(field_id=a.question().field_id, value=value, origin=origin))


def fill(a):
    for value in [
        "app.py",
        "python@sha256:" + "c" * 64,
        "3.12.14",
        "CPU 1코어, RAM 128MiB",
        "없음",
        "none",
        "none",
        "none",
        "none",
        "yes",
    ]:
        answer(a, value)


def test_guided_to_artifacts(guided):
    fill(guided)
    review = guided.review()
    assert guided.state.status == "READY_FOR_REVIEW"
    prep = guided.confirm(review, approve(review, IntegrationAction.TOOL))
    assert guided.state.status == "MATERIALIZED"
    tools = CoreTools(guided.tools.project, guided.tools.output, preparation=prep)
    preview = tools.review("plan_container", {})
    assert "Dockerfile" in preview["files"] and preview["diff"]
    write = tools.review("generate_docker_artifacts", {})
    result = tools.execute(write, approve(write, IntegrationAction.PACKAGE))
    assert result.status == "GENERATED" and not result.execution_authority
    with pytest.raises(ValueError):
        guided.confirm(review, approve(review, IntegrationAction.TOOL))


def test_questions_defer_llm_and_back(guided):
    assert guided.question().field_id == "entrypoint"
    answer(guided, "보류")
    assert guided.question().field_id == "entrypoint"
    with pytest.raises(ValueError, match="HUMAN"):
        answer(guided, "app.py", "LLM")
    answer(guided, "app.py")
    assert guided.question().field_id == "image"
    guided.back()
    assert guided.question().field_id == "entrypoint"
    with pytest.raises(ValueError, match="UNKNOWN"):
        guided.review()


@pytest.mark.parametrize(
    "value", ["../app.py", "/etc/passwd", "bash -c ls", "python -c pass", "missing.py"]
)
def test_bad_entrypoint(guided, value):
    with pytest.raises(ValueError):
        answer(guided, value)
    assert not guided.state.draft.fields[0].user_confirmed


def test_symlink_and_hardlink(guided):
    path = guided.tools.project / "app.py"
    other = guided.tools.project / "other.py"
    os.link(path, other)
    with pytest.raises((ValueError, OSError)):
        answer(guided, "app.py")


def test_resource_and_credentials(guided, monkeypatch):
    with pytest.raises(ValueError):
        guided.validate_answer("resources", "CPU 999 RAM 999GB")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-sensitive-key")
    with pytest.raises(ValueError, match="SENSITIVE"):
        answer(guided, "fixture-sensitive-key")
    assert "fixture-sensitive-key" not in guided.session.state.model_dump_json()


def test_resume_and_reapprove(guided):
    fill(guided)
    review = guided.review()
    path = (
        guided.session.store.path
        if hasattr(guided.session.store, "path")
        else guided.tools.output / "guided.sqlite"
    )
    guided.session.close()
    session = Session(
        path, guided.tools, LLMConfiguration(provider="ollama", model="fixture"), resume=True
    )
    try:
        restored = PreparationAssistant(guided.tools, session)
        restored.resume()
        assert restored.state.status == "NEEDS_INPUT" and restored.state.approval_sha256 is None
        with pytest.raises(ValueError):
            restored.confirm(review, approve(review, IntegrationAction.TOOL))
    finally:
        session.close()


def test_changed_source(guided):
    (guided.tools.project / "app.py").write_text('print("changed")')
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        guided.question()
    assert guided.state.status == "CONFLICT"


def test_expired_and_cancelled(guided):
    guided.save(
        guided.state.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    )
    with pytest.raises(ValueError, match="EXPIRED"):
        guided.question()


def test_cli_without_preparation_json(guided, monkeypatch, capsys):
    from adaptive_agent_harness.cli import main

    guided.session.close()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.console_approval", approve)
    lines = iter(
        [
            "/preparation",
            "app.py",
            "python@sha256:" + "c" * 64,
            "3.12.14",
            "CPU 1코어, RAM 128MiB",
            "none",
            "none",
            "none",
            "none",
            "none",
            "yes",
            "/review",
            "/confirm",
            "/tool plan_container",
            "/quit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda *a: next(lines))
    argv = [
        "chat",
        "--project",
        str(guided.tools.project),
        "--output",
        str(guided.tools.output),
        "--session",
        "cli-guided.sqlite",
    ]
    assert main(argv) == 0
    assert "MATERIALIZED" in capsys.readouterr().out
    lines = iter(["/resume", "/review", "/confirm", "/quit"])
    assert main([*argv, "--resume"]) == 0
    assert "MATERIALIZED" in capsys.readouterr().out


def test_mock_provider_after_guided_confirmation(guided):
    from tests.unit.test_conversational_workflow import model_for

    from adaptive_agent_harness.llm.orchestrator import HARNESS_SEQUENCE, InteractiveOrchestrator

    fill(guided)
    review = guided.review()
    prep = guided.confirm(review, approve(review, IntegrationAction.TOOL))
    tools = CoreTools(guided.tools.project, guided.tools.output, preparation=prep)
    model = model_for(HARNESS_SEQUENCE)
    loop = InteractiveOrchestrator(model, tools, guided.session, approve)
    loop.turn("확인한 설정으로 Harness를 만들어줘", stream=False)
    assert list(tools.output.glob("harness-*"))


def test_review_tamper_expiry_and_back(guided):
    fill(guided)
    review = guided.review()
    forged = {**review, "execution_authority": True}
    with pytest.raises(ValueError, match="REVIEW_CHANGED"):
        guided.confirm(forged, approve(forged, IntegrationAction.TOOL))
    expired = approve(review, IntegrationAction.TOOL).model_copy(
        update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    with pytest.raises(ValueError):
        guided.confirm(review, expired)
    guided.back()
    with pytest.raises(ValueError):
        guided.confirm(review, approve(review, IntegrationAction.TOOL))


def test_hardware_change_and_symlink(guided, monkeypatch):
    monkeypatch.setattr(
        "adaptive_agent_harness.llm.preparation.hardware_fingerprint", lambda _: "0" * 64
    )
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        guided.question()
    assert guided.state.status == "CONFLICT"


def test_cancel_and_illegal_transition(guided):
    with pytest.raises(ValueError, match="TRANSITION"):
        guided.save(guided.state.model_copy(update={"status": "MATERIALIZED"}))
    guided.cancel()
    with pytest.raises(ValueError, match="INACTIVE"):
        answer(guided, "app.py")


def test_symlink_source_rejected(guided):
    path = guided.tools.project / "app.py"
    path.unlink()
    path.symlink_to(guided.tools.project / "pyproject.toml")
    with pytest.raises((ValueError, OSError)):
        answer(guided, "app.py")
    assert not guided.state.draft.fields[0].user_confirmed
