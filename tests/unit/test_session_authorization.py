"""SESSION_OPEN never provides TOOL, CONNECT or PACKAGE authority; all external I/O mocked."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.unit.test_durable_tool_intents import Tools
from tests.unit.test_interactive_harness import Model, approve
from tests.unit.test_interactive_harness import context as core_context_fixture
from tests.unit.test_openai_responses import Wire, configuration, response

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import ModelResponse, ModelToolCall
from adaptive_agent_harness.llm import intents
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.providers import ProviderError, RESTProvider
from adaptive_agent_harness.llm.session_authorization import (
    open_authorized_session,
    session_open_review,
)


@pytest.fixture
def core_context(container_inputs, tmp_path, monkeypatch):
    return core_context_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)


@pytest.fixture
def scope(tmp_path):
    tmp_path.chmod(0o700)
    tools = Tools(tmp_path)
    config = configuration()
    path = tmp_path / "interactive.sqlite"
    return path, tools, config


def opened(scope, *, resume=False):
    path, tools, config = scope
    review = session_open_review(path, tools, config, resume=resume)
    approval = approve(review, IntegrationAction.SESSION_OPEN)
    return open_authorized_session(path, tools, config, approval, resume=resume), approval


def test_private_creation_audit_and_fresh_resume(scope):
    path, tools, config = scope
    session, approval = opened(scope)
    sid = session.state.session_id
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert session.state.requests == session.state.tool_calls == 0
    assert session.state.reports.audit[-1].approval_reference == approval.approval_id
    assert session.store._connection.execute("PRAGMA user_version").fetchone() == (1,)
    session.close()
    restored, new = opened(scope, resume=True)
    assert restored.state.session_id == sid
    assert new.approval_id != approval.approval_id
    assert restored.state.reports.audit[-1].kind == "RESUME"
    restored.close()
    with pytest.raises(ValueError, match="ALREADY_USED"):
        open_authorized_session(path, tools, config, new, resume=True)
    with pytest.raises(ValueError, match="EXISTS_OR_MISSING"):
        opened(scope)


@pytest.mark.parametrize(
    "action", [IntegrationAction.TOOL, IntegrationAction.CONNECT, IntegrationAction.PACKAGE]
)
def test_other_actions_cannot_open_session(scope, action):
    path, tools, config = scope
    review = session_open_review(path, tools, config)
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        open_authorized_session(path, tools, config, approve(review, action))
    assert not list(path.parent.iterdir())


@pytest.mark.parametrize(
    "change", ["expired", "subject", "requested", "source", "context", "config", "policy"]
)
def test_expired_or_changed_scope_fails_before_writes(scope, change, monkeypatch):
    path, tools, config = scope
    review = session_open_review(path, tools, config)
    approval = approve(review, IntegrationAction.SESSION_OPEN)
    if change == "expired":
        approval = approval.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    elif change == "subject":
        approval = approval.model_copy(update={"subject_sha256": "c" * 64})
    elif change == "requested":
        approval = approval.model_copy(update={"status": "REQUESTED"})
    elif change == "source":
        tools._source = "c" * 64
    elif change == "context":
        tools.context_hash = "c" * 64
    elif change == "config":
        config = config.model_copy(update={"max_steps": 2})
    else:
        monkeypatch.setattr(
            "adaptive_agent_harness.llm.session_authorization.policy_hash", lambda: "c" * 64
        )
    with pytest.raises(ValueError):
        open_authorized_session(path, tools, config, approval)
    assert not list(path.parent.iterdir())


def test_partial_initialization_consumes_marker(scope, monkeypatch):
    path, tools, config = scope
    review = session_open_review(path, tools, config)
    grant = approve(review, IntegrationAction.SESSION_OPEN)

    def failure(*args, **kwargs):
        raise OSError("fixture storage failure")

    monkeypatch.setattr("adaptive_agent_harness.llm.session_authorization.Session", failure)
    with pytest.raises(OSError):
        open_authorized_session(path, tools, config, grant)
    assert list(path.parent.glob("session-open-*.json"))
    with pytest.raises(ValueError, match="ALREADY_USED"):
        open_authorized_session(path, tools, config, grant)
    assert not path.exists()


def test_unsafe_output_and_hardlinked_database(scope):
    path, tools, config = scope
    path.parent.chmod(0o755)
    with pytest.raises(ValueError):
        session_open_review(path, tools, config)
    path.parent.chmod(0o700)
    session, _ = opened(scope)
    session.close()
    other = path.with_name("alias.sqlite")
    other.hardlink_to(path)
    review = session_open_review(path, tools, config, resume=True)
    with pytest.raises(ValueError, match="DATABASE_UNSAFE"):
        open_authorized_session(
            path, tools, config, approve(review, IntegrationAction.SESSION_OPEN), resume=True
        )


def test_symlink_and_traversal_rejected(scope):
    path, tools, config = scope
    path.parent.joinpath("link").symlink_to(path.parent, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        session_open_review(path.parent / "link" / path.name, tools, config)
    with pytest.raises(ValueError, match="PATH_INVALID"):
        session_open_review(path.parent / ".." / path.name, tools, config)


@pytest.mark.parametrize("action", [IntegrationAction.SESSION_OPEN, IntegrationAction.CONNECT])
def test_non_tool_grant_cannot_dispatch_durable_tool(scope, action):
    path, tools, config = scope
    session, _ = opened(scope)
    try:
        model_response = ModelResponse(
            calls=(ModelToolCall(call_id="call_fixture", name="inspect_hardware"),)
        )
        session.event(
            "RESPONSE", "c" * 64, result=content_hash(model_response.model_dump(mode="json"))
        )
        (intent,) = intents.persist(session, tools, model_response)
        loop = InteractiveOrchestrator(
            Model([], config), tools, session, lambda review, _: approve(review, action)
        )
        with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
            loop.resume_tool(intent.call_id)
        assert tools.executions == 0
    finally:
        session.close()


@pytest.mark.parametrize("action", [IntegrationAction.SESSION_OPEN, IntegrationAction.TOOL])
def test_non_connect_grant_cannot_submit_request(scope, action, monkeypatch):
    import json

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-fixture-only")
    _, _, config = scope
    wire = Wire([json.dumps(response()).encode()])
    provider = RESTProvider(config, transport=wire)
    messages = [{"role": "user", "content": "synthetic request"}]
    review = provider.review(messages, [])
    with pytest.raises(ProviderError, match="PROVIDER_RESPONSE_INVALID"):
        provider.complete(messages, [], approval=approve(review, action))
    assert not wire.calls


def test_session_grant_cannot_publish_artifacts():
    review = {"operation": "PUBLISH_ARTIFACTS", "files": {"Dockerfile": "synthetic"}}
    grant = approve(review, IntegrationAction.SESSION_OPEN)
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        grant.require(IntegrationAction.PACKAGE, content_hash(review))


def test_legacy_approval_json_is_not_migrated():
    import json

    for action in (IntegrationAction.TOOL, IntegrationAction.CONNECT, IntegrationAction.PACKAGE):
        legacy = approve({"fixture": "legacy"}, action)
        raw = legacy.model_dump_json()
        restored = IntegrationApproval.model_validate_json(raw)
        assert json.loads(raw)["action"] == action.value
        assert restored.model_dump_json() == raw
        with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
            restored.require(IntegrationAction.SESSION_OPEN, legacy.subject_sha256)


def test_session_open_cannot_pass_core_package_gate(core_context):
    review = core_context.review("generate_docker_artifacts", {})
    grant = approve(review, IntegrationAction.SESSION_OPEN)
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        core_context.execute(review, grant)
    assert not Path(review["output"]).exists()


def test_missing_resume_budget_never_resets_quota(scope):
    path, tools, config = scope
    session, _ = opened(scope)
    session.close()
    ledger = path.with_name("llm-request-budget.sqlite")
    ledger.unlink()  # Synthetic fixture only.
    review = session_open_review(path, tools, config, resume=True)
    before = list(path.parent.iterdir())
    with pytest.raises(ValueError, match="BUDGET_UNAVAILABLE"):
        open_authorized_session(
            path, tools, config, approve(review, IntegrationAction.SESSION_OPEN), resume=True
        )
    assert not ledger.exists() and list(path.parent.iterdir()) == before
