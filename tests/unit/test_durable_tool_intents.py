"""Mock dispatch only; no Agent, provider transport or actual Core Tool execution."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from tests.unit.test_interactive_harness import Model, approve

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import (
    LLMConfiguration,
    ModelResponse,
    ModelToolCall,
    ToolResult,
)
from adaptive_agent_harness.llm import intents
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.session import Session


class Tools:
    def __init__(self, root):
        self.project = root
        self.context_hash = "a" * 64
        self._source = "b" * 64

        def v(x):
            return SimpleNamespace(value=x)

        self.host = SimpleNamespace(
            hardware=SimpleNamespace(
                platform=SimpleNamespace(os=v("Linux"), architecture=v("x86_64")),
                resources=SimpleNamespace(cpu_cores=v(2), ram_bytes=v(2**31)),
                gpu_present=v(False),
            )
        )
        self.executions = 0

    def verify(self):
        pass

    def schemas(self):
        return [
            {
                "name": "inspect_hardware",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            }
        ]

    def review(self, name, arguments):
        return {"tool": name, "arguments": arguments, "side_effect": False}

    def execute(self, review, approval):
        self.executions += 1
        return ToolResult(
            tool=review["tool"], status="STATIC_VERIFIED", data={}, evidence_sha256=content_hash({})
        )

    def public_summary(self, result):
        return {}


@pytest.fixture
def setup(tmp_path):
    tmp_path.chmod(0o700)
    tools = Tools(tmp_path)
    c = LLMConfiguration(provider="openai", model="gpt-5.4-mini", tools_supported=True)
    session = Session(tmp_path / "session.sqlite", tools, c)
    response = ModelResponse(
        calls=(ModelToolCall(call_id="call_fixture", name="inspect_hardware"),),
        input_tokens=1,
        output_tokens=1,
    )
    session.event("RESPONSE", "c" * 64, result=content_hash(response.model_dump(mode="json")))
    yield tools, session, response
    session.close()


def test_restart_fresh_approval_and_mock_execution(setup):
    tools, session, response = setup
    intents.persist(session, tools, response)
    path = session.store.path
    config = session.state.configuration
    session.close()
    restored = Session(path, tools, config, resume=True)
    try:
        orchestrator = InteractiveOrchestrator(Model([], config), tools, restored, approve)
        assert intents.validate(restored, tools, "call_fixture").call_id == "call_fixture"
        orchestrator.resume_tool("call_fixture")
        assert tools.executions == 1
        assert restored.state.tool_intents[0].status == "EXECUTED"
        with pytest.raises(ValueError, match="NOT_REPLAYABLE"):
            orchestrator.resume_tool("call_fixture")
        with pytest.raises(ValueError, match="EXPLICIT_CALL_ID"):
            orchestrator.tool("inspect_hardware", {})
        assert orchestrator.provider.calls == 0
    finally:
        restored.close()


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_sha256", "d" * 64),
        ("source_sha256", "d" * 64),
        ("hardware_sha256", "d" * 64),
        ("policy_sha256", "d" * 64),
        ("provider", "groq"),
        ("model", "other"),
    ],
)
def test_changed_binding(setup, field, value):
    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)
    intents.save(session, i.model_copy(update={field: value}))
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        intents.validate(session, tools, i.call_id)


def test_sensitive_arguments_never_persisted(setup):
    tools, session, response = setup
    bad = response.model_copy(
        update={
            "calls": (
                ModelToolCall(
                    call_id="bad", name="inspect_hardware", arguments={"secret": "fixture-only"}
                ),
            )
        }
    )
    with pytest.raises(ValueError, match="ARGUMENTS"):
        intents.persist(session, tools, bad)
    assert not session.state.tool_intents
    assert b"fixture-only" not in session.store.path.read_bytes()


def test_commit_failure_prevents_approval(setup, monkeypatch):
    tools, session, response = setup

    def fail(*args, **kwargs):
        raise OSError("fixture disk failure")

    monkeypatch.setattr(session.store, "save", fail)
    with pytest.raises(OSError):
        intents.persist(session, tools, response)
    assert session.failed and not session.state.tool_intents and tools.executions == 0


def test_denied_and_expired(setup):
    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)
    orchestrator = InteractiveOrchestrator(
        Model([], session.state.configuration), tools, session, lambda *a: None
    )
    with pytest.raises(ValueError, match="DENIED"):
        orchestrator.resume_tool(i.call_id)
    assert session.state.tool_intents[0].status == "DENIED"
    # Synthetic elapsed expiry, never changes a historical receipt.
    old = datetime.now(UTC) - timedelta(hours=1)
    intents.save(
        session, i.model_copy(update={"created_at": old, "expires_at": old + timedelta(seconds=1)})
    )
    with pytest.raises(ValueError, match="EXPIRED"):
        intents.validate(session, tools, i.call_id)
    assert session.state.tool_intents[0].status == "EXPIRED"


def test_crash_reservation_unknown_no_replay(setup, monkeypatch):
    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)

    def crash(*a):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(tools, "execute", crash)
    orchestrator = InteractiveOrchestrator(
        Model([], session.state.configuration), tools, session, approve
    )
    with pytest.raises(RuntimeError):
        orchestrator.resume_tool(i.call_id)
    assert session.state.tool_intents[0].status == "UNKNOWN"
    with pytest.raises(ValueError, match="NOT_REPLAYABLE"):
        orchestrator.resume_tool(i.call_id)


def test_call_id_audit_and_duplicate(setup):
    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)
    with pytest.raises(ValueError, match="DUPLICATE_CALL_ID"):
        intents.persist(session, tools, response)
    with pytest.raises(ValueError, match="CALL_ID_MISSING"):
        intents.validate(session, tools, "other")
    changed = i.model_copy(update={"schema_sha256": "d" * 64})
    session.commit(session.state.model_copy(update={"tool_intents": (changed,)}))
    with pytest.raises(ValueError, match="AUDIT_MISMATCH"):
        intents.validate(session, tools, i.call_id)


def test_model_response_persisted_before_approval_ui(setup):
    tools, session, response = setup
    model = Model([response], session.state.configuration)

    def inspect(review, action):
        from adaptive_agent_harness.contracts.integration import IntegrationAction

        if action == IntegrationAction.CONNECT:
            return approve(review, action)
        assert session.store.load().tool_intents[0].call_id == "call_fixture"
        return None

    orchestrator = InteractiveOrchestrator(model, tools, session, inspect)
    with pytest.raises(ValueError, match="DENIED"):
        orchestrator.turn("synthetic", stream=False)
    assert tools.executions == 0


def test_argument_hash_and_session_binding(setup):
    from uuid import uuid4

    from pydantic import ValidationError

    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)
    with pytest.raises(ValidationError, match="DURABLE_ARGUMENTS_REJECTED"):
        type(i).model_validate_json(
            i.model_copy(update={"arguments_sha256": "d" * 64}).model_dump_json()
        )
    intents.save(session, i.model_copy(update={"session_id": uuid4()}))
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        intents.validate(session, tools, i.call_id)


def test_reserved_snapshot_stays_unknown_after_restart(setup):
    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)
    intents.save(session, i.model_copy(update={"status": "UNKNOWN", "reserved": True}))
    path, config = session.store.path, session.state.configuration
    session.close()
    restored = Session(path, tools, config, resume=True)
    try:
        with pytest.raises(ValueError, match="NOT_REPLAYABLE"):
            intents.validate(restored, tools, i.call_id)
        assert restored.state.tool_intents[0].status == "UNKNOWN"
        assert tools.executions == 0
    finally:
        restored.close()


def test_duplicate_approval_not_reused(setup):
    tools, session, response = setup
    (i,) = intents.persist(session, tools, response)
    from adaptive_agent_harness.contracts.integration import IntegrationAction

    approval = approve(
        {**tools.review(i.tool_name, {}), "durable_intent_sha256": intents.approval_binding(i)},
        IntegrationAction.TOOL,
    )
    session.event("TOOL_INTENT", "f" * 64, approval_reference=approval.approval_id)
    orchestrator = InteractiveOrchestrator(
        Model([], session.state.configuration), tools, session, lambda *a: approval
    )
    with pytest.raises(ValueError, match="APPROVAL_REUSED"):
        orchestrator.resume_tool(i.call_id)
    assert tools.executions == 0
