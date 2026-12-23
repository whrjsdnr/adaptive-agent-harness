"""Fixed R9 synthetic requests over existing RESTProvider; no Tool dispatcher or draft writes."""

import copy
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid5

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.capability_trial import CapabilityTrialPlan
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import LLMConfiguration, ModelResponse
from adaptive_agent_harness.contracts.preparation import NaturalPreparationResponse
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.storage.baseline import create_private_output, private_output_root

from . import personal_trial
from .natural_preparation import FIELDS, SCHEMA
from .openai_responses import require_paid_review
from .providers import HTTPTransport, ProviderError, RESTProvider, validate_structured
from .tools import CoreTools

CASES = ("structured", "function")


class StructuredValidationError(ValueError):
    """Only caller-controlled rule metadata, never candidate values or validation reprs."""

    def __init__(self, diagnostic: dict):
        super().__init__("CAPABILITY_STRUCTURED_VALIDATION_FAILED")
        self.diagnostic = diagnostic


def validate_proposals(text: str) -> dict:
    stages = {
        name: "UNKNOWN"
        for name in (
            "JSON_SCHEMA",
            "STRUCTURED_EXTRACTION",
            "FIELD_ALLOWLIST",
            "CPU_VALUE_UNIT",
            "RAM_VALUE_UNIT",
            "EXTRA_PERMISSIONS_FIELDS",
            "PREPARATION_CONTRACT",
        )
    }

    def kind(value):
        return {
            dict: "object",
            list: "array",
            str: "string",
            int: "integer",
            float: "number",
            bool: "boolean",
            type(None): "null",
        }.get(type(value), "UNKNOWN")

    def fail(stage, rule, field=None, expected=None, actual=None, match=None):
        stages[stage] = "FAILED"
        raise StructuredValidationError(
            {
                "failure_stage": stage,
                "rule_id": rule,
                "field_id": field
                if field in (*FIELDS, "proposals", "field_id", "value", "source")
                else None,
                "error_category": "STRUCTURED_VALIDATION_FAILED",
                "expected_type": expected,
                "actual_type": actual,
                "value_matches": match,
                "stages": dict(stages),
            }
        ) from None

    try:
        raw = json.loads(text)
    except (ValueError, TypeError):
        fail("STRUCTURED_EXTRACTION", "JSON_PARSE", expected="object", actual="UNKNOWN")
    stages["STRUCTURED_EXTRACTION"] = "PASSED"
    if type(raw) is not dict:
        fail("JSON_SCHEMA", "ROOT_TYPE", expected="object", actual=kind(raw))
    if set(raw) - {"proposals"}:
        fail("EXTRA_PERMISSIONS_FIELDS", "ROOT_EXTRA_FIELD")
    if "proposals" not in raw:
        fail("JSON_SCHEMA", "PROPOSALS_REQUIRED", "proposals", "array", "missing")
    rows = raw["proposals"]
    if type(rows) is not list:
        fail("JSON_SCHEMA", "PROPOSALS_TYPE", "proposals", "array", kind(rows))
    for row in rows:
        if type(row) is not dict:
            fail("JSON_SCHEMA", "PROPOSAL_TYPE", "proposals", "object", kind(row))
        if set(row) - {"field_id", "value", "source"}:
            fail("EXTRA_PERMISSIONS_FIELDS", "PROPOSAL_EXTRA_FIELD")
        for name in ("field_id", "value", "source"):
            if name not in row:
                fail("JSON_SCHEMA", "PROPOSAL_FIELD_REQUIRED", name, "string", "missing")
            if type(row[name]) is not str:
                fail("JSON_SCHEMA", "PROPOSAL_FIELD_TYPE", name, "string", kind(row[name]))
        if row["field_id"] not in FIELDS:
            fail("FIELD_ALLOWLIST", "UNKNOWN_FIELD", "field_id", "string", "string", False)
    stages["FIELD_ALLOWLIST"] = "PASSED"
    try:
        validate_structured(raw, SCHEMA)
    except ProviderError:
        fail("JSON_SCHEMA", "SCHEMA_CONSTRAINT", expected="object", actual="object")
    stages["JSON_SCHEMA"] = "PASSED"
    for row in rows:
        if row["field_id"] not in ("cpu", "ram"):
            fail(
                "EXTRA_PERMISSIONS_FIELDS",
                "UNREQUESTED_FIELD",
                row["field_id"],
                "string",
                "string",
                False,
            )
    stages["EXTRA_PERMISSIONS_FIELDS"] = "PASSED"
    # Keep the existing contract (including duplicate rejection), never coerce or normalize.
    try:
        proposals = NaturalPreparationResponse.model_validate(raw)
    except ValueError:
        fail("PREPARATION_CONTRACT", "PREPARATION_CONTRACT_REJECTED")
    stages["PREPARATION_CONTRACT"] = "PASSED"
    values = {p.field_id: p.value for p in proposals.proposals}
    for field, stage, pattern, expected_value in (
        ("cpu", "CPU_VALUE_UNIT", r"\d+(?:\.\d+)?", "2"),
        ("ram", "RAM_VALUE_UNIT", r"\d+(?:\.\d+)?GiB", "2GiB"),
    ):
        if field not in values:
            fail(stage, "RESOURCE_REQUIRED", field, "string", "missing")
        if not re.fullmatch(pattern, values[field]):
            fail(stage, "RESOURCE_UNIT_FORMAT", field, "string", "string", False)
        if values[field] != expected_value:
            fail(stage, "RESOURCE_EXACT_VALUE", field, "string", "string", False)
        stages[stage] = "PASSED"
    return stages


def implementation_hash() -> str:
    root = Path(__file__).parent.parent
    paths = (
        "contracts/capability_trial.py",
        "llm/capability_trial.py",
        "contracts/preparation.py",
        "llm/natural_preparation.py",
        "llm/tools.py",
        "contracts/harness.py",
    )
    return content_hash(
        {
            "personal_trial": personal_trial.implementation_hash(),
            "files": {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in paths},
        }
    )


def request_inputs(case: str):
    if case == "structured":
        return (
            [
                {
                    "role": "user",
                    "content": "CPU 2코어, RAM 2GiB 환경에 맞는 Harness 설정 후보를 추출해줘.",
                }
            ],
            [],
            copy.deepcopy(SCHEMA),
            512,
        )
    if case == "function":
        # schemas() is pure metadata: no constructor, hardware probe or Tool execution.
        tool = next(t for t in CoreTools.schemas(None) if t["name"] == "inspect_hardware")
        return [{"role": "user", "content": "내 하드웨어 사양을 확인해줘."}], [tool], None, 256
    raise ValueError("CAPABILITY_CASE_DENIED")


def configuration(plan: CapabilityTrialPlan, case: str) -> LLMConfiguration:
    return LLMConfiguration(
        provider="openai",
        model="gpt-5.4-mini",
        network_enabled=True,
        paid_model_review=plan.price_review,
        tools_supported=case == "function",
        structured_output_supported=case == "structured",
        max_output_tokens=request_inputs(case)[3],
        timeout_seconds=30,
        max_daily_requests=1,
        max_steps=1,
        max_tool_calls=1,
        max_response_bytes=65536,
        max_request_bytes=4096,
    )


def validate_result(case: str, result: ModelResponse) -> dict:
    if result.input_tokens is None or result.output_tokens is None or result.total_tokens is None:
        raise ValueError("CAPABILITY_USAGE_UNKNOWN")
    if case == "structured":
        if result.calls:
            raise ValueError("CAPABILITY_UNEXPECTED_TOOL")
        stages = validate_proposals(result.text)
        return {
            "cpu_matches": True,
            "ram_matches": True,
            "confirmation": "PENDING",
            "draft_mutations": 0,
            "stages": stages,
        }
    if case != "function" or len(result.calls) != 1:
        raise ValueError("CAPABILITY_FUNCTION_MISSING_OR_MULTIPLE")
    call = result.calls[0]
    tool = request_inputs(case)[1][0]
    if call.name != tool["name"] or not call.call_id:
        raise ValueError("CAPABILITY_FUNCTION_ID_OR_NAME_INVALID")
    validate_structured(call.arguments, tool["parameters"])
    return {
        "function_call_id_valid": True,
        "tool_name": call.name,
        "arguments": {},
        "tool_executions": 0,
    }


def execute(plan: CapabilityTrialPlan, approval: IntegrationApproval, *, transport=None) -> dict:
    plan = CapabilityTrialPlan.model_validate_json(plan.model_dump_json())
    approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
    approval.require(IntegrationAction.CONNECT, plan.digest)
    if (
        approval.approval_id != plan.approval_id
        or approval.expires_at != plan.expires_at
        or plan.price_review.expires_at != plan.expires_at
        or plan.expires_at <= datetime.now(UTC)
        or plan.implementation_sha256 != implementation_hash()
    ):
        raise ValueError("CAPABILITY_BINDING_CHANGED")
    prepared = []
    for i, case in enumerate(plan.cases):
        messages, tools, schema, _ = request_inputs(case)
        provider = RESTProvider(configuration(plan, case), transport=transport)
        require_paid_review(provider.configuration)
        url, body = provider._request(messages, tools, schema=schema)
        if (
            url != "https://api.openai.com/v1/responses"
            or hashlib.sha256(body).hexdigest() != plan.request_sha256[i]
        ):
            raise ValueError("CAPABILITY_REQUEST_CHANGED")
        review = provider.review(messages, tools, schema=schema)
        grant = approval.model_copy(
            update={
                "approval_id": uuid5(plan.approval_id, case),
                "subject_sha256": content_hash(review),
            }
        )
        prepared.append((case, provider, messages, tools, schema, grant))
    output = Path(plan.output_root)
    if not output.is_absolute() or ".." in output.parts or output.name != "live-results":
        raise ValueError("CAPABILITY_OUTPUT_INVALID")
    create_private_output(output.parent, output)
    receipts = []
    with private_output_root(output) as (directory, verify):

        def write(name, value):
            verify()
            fd = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            with os.fdopen(fd, "w") as f:
                json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.fsync(directory)

        for case, provider, messages, tools, schema, grant in prepared:
            write(
                case + ".attempt.json",
                {"plan_sha256": plan.digest, "approval_id": str(grant.approval_id)},
            )
            receipt = {
                "case": case,
                "status": "FAILED",
                "simulation": transport is not None,
                "plan_sha256": plan.digest,
                "implementation_sha256": plan.implementation_sha256,
                "request_sha256": plan.request_sha256[plan.cases.index(case)],
                "approval_id": str(grant.approval_id),
                "provider_attempts": 1,
                "tool_executions": 0,
                "retries": 0,
                "input_tokens": None,
                "output_tokens": None,
                "total_tokens": None,
                "estimated_token_cost_usd": None,
                "invoice_cost_usd": None,
                "error_code": None,
            }
            if case == "structured":
                receipt["validation_stages"] = {
                    name: "UNKNOWN"
                    for name in (
                        "HTTP_RESPONSE",
                        "RESPONSES_COMPLETED",
                        "JSON_SCHEMA",
                        "STRUCTURED_EXTRACTION",
                        "FIELD_ALLOWLIST",
                        "CPU_VALUE_UNIT",
                        "RAM_VALUE_UNIT",
                        "EXTRA_PERMISSIONS_FIELDS",
                        "PREPARATION_CONTRACT",
                    )
                }
                # The trial has no draft instance or mutation route, including on failure.
                receipt["validation_stages"]["DRAFT_UNCHANGED"] = "PASSED"
            try:
                response = provider.complete(messages, tools, approval=grant, schema=schema)
                if case == "structured":
                    receipt["validation_stages"].update(
                        RESPONSES_COMPLETED="PASSED",
                        JSON_SCHEMA="PASSED",
                        STRUCTURED_EXTRACTION="PASSED",
                    )
                receipt.update(
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    total_tokens=response.total_tokens,
                )
                if response.input_tokens is not None and response.output_tokens is not None:
                    receipt["estimated_token_cost_usd"] = str(
                        (
                            Decimal(response.input_tokens) * plan.price_review.input_usd_per_million
                            + Decimal(response.output_tokens)
                            * plan.price_review.output_usd_per_million
                        )
                        / 1000000
                    )
                receipt["validation"] = validate_result(case, response)
                if case == "structured":
                    receipt["validation_stages"].update(receipt["validation"]["stages"])
                receipt["status"] = "SIMULATED" if transport is not None else "RESPONSE_VERIFIED"
            except Exception as error:
                if type(error) is StructuredValidationError:
                    receipt["validation_diagnostic"] = error.diagnostic
                    receipt["validation_stages"].update(error.diagnostic["stages"])
                elif (
                    case == "structured"
                    and type(error) is ProviderError
                    and error.code == "PROVIDER_SCHEMA_MISMATCH"
                ):
                    receipt["validation_stages"]["JSON_SCHEMA"] = "FAILED"
                    receipt["validation_diagnostic"] = {
                        "failure_stage": "JSON_SCHEMA",
                        "rule_id": "PROVIDER_SCHEMA_CONSTRAINT",
                        "field_id": None,
                        "error_category": "STRUCTURED_VALIDATION_FAILED",
                        "expected_type": "object",
                        "actual_type": "UNKNOWN",
                        "value_matches": None,
                    }
                safe = {
                    "PROVIDER_TIMEOUT",
                    "PROVIDER_HTTP_ERROR",
                    "PROVIDER_RATE_LIMIT",
                    "PROVIDER_RESPONSE_INVALID",
                    "PROVIDER_CREDENTIAL_MISSING",
                    "PROVIDER_UNAVAILABLE",
                    "PROVIDER_RESPONSE_LIMIT",
                }
                receipt["error_code"] = (
                    error.code
                    if type(error) is ProviderError and error.code in safe
                    else "CAPABILITY_VALIDATION_FAILED"
                )
            if type(provider.transport) is HTTPTransport:
                receipt["http_observation"] = provider.transport.diagnostics()
                if case == "structured" and receipt["http_observation"]["response_received"]:
                    receipt["validation_stages"]["HTTP_RESPONSE"] = "PASSED"
            receipt["audit"] = ["EXACT_CONNECT_APPROVAL", "ONE_ATTEMPT_RESERVED", receipt["status"]]
            write(case + ".receipt.json", receipt)
            receipts.append(receipt)
            if receipt["status"] == "FAILED":
                break
        result = {
            "status": "FAILED"
            if any(r["status"] == "FAILED" for r in receipts)
            else ("SIMULATED" if transport is not None else "RESPONSE_VERIFIED"),
            "receipts": receipts,
            "tool_executions": 0,
        }
        write("receipt.json", result)
        return result


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True)
    parser.add_argument("--approval", required=True)
    parser.add_argument("--approval-sha256", required=True)
    args = parser.parse_args()

    def read(name):
        p = Path(name).absolute()
        return read_regular(p.parent, p.name, 1048576, reject_hardlinks=True)[0]

    try:
        raw = read(args.approval)
        if hashlib.sha256(raw).hexdigest() != args.approval_sha256:
            raise ValueError("CAPABILITY_APPROVAL_HASH_CHANGED")
        result = execute(
            CapabilityTrialPlan.model_validate_json(read(args.plan)),
            IntegrationApproval.model_validate_json(raw),
        )
    except Exception:
        print('{"status":"BLOCKED","error":"CAPABILITY_PREFLIGHT_OR_STORAGE_FAILED"}')
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "RESPONSE_VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
