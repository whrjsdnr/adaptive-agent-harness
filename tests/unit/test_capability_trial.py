"""R9 synthetic cases, no external requests, no Tool dispatch or draft mutation."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from tests.unit.test_openai_responses import response

from adaptive_agent_harness.contracts.capability_trial import CapabilityTrialPlan
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import PaidModelReview
from adaptive_agent_harness.llm import capability_trial as trial
from adaptive_agent_harness.llm.providers import RESTProvider
from adaptive_agent_harness.llm.tools import CoreTools


def proposals(**values):
    return {
        "proposals": [
            {"field_id": k, "value": v, "source": "LLM_PROPOSED"} for k, v in values.items()
        ]
    }


def function(name="inspect_hardware", arguments="{}", call_id="call_fixture"):
    return response(
        calls=[{"type": "function_call", "name": name, "call_id": call_id, "arguments": arguments}]
    )


class Sequence:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def lines(self, url, payload, headers, config):
        self.calls.append(json.loads(payload))
        body = self.replies[len(self.calls) - 1]
        if isinstance(body, Exception):
            raise body
        yield json.dumps(body).encode()


@pytest.fixture
def scope(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-sensitive-only")

    def denied(*args, **kwargs):
        raise AssertionError("Tool execution forbidden")

    monkeypatch.setattr(CoreTools, "execute", denied, raising=False)
    now = datetime.now(UTC)
    price = PaidModelReview(
        evidence_sha256="a" * 64,
        reviewed_at=now,
        expires_at=now + timedelta(hours=1),
        input_usd_per_million=".75",
        output_usd_per_million="4.50",
        max_request_usd=".31",
    )
    p = CapabilityTrialPlan(
        approval_id=uuid4(),
        expires_at=price.expires_at,
        price_review=price,
        implementation_sha256=trial.implementation_hash(),
        request_sha256=("a" * 64, "b" * 64),
        output_root=str(tmp_path / "live-results"),
    )
    hashes = []
    for case in trial.CASES:
        m, t, s, _ = trial.request_inputs(case)
        _, b = RESTProvider(trial.configuration(p, case))._request(m, t, schema=s)
        hashes.append(hashlib.sha256(b).hexdigest())
    p = p.model_copy(update={"request_sha256": tuple(hashes)})
    a = IntegrationApproval(
        approval_id=p.approval_id,
        action=IntegrationAction.CONNECT,
        subject_sha256=p.digest,
        approved_by="fixture",
        expires_at=p.expires_at,
        status="APPROVED",
    )
    return p, a


def test_two_calls_no_tools_and_duplicate_denial(scope):
    w = Sequence([response(json.dumps(proposals(cpu="2", ram="2GiB"))), function()])
    result = trial.execute(*scope, transport=w)
    assert result["status"] == "SIMULATED" and len(w.calls) == 2
    assert w.calls[0]["text"]["format"]["schema"] == trial.SCHEMA
    assert w.calls[0]["max_output_tokens"] == 512 and w.calls[1]["max_output_tokens"] == 256
    assert "tools" not in w.calls[0] and len(w.calls[1]["tools"]) == 1
    assert result["tool_executions"] == 0
    assert result["receipts"][0]["validation"]["confirmation"] == "PENDING"
    assert result["receipts"][1]["validation"]["function_call_id_valid"]
    assert "fixture-sensitive-only" not in json.dumps(result)
    with pytest.raises(FileExistsError):
        trial.execute(*scope, transport=w)
    assert len(w.calls) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"proposals": [], "approved": True},
        proposals(cpu="3", ram="2GiB"),
        proposals(cpu="2", ram="2GiB", network="all"),
        {"proposals": [{"field_id": "cpu", "value": "2", "source": "USER_CONFIRMED"}]},
        "not json",
    ],
)
def test_first_failure_prevents_second_request(scope, body):
    w = Sequence([response(json.dumps(body)), function()])
    r = trial.execute(*scope, transport=w)
    assert r["status"] == "FAILED" and len(w.calls) == 1


@pytest.mark.parametrize(
    "reply",
    [
        function(name="shell"),
        function(arguments='{"path":"/etc/passwd"}'),
        function(call_id=""),
        response("no call"),
    ],
)
def test_function_validation_never_dispatches(scope, reply):
    w = Sequence([response(json.dumps(proposals(cpu="2", ram="2GiB"))), reply])
    r = trial.execute(*scope, transport=w)
    assert r["status"] == "FAILED" and r["tool_executions"] == 0 and len(w.calls) == 2


@pytest.mark.parametrize("change", ["requested", "approval", "hash", "implementation", "expiry"])
def test_preflight_stops_before_network(scope, change):
    p, a = scope
    if change == "requested":
        a = a.model_copy(update={"status": "REQUESTED"})
    elif change == "approval":
        a = a.model_copy(update={"subject_sha256": "0" * 64})
    elif change == "expiry":
        a = a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    else:
        p = p.model_copy(
            update={"request_sha256": ("0" * 64, "1" * 64)}
            if change == "hash"
            else {"implementation_sha256": "0" * 64}
        )
        a = a.model_copy(update={"subject_sha256": p.digest})
    w = Sequence([])
    with pytest.raises(ValueError):
        trial.execute(p, a, transport=w)
    assert not w.calls


@pytest.mark.parametrize("failure", [TimeoutError("secret"), RuntimeError("secret")])
def test_transport_failure_no_followup(scope, failure):
    w = Sequence([failure, function()])
    r = trial.execute(*scope, transport=w)
    assert r["status"] == "FAILED" and len(w.calls) == 1
    assert "secret" not in json.dumps(r)


def test_output_path_change_invalidates_approval(scope):
    p, a = scope
    w = Sequence([])
    with pytest.raises(ValueError):
        trial.execute(
            p.model_copy(update={"output_root": p.output_root + "-other"}), a, transport=w
        )
    assert not w.calls


@pytest.fixture
def guided(container_inputs, tmp_path, monkeypatch):
    from tests.unit.test_guided_preparation import guided as fixture

    yield from fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)


def test_openai_proposal_keeps_draft_unconfirmed(guided, monkeypatch):
    from tests.unit.test_interactive_harness import approve
    from tests.unit.test_openai_responses import configuration

    from adaptive_agent_harness.llm.natural_preparation import NaturalPreparationParser
    from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-not-real")
    w = Sequence([response(json.dumps(proposals(cpu="2", ram="2GiB")))])
    provider = RESTProvider(
        configuration().model_copy(update={"max_output_tokens": 512}), transport=w
    )
    parser = NaturalPreparationParser(
        guided, InteractiveOrchestrator(provider, guided.tools, guided.session, approve)
    )
    before = guided.state.draft.model_dump_json()
    review = parser.propose(trial.request_inputs("structured")[0][0]["content"])
    assert len(w.calls) == 1 and guided.state.draft.model_dump_json() == before
    assert guided.session.state.preparation_proposal.status == "PENDING"
    assert review["execution_authority"] is False
    assert review["artifact_write_authority"] is False


def test_single_structured_scope_never_follows_up(scope):
    p, a = scope
    p = trial.CapabilityTrialPlan.model_validate(
        {
            **p.model_dump(mode="json"),
            "cases": ["structured"],
            "request_sha256": [p.request_sha256[0]],
            "max_requests": 1,
        }
    )
    a = a.model_copy(update={"subject_sha256": p.digest})
    w = Sequence([response(json.dumps(proposals(cpu="2", ram="2GiB")))])
    r = trial.execute(p, a, transport=w)
    assert r["status"] == "SIMULATED" and len(w.calls) == 1 and len(r["receipts"]) == 1
    from pathlib import Path

    assert not (Path(p.output_root) / "function.attempt.json").exists()
    with pytest.raises(FileExistsError):
        trial.execute(p, a, transport=w)
    assert len(w.calls) == 1


@pytest.mark.parametrize(
    "cases,count,hashes",
    [
        (["function", "structured"], 2, 2),
        ([], 1, 1),
        (["structured", "structured"], 2, 2),
        (["structured"], 2, 1),
        (["structured"], 1, 2),
        (["structured", "function"], 1, 2),
    ],
)
def test_scope_cardinality_denied(scope, cases, count, hashes):
    p, _ = scope
    with pytest.raises(ValueError):
        trial.CapabilityTrialPlan.model_validate(
            {
                **p.model_dump(mode="json"),
                "cases": cases,
                "max_requests": count,
                "request_sha256": list(p.request_sha256[:hashes]),
            }
        )


def test_single_scope_cannot_reuse_two_case_approval(scope):
    p, a = scope
    p = trial.CapabilityTrialPlan.model_validate(
        {
            **p.model_dump(mode="json"),
            "cases": ["structured"],
            "max_requests": 1,
            "request_sha256": [p.request_sha256[0]],
        }
    )
    w = Sequence([])
    with pytest.raises(ValueError):
        trial.execute(p, a, transport=w)
    assert not w.calls


@pytest.mark.parametrize(
    "failure",
    [None, "name", "missing_id", "arguments", "duplicate", "text", "incomplete"],
)
def test_function_only_live_contract_mock(scope, failure):
    from pathlib import Path

    p, a = scope
    p = CapabilityTrialPlan.model_validate(
        {
            **p.model_dump(mode="json"),
            "cases": ["function"],
            "max_requests": 1,
            "request_sha256": [p.request_sha256[1]],
        }
    )
    a = a.model_copy(update={"subject_sha256": p.digest})
    reply = function()
    if failure == "name":
        reply = function(name="shell")
    elif failure == "missing_id":
        del reply["output"][0]["call_id"]
    elif failure == "arguments":
        reply = function(arguments='{"permission":"all"}')
    elif failure == "duplicate":
        reply["output"].append(dict(reply["output"][0], call_id="second"))
    elif failure == "text":
        reply = response("no call")
    elif failure == "incomplete":
        reply["status"] = "incomplete"
    w = Sequence([reply])
    result = trial.execute(p, a, transport=w)
    assert result["status"] == ("SIMULATED" if failure is None else "FAILED")
    assert len(w.calls) == 1 and result["tool_executions"] == 0
    assert w.calls[0]["max_output_tokens"] == 256
    assert w.calls[0]["parallel_tool_calls"] is False
    assert not (Path(p.output_root) / "structured.attempt.json").exists()
    assert (Path(p.output_root) / "function.attempt.json").exists()
    with pytest.raises(FileExistsError):
        trial.execute(p, a, transport=w)
    assert len(w.calls) == 1


def test_function_only_cannot_reuse_approval(scope):
    p, a = scope
    p = CapabilityTrialPlan.model_validate(
        {
            **p.model_dump(mode="json"),
            "cases": ["function"],
            "max_requests": 1,
            "request_sha256": [p.request_sha256[1]],
        }
    )
    w = Sequence([])
    with pytest.raises(ValueError):
        trial.execute(p, a, transport=w)
    assert not w.calls
