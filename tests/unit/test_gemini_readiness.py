"""Synthetic fixtures shaped by the cited official REST schema, not captured API evidence."""

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from urllib.error import HTTPError, URLError

import pytest
from tests.unit.test_interactive_harness import Model, approve
from tests.unit.test_interactive_harness import context as context
from tests.unit.test_llm_providers import Wire, grant

from adaptive_agent_harness.contracts.llm import LLMConfiguration, ModelResponse
from adaptive_agent_harness.llm.gemini_review import validation_review
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.llm.providers import HTTPTransport, ProviderError, RESTProvider
from adaptive_agent_harness.llm.session import Session


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key-not-real")
    return LLMConfiguration(
        provider="gemini",
        model="gemini-3.5-flash-lite",
        network_enabled=True,
        free_usage_confirmed=True,
        tools_supported=True,
        structured_output_supported=True,
    )


def response(parts=None, **overrides):
    body = {
        "candidates": [
            {
                "content": {"role": "model", "parts": parts or [{"text": "안녕하세요"}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 3,
            "thoughtsTokenCount": 20,
            "totalTokenCount": 33,
        },
    }
    return {**body, **overrides}


def test_review_has_exact_three_requests_and_cannot_authorize(tmp_path):
    plan = validation_review(tmp_path / "never-created")
    assert plan["status"] == "BLOCKED_NOT_EXECUTABLE"
    assert not plan["configuration"]["network_enabled"]
    assert plan["billing"]["actual_request_cost_usd"] is None
    assert not (tmp_path / "never-created").exists()
    assert len(plan["requests"]) == 3
    assert plan["limits"]["requests"] == 3
    assert plan["actual_tool_execution_authorized"] is False
    for case in plan["requests"]:
        raw = case["wire_body_utf8"].encode()
        assert hashlib.sha256(raw).hexdigest() == case["review"]["payload_bytes_sha256"]
        assert len(raw) == case["review"]["payload_bytes"]
        assert case["review"]["timeout_seconds"] == 30
        assert case["review"]["max_output_tokens"] == 256
        assert "key=" not in case["review"]["url"]
    declaration = plan["requests"][2]["review"]["payload"]["tools"][0]["functionDeclarations"][0]
    assert declaration["parametersJsonSchema"]["additionalProperties"] is False
    assert "parameters" not in declaration


def test_function_id_signature_roundtrip_and_mismatch(config):
    parts = [
        {"thought": True, "text": "not user output"},
        {
            "functionCall": {"id": "call_42", "name": "inspect_hardware", "args": {}},
            "thoughtSignature": "opaque-signature",
        },
    ]
    p = RESTProvider(config, transport=Wire([json.dumps(response(parts)).encode()]))
    m = [{"role": "user", "content": "inspect"}]
    result = p.complete(m, [], approval=grant(p.review(m, [])))
    assert result.text == ""
    assert result.total_tokens == 33 and result.thinking_tokens == 20
    assert result.calls[0].call_id == "call_42"
    m += [
        {"role": "assistant", "continuation": result.continuation},
        {"role": "tool", "tool_call_id": "call_42", "name": "inspect_hardware", "content": "{}"},
    ]
    original = copy.deepcopy(m)
    review = p.review(m, [])
    assert review["payload"]["contents"][1]["parts"] == parts
    assert review["payload"]["contents"][2]["parts"][0]["functionResponse"]["id"] == "call_42"
    assert m == original
    m[-1]["tool_call_id"] = "wrong"
    with pytest.raises(ProviderError, match="FUNCTION_RESPONSE_MISMATCH"):
        p.review(m, [])


@pytest.mark.parametrize(
    "body,code",
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "PROMPT_BLOCKED"),
        ({"error": {"message": "sensitive upstream text"}}, "API_ERROR"),
        ({}, "CANDIDATE_MISSING"),
        ({"candidates": []}, "CANDIDATE_MISSING"),
        ({"candidates": [{"finishReason": "MAX_TOKENS"}]}, "INCOMPLETE"),
        ({"candidates": [{"content": {"parts": [{"text": "partial"}]}}]}, "INCOMPLETE"),
        ({"candidates": [{"finishReason": "STOP"}]}, "EMPTY"),
        (response(usageMetadata={"totalTokenCount": 1, "thoughtsTokenCount": 20}), "USAGE_INVALID"),
        (response(usageMetadata={"totalTokenCount": True}), "USAGE_INVALID"),
    ],
)
def test_fail_closed_response(config, body, code):
    wire = Wire([json.dumps(body).encode()])
    p = RESTProvider(config, transport=wire)
    m = [{"role": "user", "content": "fixture"}]
    with pytest.raises(ProviderError, match=code) as error:
        p.complete(m, [], approval=grant(p.review(m, [])))
    assert "sensitive upstream" not in str(error.value)
    assert len(wire.calls) == 1


def test_gemini_json_and_header_only_auth(config):
    schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["ok"]}},
        "required": ["status"],
        "additionalProperties": False,
    }
    wire = Wire([json.dumps(response([{"text": '{"status":"ok"}'}])).encode()])
    p = RESTProvider(config, transport=wire)
    m = [{"role": "user", "content": "JSON"}]
    review = p.review(m, [], schema=schema)
    assert "systemInstruction" not in review["payload"]
    assert "fixture-key-not-real" not in json.dumps(review)
    result = p.complete(m, [], approval=grant(review), schema=schema)
    assert json.loads(result.text) == {"status": "ok"}
    url, payload, headers = wire.calls[0]
    assert headers["x-goog-api-key"] == "fixture-key-not-real"
    assert "key=" not in url
    assert payload["generationConfig"]["responseJsonSchema"] == schema


def test_stream_usage_and_signature_preserved(config):
    chunks = [
        response([{"text": "private reasoning", "thought": True}]),
        response([{"text": "안녕하세요", "thoughtSignature": "opaque"}]),
    ]
    chunks[0]["candidates"][0].pop("finishReason")
    wire = Wire([b"data:" + json.dumps(b).encode() + b"\n\n" for b in chunks])
    p = RESTProvider(config, transport=wire)
    m = [{"role": "user", "content": "hello"}]
    events = list(p.stream(m, [], approval=grant(p.review(m, [], stream=True))))
    assert events[-1]["response"].text == "안녕하세요"
    assert events[-1]["response"].total_tokens == 33
    assert all("text" not in e for e in events[:-1])


def test_gemini_cannot_use_openai_done_to_accept_truncated_response(config):
    chunk = response()
    chunk["candidates"][0].pop("finishReason")
    p = RESTProvider(
        config,
        transport=Wire(
            [
                b"data:" + json.dumps(chunk).encode() + b"\n",
                b"data: [DONE]\n",
            ]
        ),
    )
    messages = [{"role": "user", "content": "fixture"}]
    with pytest.raises(ProviderError, match="UNEXPECTED_TERMINATOR"):
        list(p.stream(messages, [], approval=grant(p.review(messages, [], stream=True))))


@pytest.mark.parametrize(
    "failure,code",
    [
        (
            HTTPError(
                "https://example.invalid/?key=never-log",
                429,
                "secret",
                {"Retry-After": "7"},
                BytesIO(b"secret"),
            ),
            "RATE_LIMIT",
        ),
        (
            HTTPError(
                "https://example.invalid/?key=never-log", 403, "secret", {}, BytesIO(b"secret")
            ),
            "HTTP_ERROR",
        ),
        (TimeoutError("never-log"), "TIMEOUT"),
        (URLError("never-log"), "UNAVAILABLE"),
    ],
)
def test_real_http_error_mapping_offline(config, monkeypatch, failure, code):
    calls = []

    class Opener:
        def open(self, *args, **kwargs):
            calls.append(1)
            raise failure

    monkeypatch.setattr("adaptive_agent_harness.llm.providers.build_opener", lambda *a: Opener())
    with pytest.raises(ProviderError, match=code) as error:
        list(HTTPTransport().lines("https://example.invalid", b"{}", {}, config))
    assert "secret" not in str(error.value) and "never-log" not in str(error.value)
    assert calls == [1]
    if code == "RATE_LIMIT":
        assert error.value.retry_after == 7


def test_query_key_redaction_and_expired_approval(config):
    assert "old-value" not in redact("https://host/path?key=old-value&alt=sse")
    wire = Wire([])
    p = RESTProvider(config, transport=wire)
    m = [{"role": "user", "content": "hello"}]
    approval = grant(p.review(m, [])).model_copy(
        update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    with pytest.raises(ProviderError):
        p.complete(m, [], approval=approval)
    assert wire.calls == []


def test_thinking_total_trips_budget_and_missing_total_blocks_next_request(context, config):
    for total in (1000000, None):
        session = Session(context.output / f"usage-{total}.sqlite", context, config)
        model = Model(
            [ModelResponse(text="fixture", input_tokens=1, output_tokens=1, total_tokens=total)],
            config,
        )
        loop = InteractiveOrchestrator(model, context, session, approve)
        if total is None:
            assert loop.turn("hello", stream=False) == "fixture"
            assert session.state.usage_unknown
            with pytest.raises(ValueError, match="BUDGET|UNKNOWN"):
                loop.turn("again", stream=False)
        else:
            with pytest.raises(ValueError, match="TOKEN_BUDGET"):
                loop.turn("hello", stream=False)
            assert session.state.charged_tokens >= total
        session.close()
