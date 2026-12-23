"""OpenAI wire fixtures through real Core/SQLite; no network or Agent execution."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from tests.unit.test_capability_trial import Sequence, function
from tests.unit.test_guided_preparation import answer
from tests.unit.test_guided_preparation import guided as guided_fixture
from tests.unit.test_interactive_harness import approve
from tests.unit.test_openai_responses import configuration, response

from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.llm.natural_preparation import NaturalPreparationParser
from adaptive_agent_harness.llm.orchestrator import HARNESS_SEQUENCE, InteractiveOrchestrator
from adaptive_agent_harness.llm.providers import RESTProvider
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools


@pytest.fixture
def guided(container_inputs, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-fixture-key-only")
    yield from guided_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)


def materialize(guided):
    for value in [
        "app.py",
        "python@sha256:" + "c" * 64,
        "3.12.14",
        "none",
        "none",
        "none",
        "none",
        "none",
        "yes",
    ]:
        answer(guided, value)
    review = guided.review()
    prep = guided.confirm(review, approve(review, IntegrationAction.TOOL))
    return CoreTools(guided.tools.project, guided.tools.output, preparation=prep)


def proposal(guided):
    wire = Sequence(
        [
            response(
                json.dumps(
                    {
                        "proposals": [
                            {"field_id": "cpu", "value": "2", "source": "LLM_PROPOSED"},
                            {"field_id": "ram", "value": "2GiB", "source": "LLM_PROPOSED"},
                        ]
                    }
                )
            )
        ]
    )
    provider = RESTProvider(configuration(), transport=wire)
    loop = InteractiveOrchestrator(provider, guided.tools, guided.session, approve)
    parser = NaturalPreparationParser(guided, loop)
    before = guided.state.draft.model_dump_json()
    review = parser.propose("CPU 2코어, RAM 2GiB로 맞춰줘.")
    assert before == guided.state.draft.model_dump_json()
    parser.confirm(review, approve(review, IntegrationAction.TOOL))
    return provider, wire


def test_openai_wire_to_core_preview_save_resume(guided):
    _, natural = proposal(guided)
    tools = materialize(guided)
    replies = [function(name=n, call_id=f"call_{i}") for i, n in enumerate(HARNESS_SEQUENCE)]
    replies.append(response("설계 파일 저장 완료; 실행은 승인되지 않았습니다."))
    wire = Sequence(replies)
    config = configuration().model_copy(
        update={
            "max_steps": 16,
            "max_daily_requests": 16,
            "max_session_tokens": 100000,
        }
    )
    guided.session.event("OPEN", "a" * 64, configuration=config)
    grants = []

    def gate(review, action):
        grants.append(action)
        if action == IntegrationAction.PACKAGE:
            assert review["diff"] and review["files"] and not Path(review["output"]).exists()
        return approve(review, action)

    loop = InteractiveOrchestrator(
        RESTProvider(config, transport=wire), tools, guided.session, gate
    )
    loop.turn("내 Agent에 적합한 Harness를 설계하고 Dockerfile을 보여줘.", stream=False)
    assert len(wire.calls) == 8  # Every follow-up separately approved.
    assert grants.count(IntegrationAction.CONNECT) == 8
    assert grants.count(IntegrationAction.PACKAGE) == 1
    for body in wire.calls:
        for item in body["input"]:
            if item.get("type") == "function_call_output":
                summary = json.loads(item["output"])
                assert summary["execution_authority"] is False
                assert "source" not in summary and "diff" not in summary
    package = next(tools.output.glob("harness-*"))
    for name in [
        "Dockerfile",
        "compose.yaml",
        "harness.yaml",
        "harness/dependency-manifest.json",
        "harness/compatibility-report.json",
        "harness/connection-plan.json",
        "harness/runtime-specification.json",
        "harness/approval-review.json",
        "harness/test-plan.json",
    ]:
        assert (package / name).is_file()
    assert len(natural.calls) == 1
    serialized = guided.session.state.model_dump_json()
    assert "synthetic-fixture-key-only" not in serialized
    assert "내 Agent에 적합한 Harness" not in serialized
    path = tools.output / "guided.sqlite"
    guided.session.close()
    restored = Session(path, guided.tools, config, resume=True)
    try:
        assert restored.state.tool_calls == 7
        assert restored.state.preparation.status == "MATERIALIZED"
        # New orchestrator cannot treat restored metadata as a fresh storage preview.
        resumed = InteractiveOrchestrator(
            RESTProvider(config, transport=Sequence([])), tools, restored, approve
        )
        assert resumed.artifact_preview is None
    finally:
        restored.close()


@pytest.mark.parametrize("failure", ["denied", "write", "source", "hardware"])
def test_local_preview_boundary(guided, monkeypatch, failure):
    provider, wire = proposal(guided)
    tools = materialize(guided)

    def gate(review, action):
        if failure == "denied" and action == IntegrationAction.PACKAGE:
            return None
        return approve(review, action)

    loop = InteractiveOrchestrator(provider, tools, guided.session, gate)
    preview = loop.preview_harness()
    assert not Path(preview["output"]).exists()
    if failure == "source":
        (tools.project / "app.py").write_text("changed")
    elif failure == "hardware":
        tools.host = tools.host.model_copy(update={"host_id": uuid4()})
    elif failure == "write":

        def denied(*args, **kwargs):
            raise OSError("fixture disk failure")

        monkeypatch.setattr("adaptive_agent_harness.llm.tools.write_package", denied)
    with pytest.raises((ValueError, OSError)):
        loop.save_preview()
    assert len(wire.calls) == 1  # Preview/save do not call the model.
    assert not Path(preview["output"]).exists()


def test_local_preview_save_duplicate_and_followup_denial(guided):
    provider, wire = proposal(guided)
    tools = materialize(guided)
    loop = InteractiveOrchestrator(provider, tools, guided.session, approve)
    with pytest.raises(ValueError, match="PREVIEW_REQUIRED"):
        loop.save_preview()
    preview = loop.preview_harness()
    loop.save_preview()
    assert Path(preview["output"]).is_dir()
    with pytest.raises(ValueError):
        loop.save_preview()
    assert len(wire.calls) == 1


def test_openai_followup_requires_new_connect(guided):
    wire = Sequence([function()])
    seen = []

    def gate(review, action):
        if action == IntegrationAction.CONNECT:
            seen.append(action)
            if len(seen) > 1:
                return None
        return approve(review, action)

    loop = InteractiveOrchestrator(
        RESTProvider(configuration(), transport=wire), guided.tools, guided.session, gate
    )
    with pytest.raises(ValueError, match="APPROVAL_DENIED"):
        loop.turn("현재 하드웨어 사양을 확인해줘.", stream=False)
    assert len(wire.calls) == 1 and guided.session.state.tool_calls == 1


def test_cli_preview_save_without_provider_request(guided, monkeypatch, capsys):
    from adaptive_agent_harness.cli import main

    tools = guided.tools
    guided.session.close()
    preparation = tools.output / "declared-preparation.json"
    preparation.write_text(tools.preparation.model_dump_json())
    config = tools.output / "offline-config.json"
    config.write_text(
        configuration().model_copy(update={"network_enabled": False}).model_dump_json()
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.console_approval", approve)

    def forbidden(*args, **kwargs):
        raise AssertionError("No model request allowed")

    monkeypatch.setattr(RESTProvider, "complete", forbidden)
    monkeypatch.setattr(RESTProvider, "stream", forbidden)
    lines = iter(["/preview", "/save", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *args: next(lines))
    assert (
        main(
            [
                "chat",
                "--project",
                str(tools.project),
                "--output",
                str(tools.output),
                "--session",
                "cli-workflow.sqlite",
                "--preparation",
                str(preparation),
                "--configuration",
                str(config),
            ]
        )
        == 0
    )
    assert list(tools.output.glob("harness-*"))
    assert "artifact_preview" in capsys.readouterr().out


def test_fresh_hardware_change_blocks_preview_save(guided, monkeypatch):
    from adaptive_agent_harness.contracts import known

    provider, _ = proposal(guided)
    tools = materialize(guided)
    loop = InteractiveOrchestrator(provider, tools, guided.session, approve)
    review = loop.preview_harness()
    hardware = tools.host.hardware.model_copy(
        update={
            "resources": tools.host.hardware.resources.model_copy(
                update={
                    "cpu_cores": known(1, "changed fixture capacity"),
                }
            ),
        }
    )
    changed = tools.host.model_copy(update={"hardware": hardware})
    monkeypatch.setattr("adaptive_agent_harness.llm.tools.local_profile", lambda: changed)
    with pytest.raises(ValueError, match="HARDWARE_CHANGED"):
        loop.save_preview()
    assert not Path(review["output"]).exists()
