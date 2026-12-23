"""Repository CPU fixture through static Core; never import or execute Agent code."""

import shutil
from pathlib import Path

from tests.unit.test_guided_preparation import answer
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_conversational import proposal

from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.llm import LLMConfiguration
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.preparation import PreparationAssistant
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools


def test_repository_cpu_fixture_e2e(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-fixture-key-only")
    source = Path("tests/fixtures/personal_harness_agent")
    project = tmp_path / "agent"
    shutil.copytree(source, project)
    output = tmp_path / "review"
    output.mkdir(mode=0o700)
    tools = CoreTools(project, output)
    config = LLMConfiguration(provider="openai", model="gpt-5.4-mini")
    session = Session(output / "session.sqlite", tools, config)
    try:
        guided = PreparationAssistant(tools, session)
        guided.start()
        provider, wire = proposal(guided)
        for value in [
            "app.py",
            "python@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1",
            "3.12.15",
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
        prepared = CoreTools(project, output, preparation=prep)
        loop = InteractiveOrchestrator(provider, prepared, session, approve)
        preview = loop.preview_harness()
        assert not Path(preview["output"]).exists()
        loop.save_preview()
        assert (Path(preview["output"]) / "agent/app.py").is_file()
        assert len(wire.calls) == 1
        assert (project / "app.py").read_bytes() == (source / "app.py").read_bytes()
    finally:
        session.close()
    restored = Session(output / "session.sqlite", tools, config, resume=True)
    try:
        assert restored.state.tool_calls == 7
    finally:
        restored.close()


def test_cli_live_plan_with_mock_transport(tmp_path, monkeypatch, capsys):
    import json

    from tests.unit.test_capability_trial import Sequence, function
    from tests.unit.test_openai_responses import configuration, response

    from adaptive_agent_harness.cli import main
    from adaptive_agent_harness.llm.providers import RESTProvider

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-fixture-key-only")
    project = tmp_path / "agent"
    shutil.copytree(Path("tests/fixtures/personal_harness_agent"), project)
    output = tmp_path / "output"
    output.mkdir(mode=0o700)
    config = configuration().model_copy(
        update={
            "max_output_tokens": 512,
            "max_steps": 2,
            "max_daily_requests": 2,
            "max_session_tokens": 30000,
        }
    )
    config_path = output / "config.json"
    config_path.write_text(config.model_dump_json())
    proposals = {
        "proposals": [
            {"field_id": "cpu", "value": "2", "source": "LLM_PROPOSED"},
            {"field_id": "ram", "value": "2GiB", "source": "LLM_PROPOSED"},
        ]
    }
    wire = Sequence([function(), response(json.dumps(proposals))])
    provider = RESTProvider(config, transport=wire)
    # Existing chat defaults to SSE. Fixture transport supplies valid Responses events.
    original_lines = wire.lines

    def lines(url, payload, headers, c):
        for raw in original_lines(url, payload, headers, c):
            if json.loads(payload).get("stream"):
                yield (
                    b"data: "
                    + json.dumps(
                        {"type": "response.completed", "response": json.loads(raw)}
                    ).encode()
                )
            else:
                yield raw

    monkeypatch.setattr(wire, "lines", lines)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.RESTProvider", lambda c: provider)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    connects = []

    def gate(review, action):
        if action == IntegrationAction.CONNECT:
            connects.append(review)
            if len(connects) == 2:
                return None  # No submission of Tool result to LLM.
        return approve(review, action)

    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.console_approval", gate)
    inputs = iter(
        [
            "현재 하드웨어 사양을 확인해줘.",
            "/preparation",
            "/interpret 내 Agent를 분석해서 CPU 2코어, RAM 2GiB에 맞는 Harness를 설계해줘.",
            "/accept",
            "/answer app.py",
            "/answer python@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1",
            "/answer 3.12.15",
            *(["/answer none"] * 5),
            "/answer yes",
            "/review",
            "/confirm",
            "/preview",
            "/save",
            "/quit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    argv = [
        "chat",
        "--project",
        str(project),
        "--output",
        str(output),
        "--configuration",
        str(config_path),
    ]
    assert main(argv) == 0
    assert len(wire.calls) == 2
    assert list(output.glob("harness-*"))
    assert "artifact_preview" in capsys.readouterr().out
    inputs = iter(["/resume", "/questions", "/quit"])
    assert main([*argv, "--resume"]) == 0
    assert len(wire.calls) == 2
