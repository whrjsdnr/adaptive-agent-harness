"""Scope-bound grants and persistent budgets; no network or model subprocess."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from tests.unit.test_harness_conversation import flow as flow_fixture
from tests.unit.test_openai_responses import configuration
from tests.unit.test_personal_choice_workflow import choice as choice_fixture
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.dev_test import DevTestScope
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.llm.dev_test import DevTestAuthority
from adaptive_agent_harness.llm.harness_workflow import candidate_schema
from adaptive_agent_harness.llm.orchestrator import structured_messages
from adaptive_agent_harness.llm.providers import RESTProvider
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools

personal = personal_fixture
choice = choice_fixture
flow = flow_fixture


@pytest.fixture
def scope_case(flow, tmp_path):
    f, request, _, _, _ = flow
    root = tmp_path / "artifacts/phase10d-dev-test-unit"
    root.mkdir(parents=True, mode=0o700)
    fixture = Path(__file__).absolute().parents[1] / "fixtures/personal_harness_agent"
    tools = CoreTools(fixture, root, preparation=f.loop.tools.preparation)
    config = configuration().model_copy(update={"max_output_tokens": 1024})
    scope = DevTestScope(
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        approved_by="EXPLICIT_USER_PERSONAL_DEVELOPMENT_POLICY",
        test_root=str(root),
        fixture_root=str(fixture),
        fixture_sha256=tools._source,
        preparation=tools.preparation,
        model_root=request.plan.model_root,
        model_manifest_sha256=content_hash(
            [v.model_dump(mode="json") for v in request.plan.model_files]
        ),
        environment_root=request.plan.environment_root,
        environment_sha256=request.plan.environment_sha256,
        lockfile_sha256=request.plan.lockfile_sha256,
        configuration=config,
        synthetic_prompts=("synthetic one", "synthetic two"),
    )
    path = root / "scope.json"
    path.write_text(scope.model_dump_json())
    path.chmod(0o600)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    h = tools.host.hardware
    hardware = {
        "cpu_capacity": h.resources.cpu_cores.value,
        "ram_capacity_bytes": h.resources.ram_bytes.value,
        "gpu_present": h.gpu_present.value,
        "confirmed_resource_budget": {"cpu_cores": 2, "ram_bytes": 1024**3},
        "purpose": "INITIAL",
        "objective": "MEMORY",
        "baseline_summary": [],
    }

    def review(prompt="synthetic one"):
        return RESTProvider(config).review(
            structured_messages(prompt, hardware, tools, candidate_mode=True),
            [],
            schema=candidate_schema("INITIAL"),
        )

    return scope, path, sha, tools, review


def test_explicit_activation_and_hash_required(scope_case):
    _, p, h, _, _ = scope_case
    with pytest.raises(ValueError, match="ACTIVATION"):
        DevTestAuthority(p, h)
    with pytest.raises(ValueError, match="HASH"):
        DevTestAuthority(p, "0" * 64, mode="DEV_TEST")
    assert not (p.parent / "dev-test-budget.sqlite").exists()


def test_new_grants_are_exact_and_ledger_survives_restart(scope_case):
    _, p, h, _, review = scope_case
    a = DevTestAuthority(p, h, mode="DEV_TEST")
    r = review()
    grant = a.grant(r, IntegrationAction.CONNECT)
    grant.require(IntegrationAction.CONNECT, content_hash(r))
    assert grant.review_sha256 == h
    assert len(a.store.load().calls) == 1
    a.close()
    b = DevTestAuthority(p, h, mode="DEV_TEST")
    second = b.grant(r, IntegrationAction.CONNECT)
    assert second.approval_id != grant.approval_id
    assert len(b.store.load().calls) == 2
    assert b.store.load().calls[0].status == "RESERVED"
    assert b.store.load().calls[0].charged_usd > 0
    b.close()


@pytest.mark.parametrize(
    "change",
    [
        "endpoint",
        "model",
        "tools",
        "prompt",
        "privacy",
        "method",
        "timeout",
        "tokens",
        "store",
        "configuration",
    ],
)
def test_out_of_scope_connect_never_granted(scope_case, change):
    _, p, h, _, review = scope_case
    a = DevTestAuthority(p, h, mode="DEV_TEST")
    r = review()
    if change == "endpoint":
        r["url"] = "https://example.com"
    elif change == "model":
        r["payload"]["model"] = "other"
    elif change == "tools":
        r["payload"]["tools"] = [{"name": "shell"}]
    elif change == "prompt":
        x = json.loads(r["payload"]["input"][1]["content"])
        x["request"] = "user code"
        r["payload"]["input"][1]["content"] = json.dumps(x)
    elif change == "privacy":
        r["payload"]["leak"] = "sk-abcdefghijk123456"
    elif change == "method":
        r["method"] = "GET"
    elif change == "timeout":
        r["timeout_seconds"] = 60
    elif change == "tokens":
        r["max_output_tokens"] = 4096
    elif change == "store":
        r["payload"]["store"] = True
    else:
        r["configuration_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        a.grant(r, IntegrationAction.CONNECT)
    assert not a.store.load().calls
    a.close()


@pytest.mark.parametrize("limit", ["cost", "tokens", "requests"])
def test_finite_budgets_fail_closed(scope_case, limit):
    scope, p, _, _, review = scope_case
    update = (
        {"max_cost_usd": Decimal("0.1")}
        if limit == "cost"
        else {"max_tokens": 1}
        if limit == "tokens"
        else {"max_requests": 1}
    )
    scope = DevTestScope.model_validate_json(scope.model_copy(update=update).model_dump_json())
    p.write_text(scope.model_dump_json())
    a = DevTestAuthority(p, hashlib.sha256(p.read_bytes()).hexdigest(), mode="DEV_TEST")
    if limit == "requests":
        a.grant(review(), IntegrationAction.CONNECT)
    with pytest.raises(ValueError, match="BUDGET"):
        a.grant(review("synthetic two"), IntegrationAction.CONNECT)
    a.close()


def test_settlement_requires_persisted_usage_and_preserves_unknown_reservation(scope_case):
    scope, p, h, tools, review = scope_case
    a = DevTestAuthority(p, h, mode="DEV_TEST")
    r = review()
    grant = a.grant(r, IntegrationAction.CONNECT)
    session = Session(p.parent / "usage.sqlite", tools, scope.configuration)
    session.reserve_request(
        content_hash(r),
        content_hash(grant.model_dump(mode="json")),
        4096,
        approval_reference=grant.approval_id,
    )
    a.settle(session)
    assert a.store.load().calls[0].status == "RESERVED"
    session.event(
        "RESPONSE",
        content_hash(r),
        input_tokens=100,
        output_tokens=20,
        total_tokens=120,
        usage_unknown=False,
    )
    a.settle(session)
    call = a.store.load().calls[0]
    assert call.status == "SETTLED" and call.charged_tokens == 120 and call.charged_usd > 0
    # A new grant for the same permitted synthetic body cannot borrow the old
    # response's usage. A failed/in-flight second attempt keeps its reservation.
    second = a.grant(r, IntegrationAction.CONNECT)
    session.reserve_request(
        content_hash(r),
        content_hash(second.model_dump(mode="json")),
        4096,
        approval_reference=second.approval_id,
    )
    a.settle(session)
    assert a.store.load().calls[1].status == "RESERVED"
    session.event(
        "RESPONSE",
        content_hash(r),
        input_tokens=110,
        output_tokens=30,
        total_tokens=140,
        usage_unknown=False,
    )
    a.settle(session)
    assert a.store.load().calls[1].charged_tokens == 140
    assert a.store.load().calls[0].charged_tokens == 120
    session.close()
    a.close()


def test_runtime_admin_and_user_paths_denied(scope_case):
    _, p, h, _, _ = scope_case
    a = DevTestAuthority(p, h, mode="DEV_TEST")
    with pytest.raises(ValueError, match="ACTION_DENIED"):
        a.grant({"operation": "RUN_DOCKER"}, IntegrationAction.EXECUTE)
    with pytest.raises(ValueError, match="PATH_ESCAPE"):
        a.grant({"session_path": "/tmp/user.sqlite"}, IntegrationAction.SESSION_OPEN)
    with pytest.raises(ValueError, match="TOOL_SCOPE"):
        a.grant({"tool": "shell", "arguments": {}}, IntegrationAction.TOOL)
    assert not a.store.load().granted_subjects
    a.close()


def test_expired_scope_cannot_create_budget_db(scope_case):
    scope, p, _, _, _ = scope_case
    scope = scope.model_copy(
        update={
            "created_at": datetime.now(UTC) - timedelta(hours=2),
            "expires_at": datetime.now(UTC) - timedelta(hours=1),
        }
    )
    p.write_text(scope.model_dump_json())
    with pytest.raises(ValueError, match="EXPIRED"):
        DevTestAuthority(p, hashlib.sha256(p.read_bytes()).hexdigest(), mode="DEV_TEST")
    assert not (p.parent / "dev-test-budget.sqlite").exists()


def test_cli_dev_mode_opens_only_scoped_session_without_network(scope_case, monkeypatch):
    from adaptive_agent_harness.interactive_cli import main

    scope, p, h, _, _ = scope_case
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: "/quit")

    def forbidden(*_a, **_k):
        raise AssertionError("No network authorized by session opening")

    monkeypatch.setattr(RESTProvider, "complete", forbidden)
    monkeypatch.setattr(RESTProvider, "stream", forbidden)
    assert (
        main(
            [
                "--project",
                scope.fixture_root,
                "--output",
                str(p.parent / "cli"),
                "--session",
                "cli.sqlite",
                "--dev-test-scope",
                str(p),
                "--dev-test-sha256",
                h,
            ]
        )
        == 0
    )
    assert (p.parent / "cli/cli.sqlite").is_file()
    a = DevTestAuthority(p, h, mode="DEV_TEST")
    assert len(a.store.load().calls) == 0 and not a.store.load().laya_requests
    a.close()
