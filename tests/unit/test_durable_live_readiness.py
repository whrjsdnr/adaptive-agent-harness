"""Single-request CLI fixture, real SQLite, forbidden Core dispatch and no live transport."""

import json
from pathlib import Path

import pytest
from tests.unit.test_capability_trial import Sequence, function
from tests.unit.test_interactive_harness import approve
from tests.unit.test_openai_responses import configuration

from adaptive_agent_harness.cli import main
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.llm import intents
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.providers import RESTProvider
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def test_source_cli_single_response_pending_then_restart_review_only(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-fixture-only")
    output = tmp_path / "session"
    output.mkdir(mode=0o700)
    config = configuration().model_copy(update={"max_steps": 1, "max_daily_requests": 1})
    config_path = tmp_path / "configuration.json"
    config_path.write_text(config.model_dump_json())
    wire = Sequence([function()])
    original_lines = wire.lines

    def lines(url, payload, headers, c):
        for raw in original_lines(url, payload, headers, c):
            yield (
                b"data: "
                + json.dumps({"type": "response.completed", "response": json.loads(raw)}).encode()
            )

    monkeypatch.setattr(wire, "lines", lines)
    provider = RESTProvider(config, transport=wire)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.RESTProvider", lambda c: provider)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def no_dispatch(*args, **kwargs):
        raise AssertionError("Core Tool dispatch forbidden in readiness test")

    monkeypatch.setattr(CoreTools, "execute", no_dispatch)
    grants, events = [], []

    def gate(review, action):
        grants.append((review, action))
        if action != IntegrationAction.CONNECT:
            assert review.get("operation") == "OPEN_INTERACTIVE_SESSION"
        return approve(review, action)

    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.console_approval", gate)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.emit", events.append)
    inputs = iter(["현재 하드웨어 사양을 확인해줘.", "/intents", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    argv = [
        "chat",
        "--project",
        str(Path("tests/fixtures/personal_harness_agent").absolute()),
        "--output",
        str(output),
        "--configuration",
        str(config_path),
        "--review-tools-only",
        "--tool-scope",
        "inspect_hardware",
    ]
    assert main(argv) == 0
    database = output / "interactive.sqlite"
    with SQLiteHarnessStateStore(database, read_only=True) as store:
        first = store.load()
    (intent,) = first.tool_intents
    assert intent.call_id == "call_fixture" and intent.status == "PENDING" and not intent.reserved
    assert intent.arguments_sha256 == content_hash({})
    assert first.requests == 1 and first.tool_calls == 0
    assert not any(e.kind in ("TOOL_INTENT", "TOOL_RESULT", "DENIED") for e in first.reports.audit)
    assert len(wire.calls) == 1
    assert [t["name"] for t in wire.calls[0]["tools"]] == ["inspect_hardware"]
    review_events = [e for e in events if e["type"] == "pending_tool_review"]
    assert len(review_events) == 1 and not review_events[0]["execution_authorized"]

    inputs = iter(["/intents", "/resume-tool call_fixture", "/quit"])
    assert main([*argv, "--resume"]) == 0
    with SQLiteHarnessStateStore(database, read_only=True) as store:
        restored = store.load()
    assert restored.session_id == first.session_id
    assert restored.tool_intents == first.tool_intents
    assert restored.tool_calls == 0 and restored.requests == 1
    assert len(wire.calls) == 1
    assert len([a for r, a in grants if a == IntegrationAction.CONNECT]) == 1
    assert len([a for r, a in grants if a == IntegrationAction.SESSION_OPEN]) == 2
    assert not any(a == IntegrationAction.TOOL for r, a in grants)
    assert len([e for e in events if e["type"] == "pending_tool_review"]) == 2
    assert all(
        r.get("operation") == "OPEN_INTERACTIVE_SESSION"
        for r, a in grants
        if a == IntegrationAction.SESSION_OPEN
    )
    assert not list(output.glob("harness-*"))


def test_review_mode_never_requests_tool_approval_or_reservation(tmp_path):
    from tests.unit.test_durable_tool_intents import Tools
    from tests.unit.test_interactive_harness import Model

    tmp_path.chmod(0o700)
    tools = Tools(tmp_path)
    c = configuration()
    with_session = Session(tmp_path / "state-fixture.sqlite", tools, c)
    try:
        from adaptive_agent_harness.contracts.llm import ModelResponse, ModelToolCall

        response = ModelResponse(
            calls=(ModelToolCall(call_id="call_fixture", name="inspect_hardware"),)
        )
        with_session.event(
            "RESPONSE", "a" * 64, result=content_hash(response.model_dump(mode="json"))
        )
        (i,) = intents.persist(with_session, tools, response)

        def no_grant(*args):
            raise AssertionError("Tool approval callback must not run")

        loop = InteractiveOrchestrator(
            Model([], c),
            tools,
            with_session,
            no_grant,
            review_tools_only=True,
            tool_scope=("inspect_hardware",),
        )
        review = loop.resume_tool(i.call_id)
        assert review["durable_intent_sha256"] == intents.approval_binding(i)
        assert with_session.state.tool_intents[0].status == "PENDING"
        assert tools.executions == 0
        with pytest.raises(ValueError, match="OUTSIDE_SCOPE"):
            loop.tool("analyze_agent", {})
    finally:
        with_session.close()


def test_completed_intent_does_not_authorize_or_block_fresh_context_review(tmp_path):
    from tests.unit.test_durable_tool_intents import Tools
    from tests.unit.test_interactive_harness import Model

    from adaptive_agent_harness.contracts.llm import ModelResponse, ModelToolCall

    tmp_path.chmod(0o700)
    tools = Tools(tmp_path)
    c = configuration()
    session = Session(tmp_path / "session.sqlite", tools, c)
    try:
        response = ModelResponse(
            calls=(ModelToolCall(call_id="call_old", name="inspect_hardware"),)
        )
        session.event("RESPONSE", "a" * 64, result=content_hash(response.model_dump(mode="json")))
        (old,) = intents.persist(session, tools, response)
        intents.save(session, old.model_copy(update={"status": "EXECUTED", "reserved": True}))
        tools.context_hash = "d" * 64
        approvals = []

        def deny(review, action):
            approvals.append((review, action))
            return None

        loop = InteractiveOrchestrator(Model([], c), tools, session, deny)
        # Old Intent still cannot be replayed. New local-context review needs a fresh approval.
        with pytest.raises(ValueError, match="NOT_REPLAYABLE"):
            loop.resume_tool(old.call_id)
        with pytest.raises(ValueError, match="APPROVAL_DENIED"):
            loop.tool("inspect_hardware", {})
        assert len(approvals) == 1 and tools.executions == 0
        assert session.state.tool_intents[0].status == "EXECUTED"
    finally:
        session.close()
