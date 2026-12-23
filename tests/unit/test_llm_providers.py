"""Official wire-shaped offline fixtures; never contact a Provider."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import FreeModelReview, LLMConfiguration
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.llm.providers import NoRedirect, ProviderError, RESTProvider


def grant(review, action=IntegrationAction.CONNECT):
    return IntegrationApproval(
        action=action,
        subject_sha256=content_hash(review),
        approved_by="test",
        status="APPROVED",
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )


class Wire:
    def __init__(self, lines):
        self.data = lines
        self.calls = []

    def lines(self, url, payload, headers, config):
        self.calls.append((url, json.loads(payload), headers))
        if isinstance(self.data, Exception):
            raise self.data
        yield from self.data


@pytest.fixture
def configured(monkeypatch):
    for key in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(key, "test-only-not-a-real-key")
    return lambda name: LLMConfiguration(
        provider=name,
        model="fixture/model:free" if name == "openrouter" else "test-model",
        free_model_allowlist=(
            FreeModelReview(
                model="fixture/model:free",
                evidence_sha256="a" * 64,
                reviewed_at=datetime.now(UTC) - timedelta(seconds=1),
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
                prompt_price=0,
                completion_price=0,
                request_price=0,
                tools_supported=True,
                structured_output_supported=True,
                account_free_access_confirmed=True,
                remaining_requests=3,
            ),
        )
        if name == "openrouter"
        else (),
        network_enabled=True,
        free_usage_confirmed=True,
        tools_supported=True,
        structured_output_supported=True,
    )


@pytest.mark.parametrize("name", ["gemini", "openrouter", "groq", "ollama"])
def test_complete_tool_call_and_key_not_in_review(configured, name):
    if name == "gemini":
        body = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "functionCall": {"name": "inspect_hardware", "args": {}},
                                "thoughtSignature": "opaque-fixture",
                            }
                        ],
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        }
    elif name == "ollama":
        body = {
            "message": {
                "tool_calls": [{"function": {"name": "inspect_hardware", "arguments": {}}}]
            },
            "done": True,
            "prompt_eval_count": 10,
            "eval_count": 5,
        }
    else:
        body = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "call1",
                                "function": {"name": "inspect_hardware", "arguments": "{}"},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
    wire = Wire([json.dumps(body).encode()])
    provider = RESTProvider(configured(name), transport=wire)
    messages = [{"role": "system", "content": "plan"}, {"role": "user", "content": "inspect"}]
    tools = [
        {
            "name": "inspect_hardware",
            "description": "metadata",
            "parameters": {"type": "object", "properties": {}},
        }
    ]
    review = provider.review(messages, tools)
    assert "test-only-not-a-real-key" not in json.dumps(review)
    approval = grant(review)
    result = provider.complete(messages, tools, approval=approval)
    assert result.calls[0].name == "inspect_hardware"
    assert result.input_tokens == 10 and result.output_tokens == 5
    assert len(wire.calls) == 1
    with pytest.raises(ProviderError, match="ALREADY_USED"):
        provider.complete(messages, tools, approval=approval)
    assert len(wire.calls) == 1


@pytest.mark.parametrize("name", ["gemini", "openrouter", "groq", "ollama"])
def test_stream_buffered_until_complete(configured, name):
    if name == "gemini":
        lines = [
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "hello"}]}}]},
            {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": " world"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 2},
            },
        ]
    elif name == "ollama":
        lines = [
            {"message": {"content": "hello"}},
            {
                "message": {"content": " world"},
                "done": True,
                "prompt_eval_count": 1,
                "eval_count": 2,
            },
        ]
    else:
        lines = [
            {"choices": [{"delta": {"content": "hello"}}]},
            {"choices": [{"delta": {"content": " world"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}},
        ]
    encoded = [
        (b"" if name == "ollama" else b"data: ") + json.dumps(x).encode() + b"\n" for x in lines
    ]
    if name in ("groq", "openrouter"):
        encoded.append(b"data: [DONE]\n")
    provider = RESTProvider(configured(name), transport=Wire(encoded))
    messages = [{"role": "user", "content": "hello"}]
    result = list(
        provider.stream(messages, [], approval=grant(provider.review(messages, [], stream=True)))
    )
    assert all("text" not in row for row in result[:-1])
    assert result[-1]["response"].text == "hello world"
    assert result[-1]["response"].output_tokens == 2


@pytest.mark.parametrize(
    "failure",
    [
        ProviderError("PROVIDER_RATE_LIMIT", retry_after="30"),
        ProviderError("PROVIDER_TIMEOUT"),
        ProviderError("PROVIDER_UNAVAILABLE"),
    ],
)
def test_no_retry_on_provider_failure(configured, failure):
    wire = Wire(failure)
    p = RESTProvider(configured("groq"), transport=wire)
    m = [{"role": "user", "content": "hello"}]
    with pytest.raises(ProviderError):
        p.complete(m, [], approval=grant(p.review(m, [])))
    assert len(wire.calls) == 1


def test_network_model_capability_approval_fail_closed(configured):
    c = configured("groq")
    m = [{"role": "user", "content": "hello"}]
    wire = Wire([])
    p = RESTProvider(c.model_copy(update={"network_enabled": False}), transport=wire)
    with pytest.raises(ProviderError):
        p.complete(m, [], approval=grant(p.review(m, [])))
    p = RESTProvider(c.model_copy(update={"tools_supported": False}), transport=wire)
    with pytest.raises(ProviderError):
        p.review(m, [{"name": "x"}])
    p = RESTProvider(c, transport=wire)
    with pytest.raises(ProviderError):
        p.complete(m, [], approval=grant({"wrong": "scope"}))
    assert wire.calls == []


def test_structured_output_is_still_validated(configured):
    wire = Wire([b'{"choices":[{"message":{"content":"not JSON"},"finish_reason":"stop"}]}'])
    p = RESTProvider(configured("openrouter"), transport=wire)
    m = [{"role": "user", "content": "JSON"}]
    schema = {"type": "object"}
    with pytest.raises(ProviderError, match="INVALID"):
        p.complete(m, [], approval=grant(p.review(m, [], schema=schema)), schema=schema)
    assert wire.calls[0][1]["response_format"]["json_schema"]["schema"] == schema


def test_stream_incomplete_and_malformed_arguments(configured):
    m = [{"role": "user", "content": "hi"}]
    p = RESTProvider(configured("groq"), transport=Wire([b'data: {"choices":[]}\n']))
    with pytest.raises(ProviderError, match="INCOMPLETE"):
        list(p.stream(m, [], approval=grant(p.review(m, [], stream=True))))
    p = RESTProvider(
        configured("groq"),
        transport=Wire(
            [
                b'{"choices":[{"message":{"tool_calls":[{"id":"x","function":{"name":"inspect_hardware","arguments":"{"}}]}}]}'
            ]
        ),
    )
    with pytest.raises(ProviderError, match="INVALID"):
        p.complete(m, [], approval=grant(p.review(m, [])))


def test_redirect_and_redaction(monkeypatch):
    with pytest.raises(ProviderError):
        NoRedirect().redirect_request(None, None, 302, None, None, "http://evil")
    monkeypatch.setenv("GROQ_API_KEY", "some-secret-value")
    result = redact("some-secret-value api_key=hidden me@example.org /home/name/file \x1b[31m")
    for bad in ("some-secret-value", "hidden", "me@example.org", "/home/name", "\x1b"):
        assert bad not in result


def test_structured_schema_mismatch_rejected(configured):
    p = RESTProvider(
        configured("groq"),
        transport=Wire([b'{"choices":[{"message":{"content":"{\\"cpu\\":\\"unlimited\\"}"}}]}']),
    )
    m = [{"role": "user", "content": "JSON"}]
    schema = {
        "type": "object",
        "properties": {"cpu": {"type": "integer", "maximum": 2}},
        "required": ["cpu"],
        "additionalProperties": False,
    }
    with pytest.raises(ProviderError, match="SCHEMA_MISMATCH"):
        p.complete(m, [], approval=grant(p.review(m, [], schema=schema)), schema=schema)


def test_partial_stream_tool_arguments_are_joined(configured):
    chunks = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call1",
                                "function": {"name": "inspect_hardware", "arguments": "{"},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]},
                    "finish_reason": "tool_calls",
                }
            ]
        },
    ]
    wire = Wire([b"data: " + json.dumps(c).encode() + b"\n" for c in chunks] + [b"data: [DONE]\n"])
    p = RESTProvider(configured("groq"), transport=wire)
    m = [{"role": "user", "content": "test"}]
    result = list(p.stream(m, [], approval=grant(p.review(m, [], stream=True))))[-1]["response"]
    assert result.calls[0].arguments == {}
    assert result.input_tokens is None


def test_request_limit_and_secret_block_before_network(configured):
    p = RESTProvider(configured("groq"), transport=Wire([]))
    with pytest.raises(ProviderError, match="LIMIT"):
        p.review([{"role": "user", "content": "x" * 100000}], [])
    with pytest.raises(ProviderError, match="SENSITIVE"):
        p.review([{"role": "user", "content": "test-only-not-a-real-key"}], [])


def test_full_tool_registry_fits_request_bound_and_excess_is_rejected(configured):
    from adaptive_agent_harness.llm.providers import MAX_REQUEST_TOOLS
    from adaptive_agent_harness.llm.tools import TOOLS

    # Every tool-capable turn sends the whole registry; it must never exceed the bound.
    assert len(TOOLS) <= MAX_REQUEST_TOOLS
    provider = RESTProvider(configured("groq"))
    messages = [{"role": "user", "content": "hello"}]
    registry = [
        {"name": name, "description": "d", "parameters": {"type": "object", "properties": {}}}
        for name in TOOLS
    ]
    url, _ = provider._request(messages, registry)
    assert url.startswith("https://")
    excess = [{**registry[0], "name": f"t{i}"} for i in range(MAX_REQUEST_TOOLS + 1)]
    with pytest.raises(ProviderError, match="PROVIDER_REQUEST_LIMIT"):
        provider._request(messages, excess)
