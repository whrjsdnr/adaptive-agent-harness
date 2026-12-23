"""Offline-only Gemini review preparation. This module has no execution entrypoint."""

import hashlib
import json
from pathlib import Path

from adaptive_agent_harness.contracts.llm import LLMConfiguration

from .providers import RESTProvider


def validation_review(output_root: Path) -> dict:
    """Fix three harmless requests; account cost/quota remain blocking unknowns."""
    config = LLMConfiguration(
        provider="gemini",
        model="gemini-3.5-flash-lite",
        network_enabled=False,
        free_usage_confirmed=False,
        tools_supported=True,
        structured_output_supported=True,
        max_output_tokens=256,
        timeout_seconds=30,
        max_daily_requests=3,
        max_steps=3,
        max_session_tokens=8192,
        max_session_seconds=120,
        max_request_bytes=16384,
        max_response_bytes=65536,
    )
    provider = RESTProvider(config)
    schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["ok"]}},
        "required": ["status"],
        "additionalProperties": False,
    }
    tool = {
        "name": "inspect_hardware",
        "description": "Request read-only hardware metadata; execution requires separate approval.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    cases = [
        ("korean_text", "한국어로 '안녕하세요' 한 문장만 답하세요.", True, None, []),
        ("structured_json", 'JSON 객체 {"status":"ok"}만 반환하세요.', False, schema, []),
        (
            "readonly_tool_call",
            "inspect_hardware 도구를 빈 인수로 한 번 요청하세요. 실행하지 마세요.",
            False,
            None,
            [tool],
        ),
    ]
    requests = []
    for name, prompt, stream, response_schema, tools in cases:
        messages = [{"role": "user", "content": prompt}]
        review = provider.review(messages, tools, stream=stream, schema=response_schema)
        requests.append(
            {
                "scenario": name,
                "max_attempts": 1,
                "messages": messages,
                "tools": tools,
                "response_schema": response_schema,
                "stream": stream,
                "review": review,
                "wire_body_utf8": json.dumps(
                    review["payload"], ensure_ascii=False, allow_nan=False
                ),
                "expected": "NONEMPTY_KOREAN_TEXT"
                if stream
                else (
                    "SCHEMA_VALID_JSON"
                    if response_schema
                    else "ONE_inspect_hardware_EMPTY_ARGUMENTS"
                ),
            }
        )
    root = Path(__file__).parent.parent
    implementation = sorted((root / "llm").glob("*.py")) + [
        root / "contracts/llm.py",
        root / "contracts/integration.py",
        root / "interactive_cli.py",
    ]
    return {
        "schema_version": "phase9b-gemini-review:v1",
        "status": "BLOCKED_NOT_EXECUTABLE",
        "execution_authorized": False,
        "configuration": config.model_dump(mode="json"),
        "requests": requests,
        "limits": {
            "requests": 3,
            "retries": 0,
            "redirects": 0,
            "output_tokens": 768,
            "total_response_bytes": 196608,
            "total_seconds": 120,
        },
        "billing": {
            "documented_free_tier_input_output_usd": 0,
            "account_tier": "UNKNOWN",
            "remaining_quota": "UNKNOWN",
            "actual_request_cost_usd": None,
            "paid_fallback": False,
        },
        "credential": {
            "environment_variable": "GEMINI_API_KEY",
            "header": "x-goog-api-key",
            "query_key": False,
            "authentication_attempted": False,
            "redaction_may_read_environment_values": True,
        },
        "files_transmitted": [],
        "actual_tool_execution_authorized": False,
        "function_response_followup_requests": 0,
        "output_root": str(output_root.absolute()),
        "output_root_created": False,
        "implementation_sha256": {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in implementation
        },
        "blockers": [
            "ACCOUNT_FREE_TIER_AND_BILLING_STATUS_UNVERIFIED",
            "PROJECT_REMAINING_RPM_TPM_RPD_UNVERIFIED",
            "DATA_POLICY_ACCEPTANCE_REQUIRED",
            "NEW_EXACT_EXECUTION_APPROVAL_REQUIRED",
        ],
        "failure_policy": "First unexpected error, unknown usage, timeout, 429 or invalid response stops remaining requests; no retry.",
        "cleanup": "Close HTTP handles; preserve redacted receipts, payload hashes and usage; never persist keys or raw error bodies.",
        "next_step": "After account checks, regenerate network configuration and expiring IntegrationApproval for each exact review; this BLOCKED file is not an approval.",
    }
