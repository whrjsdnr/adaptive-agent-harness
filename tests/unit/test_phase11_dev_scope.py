"""Finite Phase11 execution delegation; injected data, no Agent/model/API dispatch."""

import hashlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from tests.unit.test_openai_responses import configuration
from tests.unit.test_personal_benchmark import choice as choice_fixture
from tests.unit.test_personal_benchmark import flow as flow_fixture
from tests.unit.test_personal_benchmark import personal as personal_fixture
from tests.unit.test_personal_benchmark import plan as plan_fixture

from adaptive_agent_harness.contracts.dev_test import (
    DevBenchmarkPolicy,
    DevTestCall,
    DevTestLedger,
    DevTestScope,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.llm.dev_test import DevTestAuthority
from adaptive_agent_harness.llm.harness_workflow import candidate_schema
from adaptive_agent_harness.llm.providers import ProviderError, validate_structured
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture
choice = choice_fixture
flow = flow_fixture
plan = plan_fixture


@pytest.fixture
def scope11(plan, flow, tmp_path, monkeypatch):
    root = tmp_path / "artifacts/phase11-dev-test-unit"
    root.mkdir(mode=0o700, parents=True)
    parentdir = tmp_path / "parent"
    parentdir.mkdir(mode=0o700)
    parent = parentdir / "budget.sqlite"
    prior = DevTestLedger(
        scope_sha256="f" * 64,
        calls=(
            DevTestCall(
                approval_id=uuid4(),
                request_sha256="e" * 64,
                status="SETTLED",
                charged_tokens=120,
                charged_usd=Decimal("0.000165"),
                input_tokens=100,
                output_tokens=20,
                input_price=Decimal("0.75"),
                output_price=Decimal("4.5"),
            ),
        ),
    )
    with SQLiteHarnessStateStore(parent) as db:
        db.save(prior, operation="CHECKPOINT")
    monkeypatch.setattr(DevTestAuthority, "_parent_ledger_path", lambda self: parent)
    prep = flow[0].loop.tools.preparation
    scope = DevTestScope(
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        approved_by="EXPLICIT_USER_PERSONAL_DEVELOPMENT_POLICY",
        test_root=str(root),
        fixture_root=plan.source_root,
        fixture_sha256=plan.agent.source.content_sha256,
        preparation=prep,
        configuration=configuration(),
        model_root="/model",
        model_manifest_sha256="d" * 64,
        environment_root="/.venv-laya",
        environment_sha256="c" * 64,
        lockfile_sha256="b" * 64,
        synthetic_prompts=("synthetic",),
        max_requests=10,
        benchmark_policy=DevBenchmarkPolicy(
            source_files=plan.source_files,
            python_executable=plan.python_executable,
            python_sha256=plan.python_sha256,
            time_executable=plan.time_executable,
            time_sha256=plan.time_sha256,
            cpu_affinity=plan.cpu_affinity,
            carryover_ledger=str(parent),
            carryover_sha256=hashlib.sha256(parent.read_bytes()).hexdigest(),
        ),
    )
    path = root / "scope.json"
    path.write_text(scope.model_dump_json())
    path.chmod(0o600)
    return (
        path,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        plan.model_copy(
            update={"output_root": str(root / "baseline"), "benchmark_group": "BASELINE"}
        ),
    )


def test_scope_carries_usage_and_reserves_whole_batch_durably(scope11):
    path, h, plan = scope11
    with_authority = DevTestAuthority(path, h, mode="DEV_TEST")
    assert len(with_authority.store.load().calls) == 1
    grant = with_authority.grant(plan.model_dump(mode="json"), IntegrationAction.EXECUTE)
    grant.require(IntegrationAction.EXECUTE, plan.digest)
    assert with_authority.store.load().benchmark_reservations[0].runs == 4
    with_authority.close()
    restarted = DevTestAuthority(path, h, mode="DEV_TEST")
    fresh = plan.model_copy(update={"plan_id": uuid4(), "output_root": str(path.parent / "other")})
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        restarted.grant(fresh.model_dump(mode="json"), IntegrationAction.EXECUTE)
    assert len(restarted.store.load().calls) == 1
    restarted.close()


@pytest.mark.parametrize("mutation", ["cpu", "ram", "runtime", "source", "path", "mode"])
def test_benchmark_scope_cannot_expand(scope11, mutation):
    path, h, plan = scope11
    a = DevTestAuthority(path, h, mode="DEV_TEST")
    if mutation == "cpu":
        plan = plan.model_copy(
            update={
                "harness": plan.harness.model_copy(
                    update={"resource_limits": ResourceLimits(cpu_cores=2, ram_bytes=1024**3)}
                ),
                "cpu_affinity": (0, 1),
            }
        )
    elif mutation == "ram":
        plan = plan.model_copy(
            update={
                "harness": plan.harness.model_copy(
                    update={"resource_limits": ResourceLimits(cpu_cores=1, ram_bytes=2 * 1024**3)}
                )
            }
        )
    elif mutation == "runtime":
        plan = plan.model_copy(update={"python_sha256": "f" * 64})
    elif mutation == "source":
        plan = plan.model_copy(update={"source_files": {**plan.source_files, "app.py": "f" * 64}})
    elif mutation == "path":
        plan = plan.model_copy(update={"output_root": "/tmp/unauthorized-output"})
    else:
        plan = plan.model_copy(update={"benchmark_group": None})
    with pytest.raises(ValueError):
        a.grant(plan.model_dump(mode="json"), IntegrationAction.EXECUTE)
    assert not a.store.load().benchmark_reservations
    a.close()


def test_adapted_cannot_run_without_completed_real_baseline(scope11):
    path, h, plan = scope11
    a = DevTestAuthority(path, h, mode="DEV_TEST")
    with pytest.raises(ValueError, match="MEASURED_BASELINE"):
        a.grant(
            plan.model_copy(update={"benchmark_group": "ADAPTED"}).model_dump(mode="json"),
            IntegrationAction.EXECUTE,
        )
    a.close()


def test_schema_pins_cpu_and_ram_without_expanding_production_defaults():
    from tests.unit.test_harness_conversation import candidates

    options = tuple(ResourceLimits(cpu_cores=1, ram_bytes=n * 256 * 1024**2) for n in (1, 2, 3))
    schema = candidate_schema("ADAPTATION", resource_options=options)
    values = candidates()
    values["purpose"] = "ADAPTATION"
    for c, r in zip(values["candidates"], options, strict=True):
        c["resources"] = {"cpu_cores": r.cpu_cores, "ram_bytes": r.ram_bytes}
    validate_structured(values, schema)
    values["candidates"][0]["resources"]["cpu_cores"] = 2
    with pytest.raises(ProviderError):
        validate_structured(values, schema)
    assert (
        "enum"
        not in candidate_schema("INITIAL")["properties"]["candidates"]["items"]["properties"][
            "resources"
        ]["properties"]["cpu_cores"]
    )
