"""Exact Personal trial gate around the existing Responses adapter. No automatic approval."""

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import LLMConfiguration
from adaptive_agent_harness.contracts.personal_llm_trial import PersonalLLMTrial
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.storage.baseline import create_private_output, private_output_root

from .openai_responses import require_paid_review
from .providers import HTTPTransport, ProviderError, RESTProvider, error_category

PROMPT = "연결 확인용 합성 요청입니다. 한국어로 짧게 인사 한 문장만 답하세요."


def policy_hash() -> str:
    path = Path(__file__).parent.parent / "contracts/personal_llm_trial.py"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def implementation_hash() -> str:
    root = Path(__file__).parent.parent
    names = [
        "llm/personal_trial.py",
        "contracts/personal_llm_trial.py",
        "contracts/llm.py",
        "contracts/base.py",
        "contracts/integration.py",
        "llm/providers.py",
        "llm/openai_responses.py",
        "llm/privacy.py",
        "harness/_utils.py",
        "storage/baseline.py",
    ]
    return content_hash({n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in names})


def configuration(plan: PersonalLLMTrial) -> LLMConfiguration:
    return LLMConfiguration(
        provider="openai",
        model=plan.model,
        network_enabled=True,
        max_output_tokens=128,
        timeout_seconds=30,
        max_daily_requests=1,
        max_steps=1,
        max_tool_calls=1,
        max_response_bytes=65536,
        max_request_bytes=1024,
        paid_model_review=plan.price_review,
    )


def execute_trial(plan: PersonalLLMTrial, approval: IntegrationApproval, *, transport=None) -> dict:
    plan = PersonalLLMTrial.model_validate_json(plan.model_dump_json())
    approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
    approval.require(IntegrationAction.CONNECT, plan.digest)
    if (
        approval.approval_id != plan.approval_id
        or approval.expires_at != plan.expires_at
        or plan.expires_at <= datetime.now(UTC)
        or plan.price_review.expires_at != plan.expires_at
    ):
        raise ValueError("TRIAL_APPROVAL_BINDING_MISMATCH")
    if plan.implementation_sha256 != implementation_hash() or plan.policy_sha256 != policy_hash():
        raise ValueError("TRIAL_IMPLEMENTATION_OR_POLICY_CHANGED")
    c = configuration(plan)
    # Keep the existing price freshness/token estimate guard. No invoice/credit lookup.
    require_paid_review(c)
    provider = RESTProvider(c, transport=transport)
    messages = [{"role": "user", "content": PROMPT}]
    url, raw = provider._request(messages, [])
    if (
        url != plan.endpoint
        or len(raw) != plan.body_bytes
        or hashlib.sha256(raw).hexdigest() != plan.body_sha256
    ):
        raise ValueError("TRIAL_REQUEST_CHANGED")
    review = provider.review(messages, [])
    # The outer approval binds this derived request, policy, output and one-attempt scope.
    request_approval = approval.model_copy(update={"subject_sha256": content_hash(review)})
    output = Path(plan.output_root)
    if not output.is_absolute() or ".." in output.parts or output.name != "live-results":
        raise ValueError("TRIAL_OUTPUT_INVALID")
    # Exclusive new directory is also a durable attempt guard, including crashes before marker.
    create_private_output(output.parent, output)
    with private_output_root(output) as (directory, verify):

        def write(name, value):
            verify()
            fd = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)

        write(
            "attempt.json", {"plan_sha256": plan.digest, "approval_id": str(approval.approval_id)}
        )
        result = {
            "status": "FAILED",
            "simulation": transport is not None,
            "plan_sha256": plan.digest,
            "approval_id": str(approval.approval_id),
            "provider_attempts": 0,
            "http_status": None,
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "estimated_token_cost_usd": None,
            "invoice_cost_usd": None,
            "error_code": None,
            "request_sha256": plan.body_sha256,
            "implementation_sha256": plan.implementation_sha256,
            "failure_stage": None,
            "error_category": None,
            "http_observation": None,
            "transmission_attempted": None,
            "response_received": None,
            "retries": 0,
            "execution_marker_present": True,
        }
        stage = "PROVIDER_CALL"
        try:
            verify()
            result["provider_attempts"] = 1
            response = provider.complete(messages, [], approval=request_approval)
            stage = "TOKEN_COST_VALIDATION"
            result.update(
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                total_tokens=response.total_tokens,
            )
            if response.input_tokens is not None and response.output_tokens is not None:
                result["estimated_token_cost_usd"] = str(
                    (
                        Decimal(response.input_tokens) * plan.price_review.input_usd_per_million
                        + Decimal(response.output_tokens) * plan.price_review.output_usd_per_million
                    )
                    / Decimal(1000000)
                )
            if response.input_tokens is None or response.output_tokens is None:
                raise ValueError("TRIAL_USAGE_UNKNOWN")
            stage = "OUTPUT_VALIDATION"
            if response.calls or not re.search("[가-힣]", response.text):
                raise ValueError("TRIAL_OUTPUT_VALIDATION_FAILED")
            result.update(
                status="SIMULATED" if transport is not None else "RESPONSE_VERIFIED",
                korean_text_verified=True,
            )
        except Exception as error:
            # Arbitrary transport/provider errors may contain credentials; never persist them.
            safe = {
                "PROVIDER_TIMEOUT",
                "PROVIDER_HTTP_ERROR",
                "PROVIDER_RATE_LIMIT",
                "PROVIDER_RESPONSE_LIMIT",
                "PROVIDER_RESPONSE_INVALID",
                "PROVIDER_CREDENTIAL_MISSING",
                "PROVIDER_UNAVAILABLE",
                "PROVIDER_REDIRECT_DENIED",
                "PROVIDER_RESPONSE_INCOMPLETE",
                "PROVIDER_TOKEN_BUDGET_EXCEEDED",
            }
            result["error_code"] = (
                error.code
                if type(error) is ProviderError and error.code in safe
                else "TRIAL_REQUEST_OR_VALIDATION_FAILED"
            )
            result["failure_stage"] = provider.failure_stage if stage == "PROVIDER_CALL" else stage
            result["error_category"] = error_category(result["error_code"])
            if type(error) is ProviderError and error.category:
                result["error_category"] = error.category
            if stage == "OUTPUT_VALIDATION":
                result["error_category"] = "OUTPUT_VALIDATION_FAILED"
                result["error_code"] = "TRIAL_OUTPUT_VALIDATION_FAILED"
            elif stage == "TOKEN_COST_VALIDATION":
                result["error_code"] = "TRIAL_USAGE_UNKNOWN"
        if type(provider.transport) is HTTPTransport:
            observation = provider.transport.diagnostics()
            result["http_observation"] = observation
            result["http_status"] = observation["http_status"]
            result["transmission_attempted"] = observation["transmission_attempted"]
            result["response_received"] = observation["response_received"]
            if result["status"] == "FAILED" and observation["error_category"]:
                result["error_category"] = observation["error_category"]
                result["failure_stage"] = observation["stage"]
        result["audit"] = [
            "EXACT_PERSONAL_COST_AND_CONNECT_APPROVAL",
            "ONE_ATTEMPT_RESERVED",
            result["status"],
        ]
        write("receipt.json", result)
        return result


def execute_files(plan_path: str, approval_path: str, approval_sha256: str) -> dict:
    def read(path):
        p = Path(path).absolute()
        return read_regular(p.parent, p.name, 1048576, reject_hardlinks=True)[0]

    raw = read(approval_path)
    if hashlib.sha256(raw).hexdigest() != approval_sha256:
        raise ValueError("TRIAL_APPROVAL_HASH_MISMATCH")
    return execute_trial(
        PersonalLLMTrial.model_validate_json(read(plan_path)),
        IntegrationApproval.model_validate_json(raw),
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Exactly approved Personal synthetic trial only")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--approval", required=True)
    parser.add_argument("--approval-sha256", required=True)
    args = parser.parse_args()
    try:
        result = execute_files(args.plan, args.approval, args.approval_sha256)
    except Exception:
        print(json.dumps({"status": "BLOCKED", "error": "TRIAL_PREFLIGHT_OR_PERSISTENCE_FAILED"}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "RESPONSE_VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
