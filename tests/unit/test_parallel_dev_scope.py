"""New explicit 44-run scope, inherited spending; no actual Agent/API/model dispatch."""

import hashlib
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from tests.unit.test_personal_benchmark import choice as choice_fixture
from tests.unit.test_personal_benchmark import flow as flow_fixture
from tests.unit.test_personal_benchmark import personal as personal_fixture
from tests.unit.test_personal_benchmark import plan as plan_fixture
from tests.unit.test_phase11_dev_scope import scope11 as scope_fixture

from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
from adaptive_agent_harness.contracts.dev_test import DevPairedPolicy, DevTestScope
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.paired_benchmark import (
    PairedBenchmarkPlan,
    ParallelCPUPlan,
    Parallelism,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.llm.dev_test import DevTestAuthority

personal, choice, flow, plan, scope11 = (
    personal_fixture,
    choice_fixture,
    flow_fixture,
    plan_fixture,
    scope_fixture,
)


@pytest.fixture
def parallel_scope(scope11, monkeypatch):
    path, _, old = scope11
    original = DevTestScope.model_validate_json(path.read_bytes())
    root = path.parent.parent / "phase11-parallel-dev-test-unit"
    root.mkdir(mode=0o700)
    source = Path(__file__).parents[1] / "fixtures/parallel_cpu_agent"
    agent = AgentAnalyzer().analyze(
        source, operational_requirements=old.agent.requirements, include_requirement_analysis=True
    )
    files = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir() if p.is_file()
    }
    limits = ResourceLimits(cpu_cores=4, ram_bytes=1024**3)
    policy = DevPairedPolicy(
        source_files=files,
        python_executable=old.python_executable,
        python_sha256=old.python_sha256,
        time_executable=old.time_executable,
        time_sha256=old.time_sha256,
        cpu_affinity=(0, 1, 2, 3),
        carryover_ledger=original.benchmark_policy.carryover_ledger,
        carryover_sha256=original.benchmark_policy.carryover_sha256,
    )
    prep = original.preparation.model_copy(
        update={
            "request": original.preparation.request.model_copy(
                update={
                    "source_files": files,
                    "argv": ("python", "/opt/agent/app.py", "--workers", "1", "--rounds", "1000"),
                    "resource_limits": limits,
                }
            )
        }
    )
    scope = original.model_copy(
        update={
            "scope_id": uuid4(),
            "benchmark_policy": None,
            "paired_policy": policy,
            "test_root": str(root),
            "fixture_root": str(source.absolute()),
            "fixture_sha256": agent.source.content_sha256,
            "preparation": prep,
        }
    )
    sp = root / "scope.json"
    sp.write_text(scope.model_dump_json())
    sp.chmod(0o600)
    a = DevTestAuthority(sp, hashlib.sha256(sp.read_bytes()).hexdigest(), mode="DEV_TEST")

    def config(w):
        h = old.harness.model_copy(
            update={
                "agent_id": agent.agent_id,
                "agent_source_sha256": agent.source.content_sha256,
                "resource_limits": limits,
                "argv": (
                    old.python_executable,
                    "-I",
                    "-S",
                    "-B",
                    "app.py",
                    "--workers",
                    str(w),
                    "--rounds",
                    "1000",
                ),
            }
        )
        return ParallelCPUPlan(
            expires_at=old.expires_at,
            source_root=str(source.absolute()),
            source_files=files,
            python_executable=old.python_executable,
            python_sha256=old.python_sha256,
            time_executable=old.time_executable,
            time_sha256=old.time_sha256,
            implementation_sha256=old.implementation_sha256,
            agent=agent,
            host=old.host,
            target=old.target,
            harness=h,
            cpu_affinity=(0, 1, 2, 3),
            parallelism=Parallelism(workers=w),
        )

    def pair(w):
        return PairedBenchmarkPlan(
            expires_at=old.expires_at - timedelta(seconds=1),
            baseline=config(1),
            adapted=config(w),
            output_root=str(root / f"pair-{w}"),
        )

    yield a, pair
    a.close()


def test_new_scope_reserves_exact_two_pairs_with_spending_carryover(parallel_scope):
    a, pair = parallel_scope
    assert len(a.store.load().calls) == 1  # Prior API spending retained, never reset.
    for w in (2, 4):
        p = pair(w)
        g = a.grant(p.model_dump(mode="json"), IntegrationAction.EXECUTE)
        g.require(IntegrationAction.EXECUTE, p.digest)
    assert sum(q.runs for q in a.store.load().paired_reservations) == 44
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        a.grant(pair(2).model_dump(mode="json"), IntegrationAction.EXECUTE)
    assert len(a.store.load().calls) == 1


@pytest.mark.parametrize("mutation", ["source", "affinity", "workers", "schedule"])
def test_new_scope_cannot_expand(parallel_scope, mutation):
    a, pair = parallel_scope
    p = pair(2)
    raw = p.model_dump(mode="json")
    if mutation == "source":
        raw["baseline"]["source_files"]["app.py"] = "f" * 64
        raw["adapted"]["source_files"]["app.py"] = "f" * 64
    if mutation == "affinity":
        raw["baseline"]["cpu_affinity"] = [4, 5, 6, 7]
        raw["adapted"]["cpu_affinity"] = [4, 5, 6, 7]
    if mutation == "workers":
        raw["adapted"]["parallelism"]["workers"] = 1
        raw["adapted"]["harness"]["argv"][6] = "1"
    if mutation == "schedule":
        raw["blocks"] = 6
    with pytest.raises(ValueError):
        a.grant(raw, IntegrationAction.EXECUTE)
    assert not a.store.load().paired_reservations


def test_parallel_confirmation_argv_is_exact_and_not_arbitrary(parallel_scope):
    a, _ = parallel_scope
    prep = a.scope.preparation
    raw = prep.model_copy(
        update={
            "request": prep.request.model_copy(
                update={
                    "argv": ("python", "/opt/agent/app.py", "--workers", "4", "--rounds", "1000")
                }
            )
        }
    ).model_dump(mode="json")
    a._check_preparation(raw)
    raw["request"]["argv"][3] = "8"
    with pytest.raises(ValueError, match="ARG[V]?_SCOPE|ARGV_SCOPE"):
        a._check_preparation(raw)


def test_telemetry_requires_real_worker_set_and_affinity():
    import json
    from types import SimpleNamespace

    from adaptive_agent_harness.benchmark.personal import validate_parallel_observations

    p = SimpleNamespace(cpu_affinity=(0, 1, 2, 3), parallelism=Parallelism(workers=2))
    rows = [
        {
            "pid": 10 + i % 2,
            "cpu": i % 4,
            "affinity": [0, 1, 2, 3],
            "rss_bytes": 16000,
            "swap_bytes": 0,
            "lifetime_peak_rss_bytes": 20000,
        }
        for i in range(32)
    ]
    assert len(validate_parallel_observations(json.dumps(rows).encode(), p)) == 64
    rows[0]["affinity"] = [0]
    with pytest.raises(ValueError):
        validate_parallel_observations(json.dumps(rows).encode(), p)
    rows[0]["affinity"] = [0, 1, 2, 3]
    for r in rows:
        r["pid"] = 10
    with pytest.raises(ValueError, match="COUNT_UNOBSERVED"):
        validate_parallel_observations(json.dumps(rows).encode(), p)
