"""Personal liability is request-bound; managed Provider policy remains unchanged."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from tests.unit.test_llm_providers import Wire
from tests.unit.test_openai_responses import response

from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import LLMConfiguration, PaidModelReview
from adaptive_agent_harness.contracts.personal_llm_trial import PersonalLLMTrial
from adaptive_agent_harness.llm import personal_trial as trial
from adaptive_agent_harness.llm.providers import ProviderError, RESTProvider


@pytest.fixture
def scope(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("OPENAI_API_KEY", "test-trial-private-credential")
    now = datetime.now(UTC)
    expiry = now + timedelta(minutes=10)
    p = PersonalLLMTrial(
        approval_id=uuid4(),
        expires_at=expiry,
        price_review=PaidModelReview(
            evidence_sha256="a" * 64,
            reviewed_at=now,
            expires_at=expiry,
            input_usd_per_million="0.75",
            output_usd_per_million="4.50",
            max_request_usd="0.31",
        ),
        implementation_sha256=trial.implementation_hash(),
        policy_sha256=trial.policy_hash(),
        output_root=str(tmp_path / "live-results"),
    )
    a = IntegrationApproval(
        approval_id=p.approval_id,
        action=IntegrationAction.CONNECT,
        subject_sha256=p.digest,
        approved_by="fixture-user-cost-liability",
        expires_at=expiry,
        status="APPROVED",
    )
    return p, a


def wire(body=None):
    return Wire([json.dumps(body or response()).encode()])


def test_success_once_no_invoice_evidence(scope):
    p, a = scope
    transport = wire()
    result = trial.execute_trial(p, a, transport=transport)
    assert result["status"] == "SIMULATED"
    assert result["estimated_token_cost_usd"] == "0.0000975"
    assert result["invoice_cost_usd"] is None
    assert len(transport.calls) == 1
    sent = transport.calls[0][1]
    assert sent["max_output_tokens"] == 128 and "tools" not in sent
    assert "test-trial-private-credential" not in json.dumps(result)
    with pytest.raises(FileExistsError):
        trial.execute_trial(p, a, transport=transport)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "change", ["requested", "scope", "id", "expired", "policy", "implementation"]
)
def test_gate_before_output_or_transport(scope, change):
    p, a = scope
    if change == "requested":
        a = a.model_copy(update={"status": "REQUESTED"})
    elif change == "scope":
        a = a.model_copy(update={"subject_sha256": "b" * 64})
    elif change == "id":
        a = a.model_copy(update={"approval_id": uuid4()})
    elif change == "expired":
        a = a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    else:
        p = p.model_copy(update={change + "_sha256": "b" * 64})
        a = a.model_copy(update={"subject_sha256": p.digest})
    transport = wire()
    with pytest.raises(ValueError):
        trial.execute_trial(p, a, transport=transport)
    assert not transport.calls
    from pathlib import Path

    assert not Path(p.output_root).exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("model", "other"),
        ("body_bytes", 284),
        ("body_sha256", "b" * 64),
        ("input_token_upper_bound", 400001),
        ("max_output_tokens", 129),
        ("max_attempts", 2),
        ("timeout_seconds", 31),
        ("tools_allowed", True),
    ],
)
def test_scope_cannot_expand(scope, field, value):
    p, a = scope
    p = p.model_copy(update={field: value})
    with pytest.raises(ValueError):
        trial.execute_trial(p, a, transport=wire())


def test_changed_wire_body(scope, monkeypatch):
    monkeypatch.setattr(trial, "PROMPT", "different fixture")
    with pytest.raises(ValueError, match="REQUEST_CHANGED"):
        trial.execute_trial(*scope, transport=wire())


@pytest.mark.parametrize(
    "error",
    [
        ProviderError("PROVIDER_TIMEOUT"),
        ProviderError("PROVIDER_HTTP_ERROR"),
        ProviderError("PROVIDER_RATE_LIMIT", retry_after="30"),
        RuntimeError("401 test-trial-private-credential"),
    ],
)
def test_failure_preserves_marker_and_redacts(scope, error):
    p, a = scope
    transport = Wire(error)
    result = trial.execute_trial(p, a, transport=transport)
    assert result["status"] == "FAILED" and len(transport.calls) == 1
    assert "test-trial-private-credential" not in json.dumps(result)
    with pytest.raises(FileExistsError):
        trial.execute_trial(p, a, transport=wire())


def test_unmeasured_cost_and_overbudget_response(scope):
    result = trial.execute_trial(*scope, transport=wire(response(usage=False)))
    assert result["status"] == "FAILED" and result["estimated_token_cost_usd"] is None


def test_managed_provider_still_requires_paid_review(scope):
    p, a = scope
    transport = wire()
    managed = RESTProvider(
        LLMConfiguration(provider="openai", model="gpt-5.4-mini", network_enabled=True),
        transport=transport,
    )
    with pytest.raises(ProviderError, match="PAID_REVIEW_REQUIRED"):
        managed.complete([{"role": "user", "content": trial.PROMPT}], [], approval=a)
    assert not transport.calls


def test_trial_approval_not_reusable_as_provider_grant(scope):
    p, a = scope
    transport = wire()
    provider = RESTProvider(trial.configuration(p), transport=transport)
    with pytest.raises(ProviderError):
        provider.complete([{"role": "user", "content": trial.PROMPT}], [], approval=a)
    assert not transport.calls


@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": 1, "output_tokens": 129, "total_tokens": 130},
        {"input_tokens": 400001, "output_tokens": 1, "total_tokens": 400002},
    ],
)
def test_observed_token_budget_exceeded(scope, usage):
    body = response()
    body["usage"] = usage
    result = trial.execute_trial(*scope, transport=wire(body))
    assert result["status"] == "FAILED"


def test_no_tool_execution(scope):
    body = response(
        calls=[
            {
                "type": "function_call",
                "call_id": "call_no",
                "name": "inspect_hardware",
                "arguments": "{}",
            }
        ]
    )
    assert trial.execute_trial(*scope, transport=wire(body))["status"] == "FAILED"


def test_file_approval_hash_denied_before_output(scope, tmp_path):
    p, a = scope
    pp, ap = tmp_path / "plan.json", tmp_path / "approval.json"
    pp.write_text(p.model_dump_json())
    ap.write_text(a.model_dump_json())
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        trial.execute_files(str(pp), str(ap), "0" * 64)
