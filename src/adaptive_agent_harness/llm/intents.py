"""Durable metadata only. No provider, dispatcher, credentials or approval restoration."""

from datetime import UTC, datetime, timedelta

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import DurableToolIntent, ModelResponse

from .session import policy_hash


def hardware_hash(tools):
    h = tools.host.hardware
    return content_hash(
        {
            "os": h.platform.os.value,
            "arch": h.platform.architecture.value,
            "cpu": h.resources.cpu_cores.value,
            "ram": h.resources.ram_bytes.value,
            "gpu": h.gpu_present.value,
        }
    )


def key(intent):
    return content_hash({"session": str(intent.session_id), "call": intent.call_id})


def save(session, intent, **updates):
    items = tuple(i for i in session.state.tool_intents if i.call_id != intent.call_id) + (intent,)
    session.event(
        "DURABLE_TOOL",
        key(intent),
        result=content_hash(intent.model_dump(mode="json")),
        tool_intents=items,
        **updates,
    )


def persist(session, tools, response):
    response = ModelResponse.model_validate_json(response.model_dump_json())
    schemas = {s["name"]: s for s in tools.schemas()}
    ids = [c.call_id for c in response.calls]
    if len(set(ids)) != len(ids) or set(ids) & {i.call_id for i in session.state.tool_intents}:
        raise ValueError("DURABLE_DUPLICATE_CALL_ID")
    if any(c.arguments or c.name not in schemas for c in response.calls):
        raise ValueError("DURABLE_ARGUMENTS_OR_TOOL_REJECTED")
    digest = content_hash(response.model_dump(mode="json"))
    if not any(
        e.kind == "RESPONSE" and e.result_sha256 == digest for e in session.state.reports.audit
    ):
        raise ValueError("DURABLE_RESPONSE_EVIDENCE_MISSING")
    tools.verify()
    config = session.state.configuration
    now = datetime.now(UTC)
    intents = tuple(
        DurableToolIntent(
            session_id=session.state.session_id,
            call_id=c.call_id,
            tool_name=c.name,
            arguments_sha256=content_hash({}),
            schema_sha256=content_hash(schemas[c.name]),
            source_sha256=tools._source,
            context_sha256=tools.context_hash,
            hardware_sha256=hardware_hash(tools),
            policy_sha256=policy_hash(),
            provider=config.provider,
            model=config.model,
            response_sha256=digest,
            created_at=now,
            expires_at=now + timedelta(seconds=config.max_session_seconds),
        )
        for c in response.calls
    )
    # One snapshot and audit transaction for the whole validated batch.
    from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent

    rows = tuple(
        SessionEvent(
            sequence=len(session.state.reports.audit) + n + 1,
            kind="DURABLE_TOOL",
            subject_sha256=key(i),
            result_sha256=content_hash(i.model_dump(mode="json")),
        )
        for n, i in enumerate(intents)
    )
    state = session.state.model_copy(
        update={
            "tool_intents": session.state.tool_intents + intents,
            "reports": SessionAudit(audit=session.state.reports.audit + rows),
        }
    )
    session.commit(type(state).model_validate_json(state.model_dump_json()))
    return intents


def validate(session, tools, call_id):
    # Re-read through SQLite's snapshot and audit verification before any approval.
    if session.failed or session.store.load() != session.state:
        raise ValueError("DURABLE_STATE_MISMATCH")
    found = [i for i in session.state.tool_intents if i.call_id == call_id]
    if len(found) != 1:
        raise ValueError("DURABLE_CALL_ID_MISSING_OR_DUPLICATE")
    i = DurableToolIntent.model_validate_json(found[0].model_dump_json())
    rows = [
        e
        for e in session.state.reports.audit
        if e.kind == "DURABLE_TOOL" and e.subject_sha256 == key(i)
    ]
    if not rows or rows[-1].result_sha256 != content_hash(i.model_dump(mode="json")):
        raise ValueError("DURABLE_AUDIT_MISMATCH")
    if i.reserved or i.status not in ("PENDING", "REVIEWED"):
        raise ValueError("DURABLE_NOT_REPLAYABLE")
    if i.expires_at <= datetime.now(UTC):
        save(session, i.model_copy(update={"status": "EXPIRED"}))
        raise ValueError("DURABLE_EXPIRED")
    schemas = {s["name"]: s for s in tools.schemas()}
    tools.verify()
    c = session.state.configuration
    if (
        i.session_id != session.state.session_id
        or i.tool_name not in schemas
        or i.schema_sha256 != content_hash(schemas[i.tool_name])
        or i.source_sha256 != tools._source
        or i.context_sha256 != tools.context_hash
        or i.hardware_sha256 != hardware_hash(tools)
        or i.policy_sha256 != policy_hash()
        or i.provider != c.provider
        or i.model != c.model
        or not any(
            e.kind == "RESPONSE" and e.result_sha256 == i.response_sha256
            for e in session.state.reports.audit
        )
    ):
        raise ValueError("DURABLE_BINDING_CHANGED")
    return i


def approval_binding(intent):
    return content_hash(intent.model_dump(mode="json", exclude={"status", "reserved"}))
