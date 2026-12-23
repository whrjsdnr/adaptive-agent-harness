"""Responses API fixtures: no credentials, network, installation or Agent execution."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tests.unit.test_llm_providers import Wire, grant
from tests.unit.test_natural_preparation import guided as guided_fixture
from tests.unit.test_natural_preparation import test_natural_multi_field_to_mock_workflow as flow

from adaptive_agent_harness.contracts.llm import LLMConfiguration, PaidModelReview
from adaptive_agent_harness.llm.natural_preparation import NaturalPreparationParser
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.llm.providers import ProviderError, RESTProvider

MESSAGES = [{"role": "user", "content": "한국어로 답해줘"}]
TOOL = {
    "name": "inspect_hardware",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}


def response(text="안녕하세요", calls=None, usage=True):
    return {
        "id": "resp_fixture",
        "model": "gpt-5.4-mini-2026-03-17",
        "status": "completed",
        "output": calls
        if calls is not None
        else [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text}],
            }
        ],
        "usage": {
            "input_tokens": 10,
            "output_tokens": 20,
            "total_tokens": 30,
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        if usage
        else None,
    }


def configuration(**overrides):
    return LLMConfiguration(
        provider="openai",
        model="gpt-5.4-mini",
        network_enabled=True,
        tools_supported=True,
        structured_output_supported=True,
        max_output_tokens=256,
        paid_model_review=PaidModelReview(
            evidence_sha256="a" * 64,
            reviewed_at=datetime.now(UTC) - timedelta(seconds=1),
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
            input_usd_per_million="0.75",
            output_usd_per_million="4.50",
            max_request_usd="0.31",
        ),
        **overrides,
    )


@pytest.fixture(autouse=True)
def fake_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai-fixture-secret")


def provider(body=None, config=None):
    wire = Wire([json.dumps(body or response()).encode()])
    return RESTProvider(config or configuration(), transport=wire), wire


def test_text_and_safe_paid_request():
    p, wire = provider()
    review = p.review(MESSAGES, [])
    assert review["max_cost_usd"] == "0.301152"
    assert review["url"] == "https://api.openai.com/v1/responses"
    assert "synthetic-openai-fixture-secret" not in json.dumps(review)
    result = p.complete(MESSAGES, [], approval=grant(review))
    assert result.text == "안녕하세요" and result.response_id == "resp_fixture"
    assert (result.input_tokens, result.output_tokens, result.thinking_tokens) == (10, 20, 0)
    body = wire.calls[0][1]
    assert body["store"] is False and body["reasoning"] == {"effort": "none"}
    assert "temperature" not in body and "max_tokens" not in body
    assert redact("synthetic-openai-fixture-secret") == "[REDACTED]"


def test_function_roundtrip_uses_call_id_not_output_item_id():
    p, _ = provider(
        response(
            calls=[
                {
                    "type": "function_call",
                    "id": "fc_item",
                    "call_id": "call_fixture",
                    "name": "inspect_hardware",
                    "arguments": "{}",
                }
            ]
        )
    )
    call = p.complete(MESSAGES, [TOOL], approval=grant(p.review(MESSAGES, [TOOL]))).calls[0]
    assert call.call_id == "call_fixture"
    history = MESSAGES + [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": call.call_id, "function": {"name": call.name, "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": call.call_id, "name": call.name, "content": "{}"},
    ]
    body = p.review(history, [TOOL])["payload"]
    assert body["tools"][0]["name"] == call.name
    assert body["input"][-1] == {
        "type": "function_call_output",
        "call_id": call.call_id,
        "output": "{}",
    }
    history[-1]["tool_call_id"] = "wrong"
    with pytest.raises(ValueError, match="MISMATCH"):
        p.review(history, [TOOL])


def test_schema_validation_and_unknown_usage():
    schema = {
        "type": "object",
        "properties": {"cpu": {"type": "integer"}},
        "required": ["cpu"],
        "additionalProperties": False,
    }
    p, _ = provider(response('{"cpu": 2}', usage=False))
    review = p.review(MESSAGES, [], schema=schema)
    assert review["payload"]["text"]["format"]["schema"] == schema
    assert p.complete(MESSAGES, [], schema=schema, approval=grant(review)).total_tokens is None
    p, _ = provider(response('{"approved": true}'))
    with pytest.raises(ProviderError):
        p.complete(
            MESSAGES, [], schema=schema, approval=grant(p.review(MESSAGES, [], schema=schema))
        )


@pytest.mark.parametrize("change", ["missing_review", "expired", "budget", "model", "network"])
def test_paid_gate_before_transport(change):
    c = configuration()
    if change == "missing_review":
        c = c.model_copy(update={"paid_model_review": None})
    elif change == "expired":
        c = c.model_copy(
            update={
                "paid_model_review": c.paid_model_review.model_copy(
                    update={"expires_at": datetime.now(UTC) - timedelta(milliseconds=1)}
                )
            }
        )
    elif change == "budget":
        c = c.model_copy(
            update={
                "paid_model_review": c.paid_model_review.model_copy(
                    update={"max_request_usd": Decimal("0.001")}
                )
            }
        )
    elif change == "model":
        c = c.model_copy(update={"model": "gpt-other"})
    else:
        c = c.model_copy(update={"network_enabled": False})
    p, wire = provider(config=c)
    with pytest.raises((ValueError, ProviderError)):
        p.complete(MESSAGES, [], approval=grant({}))
    assert not wire.calls


def test_approval_mismatch_duplicate_and_sensitive_payload():
    p, wire = provider()
    with pytest.raises(ProviderError):
        p.complete(MESSAGES, [], approval=grant({}))
    assert not wire.calls
    approval = grant(p.review(MESSAGES, []))
    p.complete(MESSAGES, [], approval=approval)
    with pytest.raises(ProviderError, match="ALREADY_USED"):
        p.complete(MESSAGES, [], approval=approval)
    with pytest.raises(ProviderError, match="SENSITIVE"):
        p.review([{"role": "user", "content": "synthetic-openai-fixture-secret"}], [])


@pytest.mark.parametrize("mutation", ["incomplete", "refusal", "model", "usage", "budget", "id"])
def test_response_errors(mutation):
    body = response()
    if mutation == "incomplete":
        body["status"] = "incomplete"
    elif mutation == "refusal":
        body["output"][0]["content"][0] = {"type": "refusal", "refusal": "no"}
    elif mutation == "model":
        body["model"] = "another-model"
    elif mutation == "usage":
        body["usage"]["input_tokens"] = True
    elif mutation == "budget":
        body["usage"] = {"input_tokens": 1, "output_tokens": 300, "total_tokens": 301}
    else:
        body["id"] = "invalid"
    p, _ = provider(body)
    with pytest.raises(ProviderError, match="RESPONSE_INVALID"):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))


@pytest.mark.parametrize("error", ["PROVIDER_TIMEOUT", "PROVIDER_RATE_LIMIT:30"])
def test_errors_never_retry(error):
    wire = Wire(ProviderError(error))
    p = RESTProvider(configuration(), transport=wire)
    with pytest.raises(ProviderError, match=error):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    assert len(wire.calls) == 1


@pytest.mark.parametrize("ending", ["completed", "incomplete", "failed", "missing"])
def test_bounded_stream(ending):
    events = [{"type": "response.output_text.delta", "delta": "untrusted partial"}]
    if ending != "missing":
        events.append({"type": "response." + ending, "response": response()})
    wire = Wire([b"data: " + json.dumps(e).encode() + b"\n\n" for e in events])
    p = RESTProvider(configuration(), transport=wire)
    run = p.stream(MESSAGES, [], approval=grant(p.review(MESSAGES, [], stream=True)))
    if ending == "completed":
        results = list(run)
        assert results[-1]["response"].text == "안녕하세요"
        assert all(r["type"] == "progress" for r in results[:-1])
    else:
        with pytest.raises(ProviderError):
            list(run)


@pytest.fixture
def guided(container_inputs, tmp_path, monkeypatch):
    yield from guided_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)


def test_openai_natural_preparation_to_harness(guided, monkeypatch):
    from tests.unit import test_natural_preparation as original

    # One proposal plus seven Core calls and final explanation, all Mock transports.
    guided.session.commit(
        guided.session.state.model_copy(
            update={"configuration": configuration(max_steps=12, max_session_tokens=100000)}
        )
    )

    def openai_parser(guided, body, **kwargs):
        p, _ = provider(
            response(json.dumps(body)), configuration(max_steps=12, max_session_tokens=100000)
        )
        return NaturalPreparationParser(
            guided, InteractiveOrchestrator(p, guided.tools, guided.session, original.approve)
        )

    def openai_tools(names):
        class SequenceWire:
            def __init__(self):
                self.index = 0

            def lines(self, url, payload, headers, config):
                name = names[self.index] if self.index < len(names) else None
                self.index += 1
                body = (
                    response(
                        calls=[
                            {
                                "type": "function_call",
                                "call_id": f"call_{self.index}",
                                "name": name,
                                "arguments": "{}",
                            }
                        ]
                    )
                    if name
                    else response("정적 미리보기 완료")
                )
                yield json.dumps(body).encode()

        return RESTProvider(
            configuration(max_steps=12, max_session_tokens=100000), transport=SequenceWire()
        )

    monkeypatch.setattr(original, "model_for", openai_tools)
    monkeypatch.setattr(original, "parser", openai_parser)
    flow(guided, "2", "2GiB", "내 Agent에 CPU 두 코어와 RAM 2GiB를 제안해줘")


@pytest.mark.parametrize("stream", [False, True])
def test_response_size_limit(stream):
    p = RESTProvider(configuration(max_response_bytes=1024), transport=Wire([b"x" * 1025]))
    approval = grant(p.review(MESSAGES, [], stream=stream))
    with pytest.raises(ProviderError, match="LIMIT"):
        if stream:
            list(p.stream(MESSAGES, [], approval=approval))
        else:
            p.complete(MESSAGES, [], approval=approval)


def test_request_budget_counts_failed_attempt():
    wire = Wire(ProviderError("PROVIDER_TIMEOUT"))
    p = RESTProvider(configuration(max_daily_requests=1), transport=wire)
    with pytest.raises(ProviderError):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    with pytest.raises(ProviderError, match="BUDGET"):
        p.complete(MESSAGES, [], approval=grant(p.review(MESSAGES, [])))
    assert len(wire.calls) == 1
