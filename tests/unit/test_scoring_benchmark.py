"""Synthetic benchmark semantics, no model process, downloads or provider calls."""

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
from adaptive_agent_harness.advisor.service import DecisionAdvisorService
from adaptive_agent_harness.benchmark.scoring import (
    benchmark_fixture,
    mock_configuration,
    offline_comparison,
    prepare_benchmark,
    recommendation_metrics,
    validate_comparison,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.scoring_benchmark import (
    ScoringBenchmarkCase,
    ScoringBenchmarkObservation,
)


@pytest.mark.parametrize("purpose,count", [("INITIAL", 3), ("ADAPTATION", 2)])
def test_fixture_three_candidates_core_first_and_mock_comparison(purpose, count):
    case = benchmark_fixture(purpose)
    before = case.model_dump_json()
    prepared, rows = offline_comparison(case)
    assert len(case.candidates) == 3 and len(prepared.context.candidates) == count
    assert all(
        c.compatibility == "FIT" and c.resource_policy == "PASS"
        for c in prepared.context.candidates
    )
    assert len(rows[1].record.response.scores) == count
    assert rows[2].status == "NOT_RUN" and rows[2].record is None
    assert all(
        r.recommendation_accuracy is None and r.measured_improvement_fraction is None for r in rows
    )
    assert validate_comparison(rows)["measured_improvement"] == "UNKNOWN"
    assert case.model_dump_json() == before
    if purpose == "ADAPTATION":
        assert prepared.context.scoring.benchmark_evidence == "SIMULATED"
        assert all(m.evidence == "SIMULATED" for m in prepared.context.benchmark)
        assert (
            next(m for m in prepared.context.benchmark if m.name == "cpu_utilization").value == 0.95
        )
        assert prepared.exclusions[0].reason == "WORKER_CONFIGURATION_INTERFACE_UNKNOWN"
        assert case.candidates[2].candidate_id not in {
            s.candidate_id for s in rows[1].record.response.scores
        }


@pytest.mark.parametrize("count", [0, 1, 2])
def test_exclude_unfit_candidates_before_laya(count):
    case = benchmark_fixture("INITIAL")
    candidates = tuple(
        c
        if i < count
        else c.model_copy(
            update={"resources": ResourceLimits(cpu_cores=5 + i, ram_bytes=c.resources.ram_bytes)}
        )
        for i, c in enumerate(case.candidates)
    )
    case = case.model_copy(update={"candidates": candidates})
    prepared = prepare_benchmark(case)
    if count == 0:
        assert prepared.status == "BLOCKED" and prepared.context is None
        with pytest.raises(ValueError, match="ALL_CANDIDATES_BLOCKED"):
            offline_comparison(case)
    else:
        assert len(prepared.context.candidates) == count


@pytest.mark.parametrize("change", ["set", "case", "record", "measured_rss"])
def test_comparison_rejects_changed_or_fabricated_evidence(change):
    _, rows = offline_comparison(benchmark_fixture("INITIAL"))
    raw = rows[1].model_dump(mode="json")
    if change == "set":
        rows = (rows[0], rows[1], rows[2].model_copy(update={"candidate_set_sha256": "f" * 64}))
    elif change == "case":
        rows = (rows[0], rows[1], rows[2].model_copy(update={"case_sha256": "f" * 64}))
    elif change == "record":
        raw["candidate_set_sha256"] = "f" * 64
        with pytest.raises(ValidationError):
            ScoringBenchmarkObservation.model_validate(raw)
        return
    else:
        raw["inference_peak_rss_bytes"] = 100
        with pytest.raises(ValidationError):
            ScoringBenchmarkObservation.model_validate(raw)
        return
    with pytest.raises(ValueError, match="SET_CHANGED"):
        validate_comparison(rows)


def test_synthetic_baseline_cannot_be_promoted_or_used_in_real_path():
    case = benchmark_fixture("ADAPTATION")
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(mock_configuration()))
    candidates = {c.candidate_id: c.resources for c in case.candidates[:2]}
    with pytest.raises(ValueError, match="BASELINE_EVIDENCE_MISMATCH"):
        scorer.adaptation_context(case.target, case.agent, (case.baseline,), candidates)
    raw = case.model_dump(mode="json")
    raw["baseline"]["execution_evidence"] = "MEASURED"
    with pytest.raises(ValueError, match="SYNTHETIC_EVIDENCE_REQUIRED"):
        ScoringBenchmarkCase.model_validate(raw)
    with pytest.raises(ValueError, match="SYNTHETIC_REQUIRES_MOCK"):
        HarnessScoringAdvisor(DecisionAdvisorService()).adaptation_fixture_context(
            case.target, case.agent, (case.baseline,), candidates
        )


def test_real_worker_rejects_simulated_benchmark(agent, target, tmp_path):
    from tests.unit.test_laya_worker import setup as worker_fixture

    from adaptive_agent_harness.contracts.laya_worker import WorkerRequest

    request, *_ = worker_fixture.__wrapped__(agent, target, tmp_path)
    context = prepare_benchmark(benchmark_fixture("ADAPTATION")).context
    raw = request.model_dump(mode="json")
    raw["context"] = context.model_dump(mode="json")
    with pytest.raises(ValidationError, match="SYNTHETIC_BENCHMARK_FORBIDDEN"):
        WorkerRequest.model_validate(raw)


def test_recommendation_has_no_accuracy_without_oracle_and_worker_is_unknown():
    prepared = prepare_benchmark(benchmark_fixture("ADAPTATION"))
    m1, m2, m3 = prepared.core_candidates
    assert recommendation_metrics(prepared, m1.candidate_id) == {
        "compatibility_violation_rate": 0.0,
        "recommendation_accuracy": None,
    }
    assert recommendation_metrics(prepared, m3.candidate_id)["compatibility_violation_rate"] == 1.0
    assert recommendation_metrics(prepared, None)["compatibility_violation_rate"] is None


def test_baseline_and_candidate_set_changes_invalidate_advice():
    case = benchmark_fixture("ADAPTATION")
    prepared = prepare_benchmark(case)
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(mock_configuration()))
    record = scorer.evaluate(prepared.context)
    m = case.baseline.metrics[0]
    baseline = case.baseline.model_copy(
        update={"metrics": (m.model_copy(update={"value": 0.90}), *case.baseline.metrics[1:])}
    )
    updated = prepare_benchmark(case.model_copy(update={"baseline": baseline}))
    assert case.digest != updated.case_sha256
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        scorer.restore(record, updated.context)
    with pytest.raises(ValueError, match="DUPLICATE_REQUEST"):
        scorer.evaluate(prepared.context)


def test_unsupported_worker_is_not_scored_as_unchanged_resource_proxy():
    case = benchmark_fixture("ADAPTATION")
    raw = case.model_dump(mode="json")
    raw["candidates"][2]["resources"]["cpu_cores"] = 3
    with pytest.raises(ValidationError, match="UNDECLARED_RESOURCE_CHANGE"):
        ScoringBenchmarkCase.model_validate(raw)


def test_phase_timeouts_are_bounded_by_existing_total(agent, target, tmp_path):
    from tests.unit.test_laya_worker import setup as worker_fixture

    from adaptive_agent_harness.contracts.laya_worker import WorkerPlan

    request, *_ = worker_fixture.__wrapped__(agent, target, tmp_path)
    raw = request.plan.model_dump(mode="json")
    raw.update(initialization_timeout_seconds=20, inference_timeout_seconds=10)
    assert WorkerPlan.model_validate(raw).timeout_seconds == 30
    for bad in ({"initialization_timeout_seconds": 21}, {"inference_timeout_seconds": None}):
        with pytest.raises(ValidationError, match="PHASE_TIMEOUT_BUDGET_INVALID"):
            WorkerPlan.model_validate({**raw, **bad})


def test_stage_budgets_used_with_mock_imports_only(agent, target, tmp_path, monkeypatch):
    import sys
    from contextlib import contextmanager
    from types import SimpleNamespace

    from tests.unit.test_laya_worker import setup as worker_fixture

    from adaptive_agent_harness.advisor import time_budget, worker_entry

    request, *_ = worker_fixture.__wrapped__(agent, target, tmp_path)
    request = request.model_copy(
        update={
            "plan": request.plan.model_copy(
                update={"initialization_timeout_seconds": 20, "inference_timeout_seconds": 10}
            )
        }
    )
    budgets = []

    @contextmanager
    def bounded(seconds):
        budgets.append(seconds)
        yield

    def agent_loader(*args, **kwargs):
        return SimpleNamespace(
            predict=lambda state, questions, **limits: {
                "usage": {"truncated": False},
                "answers": {k: {"noul": 0.5} for k in questions},
            }
        )

    monkeypatch.setattr(time_budget, "bounded", bounded)
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(set_num_threads=lambda n: None, set_num_interop_threads=lambda n: None),
    )
    monkeypatch.setitem(sys.modules, "laya", SimpleNamespace(Agent=agent_loader))
    result = worker_entry.infer(request)
    assert budgets == [20, 10] and result["scores"]


def test_stage_timeout_exit_classified_and_cleaned(agent, target, tmp_path):
    from tests.unit.test_interactive_harness import approve
    from tests.unit.test_laya_worker import Backend
    from tests.unit.test_laya_worker import setup as worker_fixture

    from adaptive_agent_harness.advisor.worker import LayaWorkerExecutor
    from adaptive_agent_harness.contracts.integration import IntegrationAction

    request, manager, admission = worker_fixture.__wrapped__(agent, target, tmp_path)

    class Timed(Backend):
        def run(self, request, stage):
            report = super().run(request, stage)
            report["container_exit_code"] = 73
            return report

    receipt = LayaWorkerExecutor(manager, backend=Timed(), admission=admission).run(
        request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    )
    assert receipt.status == "TIMEOUT" and receipt.cleanup_confirmed
    assert receipt.output is None and not receipt.reservation_held
