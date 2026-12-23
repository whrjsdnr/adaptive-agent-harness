"""Scripted provider drives real static Core/Builder and SQLite, never Docker/API."""

import json
from pathlib import Path

import pytest
from tests.unit.test_interactive_harness import Model, approve
from tests.unit.test_interactive_harness import context as context_fixture

from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.llm import LLMConfiguration, ModelResponse, ModelToolCall
from adaptive_agent_harness.llm.orchestrator import HARNESS_SEQUENCE, InteractiveOrchestrator
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools


@pytest.fixture
def context(container_inputs, tmp_path, monkeypatch):
    return context_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)


def model_for(names):
    return Model(
        [
            ModelResponse(
                calls=tuple(
                    ModelToolCall(call_id=str(i), name=n, arguments={}) for i, n in enumerate(names)
                ),
                input_tokens=30,
                output_tokens=50,
            ),
            ModelResponse(
                text="SIMULATED provider; static package only, execution not approved",
                input_tokens=40,
                output_tokens=20,
            ),
        ],
        LLMConfiguration(
            provider="ollama", model="scripted", tools_supported=True, max_session_tokens=100000
        ),
    )


def test_natural_language_to_reviewed_package_and_resume(context):
    model = model_for(HARNESS_SEQUENCE)
    reviews, events = [], []

    def approval(review, action):
        reviews.append(review)
        if review.get("side_effect"):
            assert not Path(review["output"]).exists()
            assert "diff" in review and "runtime_review" in review
        return approve(review, action)

    path = context.output / "conversation.sqlite"
    with_session = Session(path, context, model.configuration)
    loop = InteractiveOrchestrator(model, context, with_session, approval, emit=events.append)
    loop.turn(
        "내 Agent 코드를 분석하고 현재 컴퓨터에 맞는 Harness와 Dockerfile을 만들어줘", stream=False
    )
    assert [e["name"] for e in events if e["type"] == "tool_start"] == list(HARNESS_SEQUENCE)
    package = next(context.output.glob("harness-*"))
    assert {"Dockerfile", "compose.yaml", "harness.yaml"} <= {p.name for p in package.iterdir()}
    assert (package / "harness/dependency-manifest.json").is_file()
    assert (package / "harness/approval-review.json").is_file()
    assert (
        json.loads((package / "harness/approval-review.json").read_text())["execution_authority"]
        is False
    )
    assert len([e for e in with_session.state.reports.audit if e.kind == "TOOL_RESULT"]) == 7
    with_session.close()
    recovered = Session(path, context, model.configuration, resume=True)
    assert recovered.state.tool_calls == 7
    recovered.close()


def test_order_rejects_write_before_analysis(context):
    model = model_for(["generate_docker_artifacts"])
    session = Session(context.output / "order.sqlite", context, model.configuration)
    try:
        with pytest.raises(ValueError, match="ORDER_REQUIRED"):
            InteractiveOrchestrator(model, context, session, approve).turn(
                "write now", stream=False
            )
        assert not list(context.output.glob("harness-*"))
    finally:
        session.close()


def test_missing_preparation_remains_blocked(context):
    bare = CoreTools(context.project, context.output)
    proposal = bare.preparation_proposal()
    assert proposal["status"] == "BLOCKED"
    assert "image_digest" in proposal["human_confirmation_required"]
    assert "source_files" in proposal["suggestions"]
    assert "argv" not in proposal["suggestions"]
    model = model_for(HARNESS_SEQUENCE)
    session = Session(bare.output / "unknown.sqlite", bare, model.configuration)
    try:
        with pytest.raises(ValueError, match="TOOL_BLOCKED"):
            InteractiveOrchestrator(model, bare, session, approve).turn("build", stream=False)
        assert not list(bare.output.glob("harness-*"))
    finally:
        session.close()


def test_changed_preparation_invalidates_preview(context):
    preview = context.review("plan_container", {})
    context.preparation = None
    with pytest.raises(ValueError, match="PLANNING_CONTEXT_CHANGED"):
        context.execute(
            preview,
            approve(
                preview,
                IntegrationAction.TOOL,
            ),
        )


def test_result_hash_tampering_stops_workflow(context, monkeypatch):
    original = context.execute

    def tampered(review, approval):
        return original(review, approval).model_copy(update={"evidence_sha256": "0" * 64})

    monkeypatch.setattr(context, "execute", tampered)
    model = model_for(HARNESS_SEQUENCE)
    session = Session(context.output / "tamper.sqlite", context, model.configuration)
    try:
        with pytest.raises(ValueError, match="RESULT_MISMATCH"):
            InteractiveOrchestrator(model, context, session, approve).turn("build", stream=False)
        assert session.state.tool_calls == 1
    finally:
        session.close()


def test_package_denial_keeps_preview_only(context):
    model = model_for(HARNESS_SEQUENCE)

    def deny_write(review, action):
        return None if action == IntegrationAction.PACKAGE else approve(review, action)

    session = Session(context.output / "denied.sqlite", context, model.configuration)
    try:
        with pytest.raises(ValueError, match="APPROVAL_DENIED"):
            InteractiveOrchestrator(model, context, session, deny_write).turn("build", stream=False)
        assert not list(context.output.glob("harness-*"))
        # Durable Intent denial is persisted between DENIED and the final ERROR.
        assert any(row.kind == "DENIED" for row in session.state.reports.audit)
        denied = next(
            i for i in session.state.tool_intents if i.tool_name == "generate_docker_artifacts"
        )
        assert denied.status == "DENIED" and not denied.reserved
        assert not any(
            row.kind == "TOOL_RESULT" and row.tool_name == "generate_docker_artifacts"
            for row in session.state.reports.audit
        )
    finally:
        session.close()
