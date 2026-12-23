"""Documented REST adapters, bounded streaming, no SDK installs, retries or fallback models."""

import copy
import hashlib
import json
import os
import ssl
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from http.client import HTTPResponse
from io import BytesIO
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import LLMConfiguration, ModelResponse, ModelToolCall

# Per-request bounds. The tool cap must cover the full local Tool Registry, which is sent
# on every tool-capable turn; payload size remains separately bounded by max_request_bytes.
MAX_REQUEST_MESSAGES = 64
MAX_REQUEST_TOOLS = 32


class ProviderError(RuntimeError):
    def __init__(self, code: str, *, retry_after: str | None = None, category: str | None = None):
        super().__init__(code)
        self.code = code
        self.category = (
            category if category in {"RESPONSE_INCOMPLETE", "TOKEN_BUDGET_EXCEEDED"} else None
        )
        # Never preserve an untrusted response body/header verbatim.
        self.retry_after = (
            int(retry_after)
            if retry_after and retry_after.isdigit() and len(retry_after) < 7
            else None
        )


class LLMProvider(Protocol):
    configuration: LLMConfiguration

    def review(
        self,
        messages: list[dict],
        tools: list[dict],
        *,
        stream: bool = False,
        schema: dict | None = None,
    ) -> dict: ...
    def complete(
        self,
        messages: list[dict],
        tools: list[dict],
        *,
        approval: IntegrationApproval,
        schema: dict | None = None,
    ) -> ModelResponse: ...
    def stream(
        self, messages: list[dict], tools: list[dict], *, approval: IntegrationApproval
    ) -> Iterator[dict]: ...


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderError("PROVIDER_REDIRECT_DENIED")


@dataclass
class HTTPObservation:
    """Local attempt evidence, never proof of server receipt. No headers or body."""

    transmission_attempted: bool = False
    response_received: bool = False
    http_status: int | None = None
    response_bytes: int = 0
    elapsed_seconds: float | None = None
    error_category: str | None = None
    stage: str = "HTTP_TRANSPORT"


def error_category(code: str) -> str:
    return {
        "PROVIDER_TIMEOUT": "TRANSPORT_TIMEOUT",
        "PROVIDER_RATE_LIMIT": "RATE_LIMITED",
        "PROVIDER_RESPONSE_INVALID": "RESPONSE_SCHEMA_INVALID",
        "PROVIDER_RESPONSE_INCOMPLETE": "RESPONSE_INCOMPLETE",
        "PROVIDER_TOKEN_BUDGET_EXCEEDED": "TOKEN_BUDGET_EXCEEDED",
    }.get(code, "UNKNOWN_FAILURE")


class HTTPTransport:
    """Allowlisted endpoint is chosen by Adapter, never by model arguments."""

    def __init__(self):
        self.observation = HTTPObservation()

    def diagnostics(self) -> dict:
        return asdict(self.observation)

    def lines(self, url, payload, headers, config):
        started = time.monotonic()
        self.observation = observation = HTTPObservation()
        deadline = started + config.timeout_seconds
        request = Request(url, data=payload, headers=headers, method="POST")
        opener = build_opener(ProxyHandler({}), NoRedirect())
        try:
            observation.transmission_attempted = True
            with opener.open(request, timeout=config.timeout_seconds) as response:
                observation.response_received = True
                observation.http_status = response.status
                observation.stage = "HTTP_RESPONSE_READ"
                total = 0
                while True:
                    # HTTPResponse closes fp as soon as Content-Length is exhausted.
                    # Do not dereference its socket on the next EOF iteration.
                    if isinstance(response, HTTPResponse) and response.isclosed():
                        break
                    # Socket read timeout is adjusted to the remaining overall deadline.
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProviderError("PROVIDER_TIMEOUT")
                    response.fp.raw._sock.settimeout(remaining)
                    line = response.readline(min(65537, config.max_response_bytes - total + 1))
                    if not line:
                        break
                    total += len(line)
                    observation.response_bytes = total
                    if total > config.max_response_bytes or len(line) > 65536:
                        raise ProviderError("PROVIDER_RESPONSE_LIMIT")
                    yield line
        except HTTPError as error:
            observation.response_received = True
            observation.http_status = error.code
            observation.stage = "HTTP_RESPONSE_ERROR"
            observation.error_category = {
                400: "REQUEST_VALIDATION_FAILED",
                401: "AUTHENTICATION_FAILED",
                403: "PERMISSION_DENIED",
                429: "RATE_LIMITED",
            }.get(error.code, "UNKNOWN_FAILURE")
            # Only exact machine codes refine status; never retain message/account details.
            # Error body inspection is bounded and best effort, without retry.
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if not isinstance(error.fp, BytesIO):
                    # Diagnostic reads must not extend the original request deadline.
                    # Unsupported stream layouts leave the HTTP-only classification intact.
                    error.fp.fp.raw._sock.settimeout(remaining)
                raw = error.read(min(config.max_response_bytes, 65536) + 1)
                observation.response_bytes = len(raw)
                if len(raw) <= min(config.max_response_bytes, 65536):
                    body = json.loads(raw)
                    detail = body.get("error") if isinstance(body, dict) else None
                    code = detail.get("code") if isinstance(detail, dict) else None
                    if error.code == 429 and code == "insufficient_quota":
                        observation.error_category = "INSUFFICIENT_QUOTA"
                    elif error.code == 404 and code == "model_not_found":
                        observation.error_category = "MODEL_NOT_AVAILABLE"
            except Exception:
                pass  # Body is untrusted, and is never logged, even on decode/read failure.
            retry = error.headers.get("Retry-After")
            error.close()
            raise ProviderError(
                "PROVIDER_RATE_LIMIT" if error.code == 429 else "PROVIDER_HTTP_ERROR",
                retry_after=retry,
            ) from None
        except TimeoutError:
            observation.error_category = "TRANSPORT_TIMEOUT"
            raise ProviderError("PROVIDER_TIMEOUT") from None
        except (URLError, OSError) as error:
            reason = error.reason if isinstance(error, URLError) else error
            observation.error_category = (
                "TLS_ERROR" if isinstance(reason, ssl.SSLError) else "UNKNOWN_FAILURE"
            )
            if isinstance(reason, TimeoutError):
                observation.error_category = "TRANSPORT_TIMEOUT"
                raise ProviderError("PROVIDER_TIMEOUT") from None
            raise ProviderError("PROVIDER_UNAVAILABLE") from None
        except Exception as error:
            observation.error_category = (
                error_category(error.code) if type(error) is ProviderError else "UNKNOWN_FAILURE"
            )
            raise
        finally:
            observation.elapsed_seconds = max(0.0, time.monotonic() - started)


class RESTProvider:
    """Capabilities are protocol support; model support must be explicitly configured."""

    endpoints = {
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "ollama": "http://127.0.0.1:11434/api/chat",
    }
    keys = {
        "openai": "OPENAI_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "groq": "GROQ_API_KEY",
    }

    def __init__(self, configuration: LLMConfiguration, *, transport=None):
        self.configuration = LLMConfiguration.model_validate_json(configuration.model_dump_json())
        self.transport = transport or HTTPTransport()
        self.failure_stage = "APPROVAL_INPUT_VALIDATION"
        self.used_approvals = set()

    @property
    def capabilities(self):
        return {
            "streaming": "PROTOCOL_IMPLEMENTED_MODEL_NOT_TESTED",
            "tool_calling": "DECLARED" if self.configuration.tools_supported else "UNKNOWN",
            "structured_output": "DECLARED"
            if self.configuration.structured_output_supported
            else "UNKNOWN",
            "billing_safety": "UNKNOWN",
            "automatic_retries": 0,
            "model_fallback": False,
        }

    def _request(self, messages, tools, stream=False, schema=None):
        c = self.configuration
        if tools and not c.tools_supported:
            raise ProviderError("MODEL_TOOL_CAPABILITY_UNKNOWN")
        if schema is not None and not c.structured_output_supported:
            raise ProviderError("MODEL_SCHEMA_CAPABILITY_UNKNOWN")
        if len(messages) > MAX_REQUEST_MESSAGES or len(tools) > MAX_REQUEST_TOOLS:
            raise ProviderError("PROVIDER_REQUEST_LIMIT")
        if c.provider == "openai":
            from .openai_responses import ENDPOINT, request_body

            url = ENDPOINT
            body = request_body(c, messages, tools, stream, schema)
        elif c.provider == "gemini":
            method = "streamGenerateContent?alt=sse" if stream else "generateContent"
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                + quote(c.model, safe="")
                + ":"
                + method
            )
            contents, system, pending = [], [], {}
            for message in messages:
                role = message["role"]
                if role == "system":
                    system.append({"text": message["content"]})
                elif role == "tool":
                    call = pending.get(message.get("tool_call_id"))
                    if call is None or call["name"] != message["name"]:
                        raise ProviderError("PROVIDER_FUNCTION_RESPONSE_MISMATCH")
                    contents.append(
                        {
                            "role": "user",
                            "parts": [
                                {
                                    "functionResponse": {
                                        **({"id": call["id"]} if "id" in call else {}),
                                        "name": message["name"],
                                        "response": json.loads(message["content"]),
                                    }
                                }
                            ],
                        }
                    )
                elif role == "assistant" and message.get("continuation"):
                    continuation = copy.deepcopy(message["continuation"])
                    pending = {
                        p["functionCall"].get("id", "gemini_" + str(i)): p["functionCall"]
                        for i, p in enumerate(continuation.get("parts", []))
                        if "functionCall" in p
                    }
                    contents.append(continuation)
                else:
                    contents.append(
                        {
                            "role": "model" if role == "assistant" else "user",
                            "parts": [{"text": message["content"]}],
                        }
                    )
            body = {
                "contents": contents,
                "generationConfig": {"maxOutputTokens": c.max_output_tokens},
            }
            if system:
                body["systemInstruction"] = {"parts": system}
            if tools:
                body["tools"] = [
                    {
                        "functionDeclarations": [
                            {
                                "name": t["name"],
                                "description": t.get("description", ""),
                                "parametersJsonSchema": t["parameters"],
                            }
                            for t in tools
                        ]
                    }
                ]
            if schema:
                body["generationConfig"].update(
                    responseMimeType="application/json", responseJsonSchema=schema
                )
        else:
            url = self.endpoints[c.provider]
            converted = []
            for m in messages:
                value = {
                    k: copy.deepcopy(v) for k, v in m.items() if k not in ("continuation", "name")
                }
                if c.provider == "ollama":
                    value.pop("tool_call_id", None)
                    if m["role"] == "tool":
                        value["tool_name"] = m["name"]
                    for call in value.get("tool_calls", []):
                        call["function"]["arguments"] = (
                            json.loads(call["function"]["arguments"])
                            if isinstance(call["function"]["arguments"], str)
                            else call["function"]["arguments"]
                        )
                converted.append(value)
            body = {"model": c.model, "messages": converted, "stream": stream}
            if tools:
                body["tools"] = [{"type": "function", "function": tool} for tool in tools]
            if c.provider == "ollama":
                body["options"] = {"num_predict": c.max_output_tokens}
                if schema:
                    body["format"] = schema
            else:
                body["max_completion_tokens" if c.provider == "groq" else "max_tokens"] = (
                    c.max_output_tokens
                )
                if stream:
                    body["stream_options"] = {"include_usage": True}
                if schema:
                    body["response_format"] = {
                        "type": "json_schema",
                        "json_schema": {"name": "aah_response", "strict": True, "schema": schema},
                    }
                if c.provider == "openrouter":
                    # No paid provider fallback. Zero-price routes only, still not a billing guarantee.
                    body["provider"] = {
                        "allow_fallbacks": False,
                        "require_parameters": True,
                        "data_collection": "deny",
                        "max_price": {"prompt": 0, "completion": 0},
                    }
        payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        from .privacy import redact

        if redact(payload.decode()) != payload.decode():
            raise ProviderError("PROVIDER_SENSITIVE_PAYLOAD_DENIED")
        if len(payload) > c.max_request_bytes:
            raise ProviderError("PROVIDER_REQUEST_LIMIT")
        return url, payload

    def review(self, messages, tools, *, stream=False, schema=None):
        url, payload = self._request(messages, tools, stream, schema)
        from .openai_responses import cost_ceiling

        return {
            **(
                {
                    "max_cost_usd": str(cost_ceiling(self.configuration)),
                    "cost_basis": "FULL_400000_TOKEN_CONTEXT_PLUS_OUTPUT_AT_REVIEWED_STANDARD_PRICES",
                }
                if self.configuration.provider == "openai"
                else {}
            ),
            "operation": "LLM_REQUEST",
            "url": url,
            "method": "POST",
            "configuration_sha256": content_hash(self.configuration.model_dump(mode="json")),
            "payload_sha256": content_hash(json.loads(payload)),
            "payload_bytes_sha256": hashlib.sha256(payload).hexdigest(),
            "payload_bytes": len(payload),
            "payload": json.loads(payload),
            "max_output_tokens": self.configuration.max_output_tokens,
            "timeout_seconds": self.configuration.timeout_seconds,
            "max_response_bytes": self.configuration.max_response_bytes,
            "credential_reference": self.keys.get(self.configuration.provider),
            "files_transmitted": [],
            "cost_guarantee": "UNKNOWN",
            "retry": 0,
            "requests": 1,
        }

    def _authorized(self, messages, tools, approval, stream=False, schema=None):
        c = self.configuration
        if not c.network_enabled or (
            c.provider not in ("ollama", "openai") and not c.free_usage_confirmed
        ):
            raise ProviderError("PROVIDER_NETWORK_OR_FREE_USAGE_NOT_CONFIRMED")
        if c.provider == "openai":
            from .openai_responses import require_paid_review

            try:
                require_paid_review(c)
            except ValueError as error:
                raise ProviderError(str(error)) from None
            if len(self.used_approvals) >= c.max_daily_requests:
                raise ProviderError("PROVIDER_REQUEST_BUDGET_EXHAUSTED")
        if c.provider == "openrouter":
            matches = [r for r in c.free_model_allowlist if r.model == c.model]
            now = datetime.now(UTC)
            if len(matches) != 1 or not matches[0].reviewed_at <= now < matches[0].expires_at:
                raise ProviderError("PROVIDER_FREE_MODEL_REVIEW_REQUIRED")
            if len(self.used_approvals) >= matches[0].remaining_requests:
                raise ProviderError("PROVIDER_REVIEW_QUOTA_EXHAUSTED")
        review = self.review(messages, tools, stream=stream, schema=schema)
        approval.require(IntegrationAction.CONNECT, content_hash(review))
        if approval.approval_id in self.used_approvals:
            raise ProviderError("PROVIDER_APPROVAL_ALREADY_USED")
        headers = {"Content-Type": "application/json"}
        if c.provider in self.keys:
            self.failure_stage = "CREDENTIAL_LOAD"
            key = os.environ.get(self.keys[c.provider])
            if not key:
                raise ProviderError("PROVIDER_CREDENTIAL_MISSING")
            headers["x-goog-api-key" if c.provider == "gemini" else "Authorization"] = (
                key if c.provider == "gemini" else "Bearer " + key
            )
        self.used_approvals.add(approval.approval_id)
        url, payload = self._request(messages, tools, stream, schema)
        self.failure_stage = "HTTP_TRANSPORT"
        return self.transport.lines(url, payload, headers, c)

    def _decode(self, body, *, partial=False):
        c = self.configuration
        if c.provider == "openai":
            from .openai_responses import decode

            return decode(body, c)
        if c.provider == "gemini":
            if "error" in body:
                raise ProviderError("PROVIDER_API_ERROR")
            if body.get("promptFeedback", {}).get("blockReason"):
                raise ProviderError("PROVIDER_PROMPT_BLOCKED")
            candidates = body.get("candidates") or []
            if not candidates or len(candidates) != 1:
                raise ProviderError("PROVIDER_CANDIDATE_MISSING_OR_MULTIPLE")
            candidate = candidates[0]
            if candidate.get("finishReason") not in ("STOP", None):
                raise ProviderError("PROVIDER_INCOMPLETE_RESPONSE")
            if not partial and candidate.get("finishReason") != "STOP":
                raise ProviderError("PROVIDER_INCOMPLETE_RESPONSE")
            content = candidate.get("content", {})
            parts = content.get("parts", [])
            calls = [
                ModelToolCall(
                    call_id=p["functionCall"].get("id", "gemini_" + str(i)),
                    name=p["functionCall"]["name"],
                    arguments=p["functionCall"].get("args", {}),
                )
                for i, p in enumerate(parts)
                if "functionCall" in p
            ]
            usage = body.get("usageMetadata", {})
            text = "".join(p.get("text", "") for p in parts if not p.get("thought", False))
            if not partial and not text and not calls:
                raise ProviderError("PROVIDER_EMPTY_RESPONSE")
            total = usage.get("totalTokenCount")
            counts = [
                usage.get(k)
                for k in (
                    "promptTokenCount",
                    "candidatesTokenCount",
                    "thoughtsTokenCount",
                    "toolUsePromptTokenCount",
                    "totalTokenCount",
                )
            ]
            if any(v is not None and (type(v) is not int or v < 0) for v in counts):
                raise ProviderError("PROVIDER_USAGE_INVALID")
            if total is not None and total < sum(v for v in counts[:-1] if v is not None):
                raise ProviderError("PROVIDER_USAGE_INVALID")
            return ModelResponse(
                text=text,
                calls=tuple(calls),
                input_tokens=usage.get("promptTokenCount"),
                output_tokens=usage.get("candidatesTokenCount"),
                total_tokens=total,
                thinking_tokens=usage.get("thoughtsTokenCount"),
                continuation=content,
            )
        if c.provider == "ollama":
            message = body.get("message", {})
            usage = {
                "prompt_tokens": body.get("prompt_eval_count"),
                "completion_tokens": body.get("eval_count"),
            }
        else:
            if c.provider == "openrouter":
                if "error" in body:
                    raise ProviderError("PROVIDER_API_ERROR")
                if len(body.get("choices") or []) != 1:
                    raise ProviderError("PROVIDER_CANDIDATE_MISSING_OR_MULTIPLE")
                if body["choices"][0].get("finish_reason") not in ("stop", "tool_calls"):
                    raise ProviderError("PROVIDER_INCOMPLETE_RESPONSE")
            choice = body.get("choices", [{}])[0]
            if choice.get("finish_reason") not in ("stop", "tool_calls", None):
                raise ProviderError("PROVIDER_INCOMPLETE_RESPONSE")
            message, usage = choice.get("message", {}), body.get("usage") or {}
        calls = []
        for i, call in enumerate(message.get("tool_calls", [])):
            if c.provider == "openrouter" and not call.get("id"):
                raise ProviderError("PROVIDER_FUNCTION_ID_MISSING")
            args = call["function"].get("arguments", {})
            calls.append(
                ModelToolCall(
                    call_id=call.get("id", "local_" + str(i)),
                    name=call["function"]["name"],
                    arguments=json.loads(args) if isinstance(args, str) else args,
                )
            )
        if c.provider == "openrouter":
            if not message.get("content") and not calls:
                raise ProviderError("PROVIDER_EMPTY_RESPONSE")
            counts = [usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
            if any(v is not None and (type(v) is not int or v < 0) for v in counts):
                raise ProviderError("PROVIDER_USAGE_INVALID")
            if counts[2] is not None and counts[2] < sum(v for v in counts[:2] if v is not None):
                raise ProviderError("PROVIDER_USAGE_INVALID")
            if usage.get("cost") is not None and (
                type(usage["cost"]) not in (int, float) or usage["cost"] != 0
            ):
                raise ProviderError("PROVIDER_NONZERO_OR_INVALID_COST")
        return ModelResponse(
            text=message.get("content") or "",
            calls=tuple(calls),
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
        )

    def complete(self, messages, tools, *, approval, schema=None):
        self.failure_stage = "APPROVAL_INPUT_VALIDATION"
        try:
            raw = b"".join(self._authorized(messages, tools, approval, schema=schema))
            if len(raw) > self.configuration.max_response_bytes:
                raise ProviderError("PROVIDER_RESPONSE_LIMIT")
            self.failure_stage = "JSON_PARSE"
            body = json.loads(raw)
            self.failure_stage = "RESPONSE_SCHEMA_VALIDATION"
            result = self._decode(body)
            if schema is not None:
                # Structured wire response is still untrusted: callers validate against their contract.
                validate_structured(json.loads(result.text), schema)
            return result
        except (ValueError, KeyError, TypeError, IndexError) as error:
            # Match only our fixed validation codes, never expose arbitrary exception text.
            code = error.args[0] if type(error) is ValueError and error.args else None
            if code in (
                "OPENAI_RESPONSE_INCOMPLETE",
                "OPENAI_MESSAGE_INCOMPLETE",
                "OPENAI_FUNCTION_INCOMPLETE",
            ):
                raise ProviderError(
                    "PROVIDER_RESPONSE_INVALID", category="RESPONSE_INCOMPLETE"
                ) from None
            if code in ("OPENAI_INPUT_BUDGET_EXCEEDED", "OPENAI_OUTPUT_BUDGET_EXCEEDED"):
                self.failure_stage = "TOKEN_COST_VALIDATION"
                raise ProviderError(
                    "PROVIDER_RESPONSE_INVALID", category="TOKEN_BUDGET_EXCEEDED"
                ) from None
            raise ProviderError("PROVIDER_RESPONSE_INVALID") from None

    def stream(self, messages, tools, *, approval):
        """Bounded wire streaming; progress only until a complete response passes validation.

        Prevent partial tool JSON execution and split-secret display. No hidden retry.
        """
        total, text, calls, usage, contents, finished = 0, "", {}, {}, [], False
        finish_reason = None
        openai_result = None
        try:
            for line in self._authorized(messages, tools, approval, stream=True):
                total += len(line)
                if total > self.configuration.max_response_bytes:
                    raise ProviderError("PROVIDER_RESPONSE_LIMIT")
                line = line.strip()
                if not line or line.startswith(b":"):
                    continue
                if line == b"data: [DONE]":
                    if self.configuration.provider not in ("groq", "openrouter"):
                        raise ProviderError("PROVIDER_STREAM_UNEXPECTED_TERMINATOR")
                    finished = True
                    continue
                if self.configuration.provider != "ollama":
                    if not line.startswith(b"data:"):
                        continue
                    line = line[5:].lstrip()
                body = json.loads(line)
                if "error" in body:
                    raise ProviderError("PROVIDER_STREAM_ERROR")
                if self.configuration.provider == "openai":
                    if finished:
                        raise ProviderError("PROVIDER_STREAM_AFTER_COMPLETION")
                    if body.get("type") in ("error", "response.failed", "response.incomplete"):
                        raise ProviderError("PROVIDER_STREAM_ERROR")
                    if body.get("type") == "response.completed":
                        openai_result = self._decode(body["response"])
                        finished = True
                elif self.configuration.provider == "gemini":
                    part = self._decode(body, partial=True)
                    text += part.text
                    contents.extend((part.continuation or {}).get("parts", []))
                    for call in part.calls:
                        calls[len(calls)] = call.model_dump(mode="json")
                    usage = body.get("usageMetadata", usage)
                    finished |= body.get("candidates", [{}])[0].get("finishReason") == "STOP"
                elif self.configuration.provider == "ollama":
                    message = body.get("message", {})
                    text += message.get("content", "")
                    for call in message.get("tool_calls", []):
                        calls[len(calls)] = call
                    if body.get("done"):
                        usage = body
                        finished = True
                else:
                    usage = body.get("usage") or usage
                    choice = body.get("choices") or []
                    delta = choice[0].get("delta", {}) if choice else {}
                    if choice and choice[0].get("finish_reason") is not None:
                        finish_reason = choice[0]["finish_reason"]
                    if choice and choice[0].get("finish_reason") not in (
                        None,
                        "stop",
                        "tool_calls",
                    ):
                        raise ProviderError("PROVIDER_INCOMPLETE_RESPONSE")
                    text += delta.get("content") or ""
                    for call in delta.get("tool_calls", []):
                        row = calls.setdefault(
                            call["index"], {"id": "", "function": {"name": "", "arguments": ""}}
                        )
                        row["id"] += call.get("id", "")
                        for name in ("name", "arguments"):
                            row["function"][name] += call.get("function", {}).get(name, "")
                yield {"type": "progress", "received_bytes": total}
            if not finished:
                raise ProviderError("PROVIDER_STREAM_INCOMPLETE")
            if self.configuration.provider == "openrouter" and finish_reason is None:
                raise ProviderError("PROVIDER_STREAM_INCOMPLETE")
            if self.configuration.provider == "openai":
                result = openai_result
            elif self.configuration.provider == "gemini":
                result = self._decode(
                    {
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": contents},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": usage,
                    }
                )
            elif self.configuration.provider == "ollama":
                result = self._decode(
                    {**usage, "message": {"content": text, "tool_calls": list(calls.values())}}
                )
            else:
                result = self._decode(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": text,
                                    "tool_calls": [calls[k] for k in sorted(calls)],
                                },
                                "finish_reason": "tool_calls" if calls else "stop",
                            }
                        ],
                        "usage": usage,
                    }
                )
            yield {"type": "response", "response": result}
        except (ValueError, KeyError, TypeError, IndexError):
            raise ProviderError("PROVIDER_RESPONSE_INVALID") from None


def validate_structured(value, schema, depth=0):
    """Deliberately small JSON Schema subset; unsupported schemas fail closed."""
    supported = {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "description",
        "title",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    }
    if depth > 16 or not isinstance(schema, dict) or set(schema) - supported:
        raise ProviderError("PROVIDER_SCHEMA_UNSUPPORTED")
    kind = schema.get("type")
    types = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "null": type(None),
    }
    if (
        kind not in types
        or not isinstance(value, types[kind])
        or (kind in ("integer", "number") and isinstance(value, bool))
    ):
        raise ProviderError("PROVIDER_SCHEMA_MISMATCH")
    if "enum" in schema and value not in schema["enum"]:
        raise ProviderError("PROVIDER_SCHEMA_MISMATCH")
    if kind == "object":
        props = schema.get("properties", {})
        if not set(schema.get("required", [])) <= set(value) or (
            schema.get("additionalProperties") is False and set(value) - set(props)
        ):
            raise ProviderError("PROVIDER_SCHEMA_MISMATCH")
        for name, field in value.items():
            if name in props:
                validate_structured(field, props[name], depth + 1)
    elif kind == "array":
        if "items" not in schema:
            raise ProviderError("PROVIDER_SCHEMA_UNSUPPORTED")
        for field in value:
            validate_structured(field, schema["items"], depth + 1)
    for low, high, size in [
        ("minimum", "maximum", value if kind in ("integer", "number") else None),
        ("minLength", "maxLength", len(value) if kind == "string" else None),
        ("minItems", "maxItems", len(value) if kind == "array" else None),
    ]:
        if size is not None and (
            (low in schema and size < schema[low]) or (high in schema and size > schema[high])
        ):
            raise ProviderError("PROVIDER_SCHEMA_MISMATCH")
