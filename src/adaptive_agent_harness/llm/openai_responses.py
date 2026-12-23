"""Responses wire conversion only. Authority stays in RESTProvider and the Core."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from adaptive_agent_harness.contracts.llm import LLMConfiguration, ModelResponse, ModelToolCall

ENDPOINT = "https://api.openai.com/v1/responses"
MODEL = "gpt-5.4-mini"


def cost_ceiling(configuration: LLMConfiguration) -> Decimal | None:
    """Conservative full-context bound, not a tokenizer estimate or actual invoice."""
    review = configuration.paid_model_review
    if review is None:
        return None
    return (
        Decimal(400000) * review.input_usd_per_million
        + Decimal(configuration.max_output_tokens) * review.output_usd_per_million
    ) / Decimal(1000000)


def require_paid_review(configuration: LLMConfiguration) -> None:
    review = configuration.paid_model_review
    now = datetime.now(UTC)
    if review is None or not review.reviewed_at <= now < review.expires_at:
        raise ValueError("OPENAI_PAID_REVIEW_REQUIRED")
    if configuration.model != review.model or cost_ceiling(configuration) > review.max_request_usd:
        raise ValueError("OPENAI_COST_OR_MODEL_BUDGET_DENIED")


def request_body(
    configuration: LLMConfiguration,
    messages: list[dict],
    tools: list[dict],
    stream: bool,
    schema: dict | None,
) -> dict:
    if configuration.model != MODEL:
        raise ValueError("OPENAI_MODEL_NOT_REVIEWED")
    inputs, pending, seen = [], {}, set()
    for message in messages:
        role = message["role"]
        if role == "tool":
            call_id = message["tool_call_id"]
            if pending.pop(call_id, None) != message["name"]:
                raise ValueError("OPENAI_FUNCTION_RESPONSE_MISMATCH")
            inputs.append(
                {"type": "function_call_output", "call_id": call_id, "output": message["content"]}
            )
            continue
        if role not in ("system", "user", "assistant") or not isinstance(message["content"], str):
            raise ValueError("OPENAI_MESSAGE_INVALID")
        if message["content"]:
            inputs.append({"role": role, "content": message["content"]})
        for call in message.get("tool_calls", []):
            if role != "assistant" or call["id"] in seen:
                raise ValueError("OPENAI_FUNCTION_ID_INVALID")
            seen.add(call["id"])
            pending[call["id"]] = call["function"]["name"]
            inputs.append(
                {
                    "type": "function_call",
                    "call_id": call["id"],
                    "name": call["function"]["name"],
                    "arguments": call["function"]["arguments"],
                }
            )
    if pending:
        raise ValueError("OPENAI_FUNCTION_OUTPUT_MISSING")
    body = {
        "model": MODEL,
        "input": inputs,
        "store": False,
        "stream": stream,
        "max_output_tokens": configuration.max_output_tokens,
        "reasoning": {"effort": "none"},
        "service_tier": "default",
    }
    if tools:
        # Core validates arguments; non-strict schemas preserve optional Core fields.
        body["tools"] = [
            {
                "type": "function",
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t["parameters"],
                "strict": False,
            }
            for t in tools
        ]
        body["parallel_tool_calls"] = False
    if schema is not None:
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": "aah_response",
                "strict": True,
                "schema": schema,
            }
        }
    return body


def decode(body: dict, configuration: LLMConfiguration) -> ModelResponse:
    if body.get("error") or body.get("status") != "completed":
        raise ValueError("OPENAI_RESPONSE_INCOMPLETE")
    if body.get("model") not in (MODEL, "gpt-5.4-mini-2026-03-17"):
        raise ValueError("OPENAI_RESPONSE_MODEL_MISMATCH")
    text, calls = [], []
    for item in body["output"]:
        if item["type"] == "message":
            if item.get("status") != "completed" or item.get("role") != "assistant":
                raise ValueError("OPENAI_MESSAGE_INCOMPLETE")
            for part in item["content"]:
                if part["type"] != "output_text":
                    raise ValueError("OPENAI_REFUSAL_OR_CONTENT_UNSUPPORTED")
                text.append(part["text"])
        elif item["type"] == "function_call":
            if item.get("status") not in (None, "completed"):
                raise ValueError("OPENAI_FUNCTION_INCOMPLETE")
            calls.append(
                ModelToolCall(
                    call_id=item["call_id"],
                    name=item["name"],
                    arguments=json.loads(item["arguments"]),
                )
            )
        else:
            raise ValueError("OPENAI_OUTPUT_UNSUPPORTED")
    if not text and not calls or len({c.call_id for c in calls}) != len(calls):
        raise ValueError("OPENAI_EMPTY_OR_DUPLICATE_RESPONSE")
    usage = body.get("usage") or {}
    counts = [usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens")]
    thinking = (usage.get("output_tokens_details") or {}).get("reasoning_tokens")
    if any(v is not None and (type(v) is not int or v < 0) for v in [*counts, thinking]):
        raise ValueError("OPENAI_USAGE_INVALID")
    if all(v is not None for v in counts) and counts[2] != counts[0] + counts[1]:
        raise ValueError("OPENAI_USAGE_INVALID")
    if counts[1] is not None and counts[1] > configuration.max_output_tokens:
        raise ValueError("OPENAI_OUTPUT_BUDGET_EXCEEDED")
    if counts[0] is not None and counts[0] > 400000:
        raise ValueError("OPENAI_INPUT_BUDGET_EXCEEDED")
    if thinking is not None and counts[1] is not None and thinking > counts[1]:
        raise ValueError("OPENAI_USAGE_INVALID")
    return ModelResponse(
        response_id=body["id"],
        text="".join(text),
        calls=tuple(calls),
        input_tokens=counts[0],
        output_tokens=counts[1],
        total_tokens=counts[2],
        thinking_tokens=thinking,
    )
