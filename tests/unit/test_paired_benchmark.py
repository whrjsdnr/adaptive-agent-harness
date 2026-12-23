"""Injected measurements, no permission to execute a real Agent/model/API."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_harness_scoring import case as case_fixture
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_benchmark import (
    Backend,
)
from tests.unit.test_personal_benchmark import (
    choice as choice_fixture,
)
from tests.unit.test_personal_benchmark import (
    flow as flow_fixture,
)
from tests.unit.test_personal_benchmark import (
    personal as personal_fixture,
)
from tests.unit.test_personal_benchmark import (
    plan as plan_fixture,
)
from tests.unit.test_phase11_dev_scope import scope11 as scope_fixture

from adaptive_agent_harness.benchmark.paired import (
    PairedBenchmarkRunner,
    analyze,
    progress,
    schedule,
)
from adaptive_agent_harness.cli import main
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.paired_benchmark import (
    PairedBenchmarkPlan,
    ParallelCPUPlan,
    Parallelism,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal, choice, flow, plan = personal_fixture, choice_fixture, flow_fixture, plan_fixture
case = case_fixture
scope11 = scope_fixture


@pytest.fixture
def paired(plan, tmp_path, monkeypatch):
    monkeypatch.setattr("adaptive_agent_harness.benchmark.paired.verify_plan", lambda p: {})
    return PairedBenchmarkPlan(
        expires_at=plan.expires_at - timedelta(seconds=1),
        baseline=plan,
        adapted=plan.model_copy(
            update={"harness": plan.harness.model_copy(update={"version": "adapted"})}
        ),
        output_root=str(tmp_path / "paired"),
    )


class TimedBackend(Backend):
    def run(self, plan, directory, files):
        # Correlated block-level drift; not independent per-repetition pseudo-samples.
        self.wall = (2 if plan.harness.version == "baseline" else 1.6) + (self.calls // 4) * 0.01
        return super().run(plan, directory, files)


def run(plan, backend=None):
    return PairedBenchmarkRunner(backend or TimedBackend()).run(
        plan, approve(plan.model_dump(mode="json"), IntegrationAction.EXECUTE)
    )


def test_abba_warmups_bootstrap_restore_and_cli(paired, capsys):
    events = []
    backend = TimedBackend()
    state = PairedBenchmarkRunner(backend).run(
        paired,
        approve(paired.model_dump(mode="json"), IntegrationAction.EXECUTE),
        on_progress=events.append,
    )
    assert state.status == "COMPLETED" and backend.calls == 22
    assert "".join(r.arm for r in state.records) == "AB" + "ABBA" * 5
    assert [r.block for r in state.records[:6]] == [None, None, 0, 0, 0, 0]
    assert sum(r.warmup for r in state.records) == 2
    result = analyze(state)
    assert result["baseline"]["count"] == result["adapted"]["count"] == 10
    assert result["direction"] == "IMPROVED" and result["status"] == "OFFLINE_VERIFIED"
    assert result["bootstrap_95_ci_improvement_fraction"][0] > 0.15
    assert result["operational_improvement_verified"] is False
    assert result == analyze(state) and result["bootstrap_unit"] == "WHOLE_ABBA_BLOCK"
    assert result["baseline"]["standard_deviation_seconds"] > 0
    assert result["baseline"]["coefficient_variation"] > 0
    assert result["paired_block_effect_dz"] is not None
    assert result["baseline"]["p95_seconds"] >= result["baseline"]["median_seconds"]
    assert result["baseline"]["throughput_hashes_per_second"] > 0
    assert len(events) == 23 and events[-1]["execution_authority"] is False
    path = Path(paired.output_root) / "benchmark.sqlite"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with SQLiteHarnessStateStore(path, read_only=True) as db:
        assert db.load() == state
    assert main(["benchmark", "paired", "--db", str(path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["read_only"] and data["data"]["current_liveness"] == "UNKNOWN"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    with pytest.raises(FileExistsError):
        run(paired)


@pytest.mark.parametrize(
    "failure",
    [
        {"exit_code": 1, "error_code": "EXECUTION_FAILED"},
        {"output_matches": False, "error_code": "OUTPUT_INVALID"},
        {"timed_out": True, "error_code": "TIMEOUT"},
        {"error_code": "MEMORY_EXCEEDED"},
        {"cleanup_verified": False, "error_code": "CLEANUP_FAILED"},
        {"monitoring_verified": False, "error_code": "OBSERVATION_FAILED"},
    ],
)
def test_failed_measurement_retained_and_no_retry(paired, failure):
    class FailAfterWarmups(Backend):
        def run(self, *args):
            self.failure = failure if self.calls >= 2 else None
            return super().run(*args)

    backend = FailAfterWarmups()
    state = run(paired, backend)
    assert backend.calls == 3 and state.status == "FAILED" and len(state.records) == 3
    result = analyze(state)
    assert result["status"] == "INCONCLUSIVE" and result["baseline"]["count"] == 1
    assert result["baseline"]["failed_measurements_retained"] == 1
    assert state.reports.audit[-1].kind == "ERROR"


@pytest.mark.parametrize(
    "change",
    [
        {"action": IntegrationAction.TOOL},
        {"status": "REQUESTED"},
        {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
        {"subject_sha256": "f" * 64},
    ],
)
def test_approval_bound_before_dispatch(paired, change):
    grant = approve(paired.model_dump(mode="json"), IntegrationAction.EXECUTE).model_copy(
        update=change
    )
    backend = Backend()
    with pytest.raises(ValueError, match="EXACT_EXECUTE"):
        PairedBenchmarkRunner(backend).run(paired, grant)
    assert backend.calls == 0 and not Path(paired.output_root).exists()


def test_old_four_run_grant_cannot_approve_abba(paired):
    with pytest.raises(ValueError, match="EXACT_EXECUTE"):
        PairedBenchmarkRunner(Backend()).run(
            paired, approve(paired.baseline.model_dump(mode="json"), IntegrationAction.EXECUTE)
        )


def test_expiring_approval_stops_and_pending_crash_cannot_replay(paired):
    grant = approve(paired.model_dump(mode="json"), IntegrationAction.EXECUTE).model_copy(
        update={"expires_at": datetime.now(UTC) + timedelta(seconds=1)}
    )
    backend = Backend()
    state = PairedBenchmarkRunner(backend).run(paired, grant)
    assert state.status == "FAILED" and state.failure_code == "DEADLINE" and backend.calls == 0
    with pytest.raises(FileExistsError):
        run(paired)


def test_receipt_write_failure_preserves_sqlite(paired, monkeypatch):
    from adaptive_agent_harness.benchmark import paired as module

    original = module._write

    def fail(path, data):
        if path.name == "receipt.json":
            raise OSError("fixture")
        return original(path, data)

    monkeypatch.setattr(module, "_write", fail)
    with pytest.raises(OSError):
        run(paired)
    with SQLiteHarnessStateStore(
        Path(paired.output_root) / "benchmark.sqlite", read_only=True
    ) as db:
        state = db.load()
    assert (
        state.status == "FAILED"
        and len(state.records) == 1
        and state.failure_code == "RECEIPT_SAVE_FAILED"
    )


def test_abrupt_interruption_preserves_pending_without_replay(paired):
    class Interrupted(Backend):
        def run(self, *args):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(paired, Interrupted())
    with SQLiteHarnessStateStore(
        Path(paired.output_root) / "benchmark.sqlite", read_only=True
    ) as db:
        state = db.load()
    assert state.pending_order == 0 and state.status == "RUNNING"
    assert progress(state)["current_liveness"] == "UNKNOWN"
    with pytest.raises(FileExistsError):
        run(paired)


def test_order_evidence_and_environment_tampering_rejected(paired):
    state = run(paired)
    for changes in ({"order": 9}, {"arm": "B"}, {"block": 2}):
        bad = state.model_copy(
            update={"records": (state.records[0].model_copy(update=changes), *state.records[1:])}
        )
        with pytest.raises(ValueError, match="ORDER"):
            analyze(bad)
    rec = state.records[-1]
    benchmark = rec.receipt.benchmark
    changed = benchmark.model_copy(
        update={
            "conditions": benchmark.conditions.model_copy(update={"environment_sha256": "f" * 64})
        }
    )
    bad = state.model_copy(
        update={
            "records": (
                *state.records[:-1],
                rec.model_copy(
                    update={"receipt": rec.receipt.model_copy(update={"benchmark": changed})}
                ),
            )
        }
    )
    with pytest.raises(ValueError, match="ENVIRONMENT"):
        analyze(bad)


def test_identical_and_regressed_data_inconclusive_or_regressed(paired):
    state = run(paired, Backend(wall=2))
    result = analyze(state)
    assert result["direction"] == "INCONCLUSIVE" and result[
        "bootstrap_95_ci_improvement_fraction"
    ] == [0, 0]
    assert result["paired_block_effect_dz"] is None


def test_plan_conditions_and_statistical_bounds(paired):
    for count in (0, 4, 21):
        with pytest.raises(ValueError):
            schedule(count)
    for changes in ({"blocks": 4}, {"bootstrap_samples": 1}, {"minimum_improvement": 0}):
        with pytest.raises(ValidationError):
            PairedBenchmarkPlan.model_validate(paired.model_copy(update=changes).model_dump())
    raw = paired.model_dump()
    raw["adapted"]["cpu_affinity"] = (99,)
    with pytest.raises(ValidationError):
        PairedBenchmarkPlan.model_validate(raw)


def test_parallel_runtime_schema_and_same_affinity_required(plan, paired):
    from adaptive_agent_harness.analyzer.agent import AgentAnalyzer

    root = Path(__file__).parents[1] / "fixtures/parallel_cpu_agent"
    agent = AgentAnalyzer().analyze(
        root, operational_requirements=plan.agent.requirements, include_requirement_analysis=True
    )

    def config(workers):
        harness = plan.harness.model_copy(
            update={
                "agent_id": agent.agent_id,
                "agent_source_sha256": agent.source.content_sha256,
                "argv": (
                    plan.python_executable,
                    "-I",
                    "-S",
                    "-B",
                    "app.py",
                    "--workers",
                    str(workers),
                    "--rounds",
                    "1000",
                ),
                "resource_limits": ResourceLimits(cpu_cores=1, ram_bytes=1024**3),
            }
        )
        return ParallelCPUPlan(
            expires_at=plan.expires_at,
            source_root=str(root.absolute()),
            source_files={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.iterdir()
                if p.is_file()
            },
            python_executable=plan.python_executable,
            python_sha256=plan.python_sha256,
            time_executable=plan.time_executable,
            time_sha256=plan.time_sha256,
            implementation_sha256=plan.implementation_sha256,
            agent=agent,
            host=plan.host,
            target=plan.target,
            harness=harness,
            parallelism=Parallelism(workers=workers),
            cpu_affinity=plan.cpu_affinity,
        )

    a, b, c = [config(n) for n in (1, 2, 4)]
    trial = paired.model_copy(update={"baseline": a, "adapted": b})
    PairedBenchmarkPlan.model_validate_json(trial.model_dump_json())
    assert c.parallelism.mechanism == "PROCESS_POOL_SPAWN"
    assert (
        c.parallelism.workers == 4 and len(c.cpu_affinity) == 1
    )  # Never claim multicore scaling here.
    raw = c.model_dump()
    raw["parallelism"]["workers"] = 8
    with pytest.raises(ValidationError):
        ParallelCPUPlan.model_validate(raw)
    raw = c.model_dump()
    raw["harness"]["argv"] = ["sh", "-c", "anything"]
    with pytest.raises(ValidationError):
        ParallelCPUPlan.model_validate(raw)
    assert content_hash(a.model_dump(mode="json")) != content_hash(c.model_dump(mode="json"))


def test_parallel_proposals_laya_projection_and_support(case):
    from uuid import uuid4

    from tests.unit.test_decision_advisor import cfg

    from adaptive_agent_harness.advisor.laya_choice import build_choice_input
    from adaptive_agent_harness.advisor.reasoning import reasoning_support
    from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
    from adaptive_agent_harness.advisor.service import DecisionAdvisorService
    from adaptive_agent_harness.contracts.decision_advisor import (
        HarnessCandidateProposal,
        HarnessCandidateProposals,
    )
    from adaptive_agent_harness.llm.harness_workflow import candidate_schema
    from adaptive_agent_harness.llm.providers import ProviderError, validate_structured

    agent, target, _, _ = case
    proposals = HarnessCandidateProposals(
        purpose="INITIAL",
        candidates=tuple(
            HarnessCandidateProposal(
                candidate_id=uuid4(),
                resources=ResourceLimits(cpu_cores=2, ram_bytes=1024**3),
                parallelism=Parallelism(workers=w),
                design_purpose="CPU_EFFICIENCY",
                change_scope="HARNESS_PARALLELISM",
            )
            for w in (1, 2, 4)
        ),
    )
    config = cfg()
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(config))
    record = scorer.score_initial_harness(target, agent, proposals)
    payload = build_choice_input(record.context)
    assert [c["parallelism"]["workers"] for c in payload["state"]["candidates"]] == [1, 2, 4]
    assert all(c["change_scope"] == "HARNESS_PARALLELISM" for c in payload["state"]["candidates"])
    assert (
        "process workers 4"
        in list(payload["questions"]["harness_candidate"]["criteria"].values())[-1]
    )
    support = reasoning_support(record, config)
    assert [c.parallelism.workers for c in support.core_constraints] == [1, 2, 4]
    assert support.execution_authority is False and record.selected_candidate_id is None
    schema = candidate_schema("INITIAL", parallelism=True)
    assert schema["properties"]["candidates"]["items"]["properties"]["parallelism"]["properties"][
        "workers"
    ]["enum"] == [1, 2, 4]
    data = {
        "purpose": "INITIAL",
        "desired_count": 3,
        "candidates": [
            c.model_dump(mode="json", exclude={"schema_version", "created_at"})
            | {
                "resources": {"cpu_cores": 2, "ram_bytes": 1024**3},
                "parallelism": {
                    "workers": c.parallelism.workers,
                    "mechanism": "PROCESS_POOL_SPAWN",
                    "seed": 0,
                    "work_hashes": 32000,
                },
                "environment": "INHERIT_CONFIRMED_PREPARATION",
                "reason": "MEASURED_BASELINE",
                "assumptions": ["PERFORMANCE_UNKNOWN"],
            }
            for c in proposals.candidates
        ],
    }
    validate_structured(data, schema)
    assert (
        "parallelism"
        not in candidate_schema("INITIAL")["properties"]["candidates"]["items"]["properties"]
    )
    with pytest.raises(ProviderError):
        validate_structured(data, candidate_schema("INITIAL"))
    altered = proposals.candidates[0].model_copy(update={"parallelism": None})
    with pytest.raises(ValidationError):
        HarnessCandidateProposal.model_validate_json(altered.model_dump_json())


def test_parallelism_boolean_and_arbitrary_count_rejected():
    for value in (True, False, "2", 8, 0):
        with pytest.raises(ValidationError):
            Parallelism(workers=value)


def test_existing_dev_scope_cannot_grant_larger_trial(scope11, paired):
    from adaptive_agent_harness.llm.dev_test import DevTestAuthority

    path, digest, _ = scope11
    authority = DevTestAuthority(path, digest, mode="DEV_TEST")
    before = authority.store.load()
    try:
        with pytest.raises(ValueError):
            authority.grant(paired.model_dump(mode="json"), IntegrationAction.EXECUTE)
        assert authority.store.load() == before
    finally:
        authority.close()


def test_adaptation_parallel_baseline_worker_count_bound(case):
    from uuid import uuid4

    from tests.unit.test_decision_advisor import cfg

    from adaptive_agent_harness.advisor.laya_choice import choice_execution_input
    from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
    from adaptive_agent_harness.advisor.service import DecisionAdvisorService
    from adaptive_agent_harness.contracts.decision_advisor import (
        HarnessCandidateProposal,
        HarnessCandidateProposals,
    )
    from adaptive_agent_harness.contracts.incubation import HarnessSpecification

    agent, target, baseline, _ = case
    resources = ResourceLimits(cpu_cores=2, ram_bytes=1024**3)
    harness = HarnessSpecification(
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        target_id=target.target_id,
        version="baseline",
        execution_mode="PYTHON",
        argv=("/trusted/python", "-I", "-S", "-B", "app.py", "--workers", "1", "--rounds", "1000"),
        resource_limits=resources,
    )
    baseline = baseline.model_copy(
        update={
            "agent_id": agent.agent_id,
            "agent_source_sha256": agent.source.content_sha256,
            "harness_id": harness.harness_id,
            "harness_sha256": content_hash(harness.model_dump(mode="json")),
        }
    )
    proposals = HarnessCandidateProposals(
        purpose="ADAPTATION",
        candidates=tuple(
            HarnessCandidateProposal(
                candidate_id=uuid4(),
                resources=resources,
                parallelism=Parallelism(workers=w),
                design_purpose="CPU_EFFICIENCY",
                change_scope="HARNESS_PARALLELISM",
            )
            for w in (1, 2, 4)
        ),
    )
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg()))
    context = scorer.adaptation_context(
        target, agent, [baseline], proposals, baseline_harness=harness
    )
    wire = choice_execution_input(context)
    data = json.loads(wire["state"])
    assert data["baseline"]["worker_processes"] == 1
    assert [c["worker_processes"] for c in data["candidates"]] == [1, 2, 4]
    assert context.scoring.baseline_parallelism.workers == 1
    with pytest.raises(ValueError, match="BASELINE_RUNTIME_REQUIRED"):
        scorer.adaptation_context(target, agent, [baseline], proposals)


def test_bootstrap_calculation_failure_does_not_become_success(paired, monkeypatch):
    state = run(paired)
    from adaptive_agent_harness.benchmark import paired as module

    monkeypatch.setattr(module.random.Random, "choices", lambda *_a, **_k: [(1e-320, 1e308)] * 5)
    with pytest.raises(ValueError, match="BOOTSTRAP_NONFINITE"):
        analyze(state)


def test_statistically_regressed_trial_never_adopted(paired):
    class Slower(Backend):
        def run(self, plan, directory, files):
            self.wall = 2 if plan.harness.version == "baseline" else 3
            return super().run(plan, directory, files)

    result = analyze(run(paired, Slower()))
    assert result["direction"] == "REGRESSED"
    assert result["bootstrap_95_ci_improvement_fraction"] == [-0.5, -0.5]
    assert (
        result["automatic_adoption"] is False
        and result["operational_improvement_verified"] is False
    )
