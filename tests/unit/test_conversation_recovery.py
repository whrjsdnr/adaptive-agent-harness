"""Offline recovery never grants execution authority or rewrites historical evidence."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import (
    InteractiveSessionState,
    LLMConfiguration,
    ModelResponse,
    ModelToolCall,
    SessionAudit,
    SessionEvent,
)
from adaptive_agent_harness.orchestration.conversation_recovery import review_pending_tool
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


@pytest.fixture
def evidence(tmp_path):
    tmp_path.chmod(0o700)
    database = tmp_path / "session.sqlite"
    response = ModelResponse(
        calls=(ModelToolCall(call_id="call_fixture", name="inspect_hardware"),)
    )
    review = {"tool": "inspect_hardware", "arguments": {}, "source_sha256": "a" * 64}
    digest = content_hash(review)
    state = InteractiveSessionState(
        project_reference="fixture",
        source_sha256="a" * 64,
        context_sha256="b" * 64,
        configuration=LLMConfiguration(provider="openai", model="gpt-5.4-mini"),
        reports=SessionAudit(
            audit=(
                SessionEvent(
                    sequence=1,
                    kind="RESPONSE",
                    subject_sha256="c" * 64,
                    result_sha256=content_hash(response.model_dump(mode="json")),
                ),
                SessionEvent(sequence=2, kind="DENIED", subject_sha256=digest),
            )
        ),
    )
    with SQLiteHarnessStateStore(database) as store:
        store.save(state, operation="CHECKPOINT")
    kwargs = dict(
        session_id=state.session_id,
        source_sha256=state.source_sha256,
        context_sha256=state.context_sha256,
        hardware_matches=True,
        policy_matches=True,
        schema_matches=True,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        response=response,
    )
    return database, {"review": review, "subject_sha256": digest}, kwargs, state


def test_read_only_match_never_authorizes(evidence):
    database, pending, kwargs, _ = evidence
    before = sha256(database.read_bytes()).hexdigest()
    result = review_pending_tool(database, pending, **kwargs)
    assert result["status"] == "EVIDENCE_MATCHED_REVIEW_ONLY"
    assert not any(
        result[k] for k in ("execution_authorized", "connect_authorized", "package_authorized")
    )
    assert sha256(database.read_bytes()).hexdigest() == before


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("session_id", uuid4(), "SESSION_ID_MISMATCH"),
        ("source_sha256", "d" * 64, "SOURCE_MISMATCH"),
        ("context_sha256", "d" * 64, "CONTEXT_MISMATCH"),
        ("hardware_matches", False, "HARDWARE_MISMATCH"),
        ("policy_matches", False, "POLICY_MISMATCH"),
        ("schema_matches", False, "TOOL_SCHEMA_MISMATCH"),
        ("expires_at", datetime(2020, 1, 1, tzinfo=UTC), "REVIEW_EXPIRED"),
        ("response", None, "ORIGINAL_CALL_ID_EVIDENCE_MISSING"),
    ],
)
def test_mismatched_evidence_blocks(evidence, field, value, code):
    database, pending, kwargs, _ = evidence
    kwargs[field] = value
    assert code in review_pending_tool(database, pending, **kwargs)["blockers"]


def test_changed_call_id_is_not_original_response(evidence):
    database, pending, kwargs, _ = evidence
    kwargs["response"] = ModelResponse(
        calls=(ModelToolCall(call_id="call_changed", name="inspect_hardware"),)
    )
    assert (
        "RESPONSE_EVIDENCE_MISMATCH" in review_pending_tool(database, pending, **kwargs)["blockers"]
    )


def test_relative_path_and_corruption_fail_closed(evidence):
    database, pending, kwargs, _ = evidence
    with pytest.raises(HarnessStateError, match="STATE_DB_PATH_INVALID"):
        review_pending_tool(type(database)("relative.sqlite"), pending, **kwargs)
    database.write_bytes(b"corrupt fixture")
    with pytest.raises(HarnessStateError):
        review_pending_tool(database, pending, **kwargs)


def test_duplicate_tool_intent_blocks(evidence):
    database, pending, kwargs, state = evidence
    state = state.model_copy(
        update={
            "reports": SessionAudit(
                audit=state.reports.audit
                + (
                    SessionEvent(
                        sequence=3, kind="TOOL_INTENT", subject_sha256=pending["subject_sha256"]
                    ),
                )
            )
        }
    )
    with SQLiteHarnessStateStore(database) as store:
        store.save(state, operation="CHECKPOINT")
    assert "TOOL_ALREADY_ATTEMPTED" in review_pending_tool(database, pending, **kwargs)["blockers"]


def test_budget_exhaustion_and_no_followup_connect(evidence):
    database, pending, kwargs, state = evidence
    state = state.model_copy(
        update={
            "requests": state.configuration.max_steps,
            "tool_calls": state.configuration.max_tool_calls,
        }
    )
    with SQLiteHarnessStateStore(database) as store:
        store.save(state, operation="CHECKPOINT")
    result = review_pending_tool(database, pending, **kwargs)
    assert "LOCAL_BUDGET_EXHAUSTED" in result["blockers"]
    assert result["connect_budget_exhausted"]
    assert not result["connect_authorized"]
