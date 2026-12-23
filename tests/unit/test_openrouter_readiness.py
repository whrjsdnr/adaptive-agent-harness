"""Synthetic official-wire fixtures: no network or real account claims."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from tests.unit.test_llm_providers import Wire, grant

from adaptive_agent_harness.contracts.llm import FreeModelReview, LLMConfiguration
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.llm.providers import ProviderError, RESTProvider


def reviewed(**changes):
    now = datetime.now(UTC)
    return FreeModelReview.model_validate(
        dict(
            model="fixture/coder:free",
            evidence_sha256="a" * 64,
            reviewed_at=now - timedelta(seconds=1),
            expires_at=now + timedelta(minutes=5),
            prompt_price=0,
            completion_price=0,
            request_price=0,
            tools_supported=True,
            structured_output_supported=True,
            account_free_access_confirmed=True,
            remaining_requests=3,
            **changes,
        )
    )


def config(review=None, **changes):
    values = dict(
        provider="openrouter",
        model="fixture/coder:free",
        network_enabled=True,
        free_usage_confirmed=True,
        tools_supported=True,
        structured_output_supported=True,
        free_model_allowlist=(review or reviewed(),),
    )
    values.update(changes)
    return LLMConfiguration.model_validate(values)


MESSAGES = [{"role": "user", "content": "안녕하세요"}]


def response(**usage):
    return {
        "choices": [{"message": {"content": "안녕하세요"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 3,
            "completion_tokens": 2,
            "total_tokens": 5,
            "cost": 0,
            **usage,
        },
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "vendor/paid"},
        {"model": "openrouter/free"},
        {"free_model_allowlist": ()},
    ],
)
def test_unreviewed_or_router_never_reaches_transport(changes):
    wire = Wire([])
    p = RESTProvider(config(**changes), transport=wire)
    with pytest.raises(ProviderError, match="REVIEW_REQUIRED"):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    assert not wire.calls


@pytest.mark.parametrize("field", ["prompt_price", "completion_price", "request_price"])
@pytest.mark.parametrize("value", ["0.001", "NaN", "Infinity", "-1"])
def test_nonzero_unknown_price_cannot_enter_allowlist(field, value):
    values = reviewed().model_dump()
    values[field] = value
    with pytest.raises(ValidationError):
        FreeModelReview.model_validate(values)


def test_expired_review_and_changed_approval_block(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key-only")
    r = reviewed().model_dump()
    r.update(
        reviewed_at=datetime.now(UTC) - timedelta(hours=2),
        expires_at=datetime.now(UTC) - timedelta(hours=1),
    )
    wire = Wire([])
    p = RESTProvider(config(FreeModelReview.model_validate(r)), transport=wire)
    with pytest.raises(ProviderError, match="REVIEW_REQUIRED"):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    p = RESTProvider(config(), transport=wire)
    with pytest.raises(ProviderError):
        p.complete(MESSAGES, [], approval=grant({"different": "policy"}))
    assert not wire.calls


def test_zero_cost_usage_and_request_policy(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key-only")
    wire = Wire([json.dumps(response()).encode()])
    p = RESTProvider(config(), transport=wire)
    review = p.review(MESSAGES, [])
    assert review["payload"]["provider"] == {
        "allow_fallbacks": False,
        "require_parameters": True,
        "data_collection": "deny",
        "max_price": {"prompt": 0, "completion": 0},
    }
    assert "fixture-key-only" not in json.dumps(review)
    assert p.complete(MESSAGES, [], approval=grant(review)).total_tokens == 5
    assert wire.calls[0][2]["Authorization"] == "Bearer fixture-key-only"
    assert "fixture-key-only" not in redact("fixture-key-only")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"error": {"message": "untrusted"}},
        response(cost=0.01),
        response(total_tokens=1),
        response(total_tokens=True),
        {"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]},
    ],
)
def test_bad_response_not_success(body):
    with pytest.raises(ProviderError):
        RESTProvider(config())._decode(body)


def test_stream_requires_finish_reason(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key-only")
    wire = Wire([b'data: {"choices":[{"delta":{"content":"partial"}}]}\n', b"data: [DONE]\n"])
    p = RESTProvider(config(), transport=wire)
    with pytest.raises(ProviderError, match="INCOMPLETE"):
        list(p.stream(MESSAGES, [], approval=grant(p.review(MESSAGES, [], stream=True))))


@pytest.mark.parametrize(
    "error",
    [ProviderError("PROVIDER_RATE_LIMIT", retry_after="30"), ProviderError("PROVIDER_TIMEOUT")],
)
def test_openrouter_no_retry(monkeypatch, error):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key-only")
    wire = Wire(error)
    p = RESTProvider(config(), transport=wire)
    with pytest.raises(ProviderError):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    assert len(wire.calls) == 1


def test_json_and_tool_response_wire(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key-only")
    body = response()
    body["choices"][0]["message"]["content"] = '{"ok":true}'
    wire = Wire([json.dumps(body).encode()])
    p = RESTProvider(config(), transport=wire)
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    result = p.complete(
        MESSAGES, [], schema=schema, approval=grant(p.review(MESSAGES, [], schema=schema))
    )
    assert json.loads(result.text) == {"ok": True}
    call = {
        "id": "call_fixture",
        "type": "function",
        "function": {"name": "inspect_hardware", "arguments": "{}"},
    }
    messages = MESSAGES + [
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": "call_fixture",
            "name": "inspect_hardware",
            "content": '{"status":"UNKNOWN"}',
        },
    ]
    payload = p.review(
        messages, [dict(name="inspect_hardware", parameters={"type": "object", "properties": {}})]
    )["payload"]
    assert payload["messages"][-1]["tool_call_id"] == "call_fixture"
    assert payload["tools"][0]["type"] == "function"


def test_review_quota_does_not_retry_failed_call(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-key-only")
    values = reviewed().model_dump()
    values["remaining_requests"] = 1
    wire = Wire(ProviderError("PROVIDER_TIMEOUT"))
    p = RESTProvider(config(FreeModelReview.model_validate(values)), transport=wire)
    with pytest.raises(ProviderError, match="TIMEOUT"):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    with pytest.raises(ProviderError, match="QUOTA_EXHAUSTED"):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    assert len(wire.calls) == 1
