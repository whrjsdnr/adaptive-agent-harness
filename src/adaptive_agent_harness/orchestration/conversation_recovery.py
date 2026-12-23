"""Offline evidence review only; no Session writer, Tool dispatch or provider access."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import InteractiveSessionState, ModelResponse
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def review_pending_tool(
    database: Path,
    pending: dict,
    *,
    session_id: UUID,
    source_sha256: str,
    context_sha256: str,
    hardware_matches: bool,
    policy_matches: bool,
    schema_matches: bool,
    expires_at: datetime,
    response: ModelResponse | None = None,
) -> dict:
    """Evidence supplied by the caller is not an approval or a recoverable execution handle.

    An original response must match its durable hash. A boolean 'ID was valid'
    cannot replace that evidence. Historical missing data is never synthesized.
    """
    with SQLiteHarnessStateStore(database, read_only=True) as store:
        state = store.load()
    if not isinstance(state, InteractiveSessionState):
        raise ValueError("RECOVERY_NOT_INTERACTIVE_SESSION")
    blockers = []
    review = pending.get("review", {})
    digest = content_hash(review)
    if state.session_id != session_id:
        blockers.append("SESSION_ID_MISMATCH")
    if state.source_sha256 != source_sha256 or review.get("source_sha256") != source_sha256:
        blockers.append("SOURCE_MISMATCH")
    if state.context_sha256 != context_sha256:
        blockers.append("CONTEXT_MISMATCH")
    if not hardware_matches:
        blockers.append("HARDWARE_MISMATCH")
    if not policy_matches:
        blockers.append("POLICY_MISMATCH")
    if not schema_matches:
        blockers.append("TOOL_SCHEMA_MISMATCH")
    if expires_at.tzinfo is None or expires_at <= datetime.now(UTC):
        blockers.append("REVIEW_EXPIRED")
    if pending.get("subject_sha256") != digest or not any(
        e.kind == "DENIED" and e.subject_sha256 == digest for e in state.reports.audit
    ):
        blockers.append("TOOL_REVIEW_AUDIT_MISMATCH")
    if review.get("tool") != "inspect_hardware" or review.get("arguments") != {}:
        blockers.append("TOOL_SCOPE_MISMATCH")
    if any(e.kind == "TOOL_INTENT" and e.subject_sha256 == digest for e in state.reports.audit):
        blockers.append("TOOL_ALREADY_ATTEMPTED")
    if state.tool_calls >= state.configuration.max_tool_calls or (
        state.elapsed_seconds >= state.configuration.max_session_seconds
    ):
        blockers.append("LOCAL_BUDGET_EXHAUSTED")
    if response is None:
        blockers.append("ORIGINAL_CALL_ID_EVIDENCE_MISSING")
    else:
        response = ModelResponse.model_validate_json(response.model_dump_json())
        evidence = content_hash(response.model_dump(mode="json"))
        if not any(
            e.kind == "RESPONSE" and e.result_sha256 == evidence for e in state.reports.audit
        ):
            blockers.append("RESPONSE_EVIDENCE_MISMATCH")
        if len(response.calls) != 1 or (
            response.calls[0].name != "inspect_hardware" or response.calls[0].arguments != {}
        ):
            blockers.append("FUNCTION_CALL_MISMATCH")
    return {
        "status": "BLOCKED_NOT_EXECUTABLE" if blockers else "EVIDENCE_MATCHED_REVIEW_ONLY",
        "blockers": blockers,
        "session_id": str(state.session_id),
        "subject_sha256": digest,
        "execution_authorized": False,
        "tool_executions": 0,
        "connect_authorized": False,
        "package_authorized": False,
        "connect_budget_exhausted": state.requests >= state.configuration.max_steps
        or state.usage_unknown
        or state.charged_tokens >= state.configuration.max_session_tokens,
        "request_count": state.requests,
    }
