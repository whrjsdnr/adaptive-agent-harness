"""Adaptive Mock E2E: no source execution, subprocess, network, Docker or real acceptance."""

import json
import socket
import subprocess

import pytest
from pydantic import ValidationError
from tests.integration.test_mock_workflow import (
    alter,
    coordinator,
    observation,
    review,
)
from tests.integration.test_mock_workflow import (
    prepared as prepared,
)
from tests.integration.test_mock_workflow import (
    request as workflow_request,
)

from adaptive_agent_harness.benchmark.bottleneck import BottleneckAnalyzer
from adaptive_agent_harness.benchmark.comparison import BenchmarkComparisonEngine
from adaptive_agent_harness.contracts import ResourceLimits
from adaptive_agent_harness.contracts.adaptation import AdaptationBudget, ConfigurationPatch
from adaptive_agent_harness.contracts.mock_optimization import (
    MockBenchmarkSample,
    MockOptimizationRequest,
    MockOptimizationResult,
    MockTrialFixture,
)
from adaptive_agent_harness.contracts.mock_workflow import MockWorkflowRequest, fingerprint
from adaptive_agent_harness.optimizer.planner import HypothesisGenerator
from adaptive_agent_harness.orchestration.incubation import IncubationEngine
from adaptive_agent_harness.storage.experiments import JsonExperimentStore


@pytest.fixture(autouse=True)
def no_process_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Adaptive Mock E2E must not start processes or network")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)


def sample(seconds=10, **changes):
    return MockBenchmarkSample(
        **{
            **dict(
                wall_seconds=seconds,
                cpu_seconds=4,
                cpu_percent=100,
                peak_ram_bytes=128,
                error_rate=0,
                functional_status="PASS",
                quality_preserved=True,
            ),
            **changes,
        }
    )


def trial(before=2.0, after=4.0, seconds=8, *, safety="PASS", samples=None, **changes):
    return MockTrialFixture(
        patch=ConfigurationPatch(field="resource_limits.cpu_cores", before=before, after=after),
        samples=tuple(samples) if samples is not None else (sample(seconds, **changes),) * 3,
        safety=safety,
    )


def optimize_request(prepared, *, trials=None, baseline=None, **changes):
    _, plan = prepared
    return MockOptimizationRequest(
        **{
            **dict(
                plan=plan,
                baseline_limits=ResourceLimits(cpu_cores=2.0, ram_bytes=2**30),
                baseline_samples=baseline or (sample(),) * 3,
                trials=trials if trials is not None else (trial(), trial(4.0, 8.0, 12)),
                input_sha256="a" * 64,
                evaluator_sha256="b" * 64,
                environment_sha256="c" * 64,
                budget=AdaptationBudget(max_candidates=5, max_runs=20, max_total_seconds=100),
            ),
            **changes,
        }
    )


def test_adaptive_loop_to_porting_fifo_security_reporting_and_cleanup(prepared):
    source, original = prepared
    before = (source / "app.py").read_bytes()
    baseline_hash = fingerprint(original)
    request = optimize_request(prepared)
    result = IncubationEngine.adapt_mock(request)
    assert [o.decision for o in result.outcomes] == ["MOCK_ACCEPTED", "MOCK_REJECTED"]
    assert result.selected_candidate_id == result.outcomes[0].plan.candidate.candidate_id
    assert result.final_specification.resource_limits.cpu_cores == 4.0
    assert result.used_runs == 9 and result.elapsed_simulated_seconds == 90
    assert result.iterations == 2 and result.stop_reason == "NO_SUPPORTED_UNSEEN_CANDIDATE"
    assert result.outcomes[0].comparison.comparison.improvement_fraction.value == pytest.approx(0.2)
    assert (
        result.final_plan.context.harness_specification_kind == "INERT_MOCK_HARNESS_SPECIFICATION"
    )
    assert result.final_plan.context.harness_id == result.final_specification.harness_id
    assert result.final_plan.context.hardware_plan_sha256 == fingerprint(original.hardware)
    assert (
        result.final_plan.context.requirement_report_sha256
        == original.context.requirement_report_sha256
    )
    assert result.final_plan.context.target_sha256 == original.context.target_sha256
    assert fingerprint(original) == baseline_hash
    assert result.outcomes[0].plan.candidate.decision == "UNVALIDATED"
    assert result.verification_status == "UNKNOWN" and not result.real_execution_authorized
    assert all(b.execution_evidence == "SIMULATED" for b in result.baseline)
    assert all(o.comparison.comparison.decision == "INCONCLUSIVE" for o in result.outcomes)
    IncubationEngine.validate_mock_result(result)
    restored = MockOptimizationResult.model_validate_json(result.model_dump_json())
    assert restored == result
    workflow = coordinator()
    queued = alter(
        workflow_request(result.final_plan), limits=result.final_specification.resource_limits
    )
    # No queue/authority is created by evaluation; the new exact review is a separate step.
    assert not workflow.host.requests()
    key = workflow.submit_optimized(result, queued, review(queued))
    assert workflow.dispatch_next() == key
    assert workflow.host.resource_snapshot().reserved_cpu_cores == 4
    workflow.clock.advance(60)
    workflow.set_observation(key, observation(workflow, key, risk="high"))
    report = workflow.tick()[0]
    assert report.reporting.freshness == "FRESH" and report.reporting.current_risk == "high"
    assert report.context.harness_specification_sha256 == fingerprint(result.final_specification)
    assert report.queue.reservation_held and not report.real_execution_authorized
    assert workflow.complete(key).execution_status == "COMPLETED"
    assert workflow.tick()[0].schedule.state == "STOPPED"
    assert not workflow.host.resource_snapshot().reservations
    assert (source / "app.py").read_bytes() == before
    (source.parent / "mock-optimization-result.json").write_text(result.model_dump_json(indent=2))
    (source.parent / "optimized-workflow-result.json").write_text(
        workflow.snapshot(key).model_dump_json(indent=2)
    )


def test_no_improved_candidate_preserves_baseline(prepared):
    request = optimize_request(prepared, trials=(trial(seconds=11),))
    result = IncubationEngine.adapt_mock(request)
    assert len(result.outcomes) == 1
    assert result.outcomes[0].decision == "MOCK_REJECTED"
    assert result.selected_candidate_id is None
    assert fingerprint(result.final_plan) == fingerprint(request.plan)
    assert result.final_specification == result.baseline_specification


def test_unknown_or_denied_safety_never_consumes_candidate_benchmarks(prepared):
    for state, decision in (("UNKNOWN", "INCONCLUSIVE"), ("DENY", "MOCK_REJECTED")):
        result = IncubationEngine.adapt_mock(
            optimize_request(prepared, trials=(trial(safety=state),))
        )
        assert result.outcomes[0].decision == decision
        assert not result.outcomes[0].benchmarks
        assert result.used_runs == 3 and result.selected_candidate_id is None


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"cpu_seconds": 5}, "MOCK_RESOURCE_REGRESSION"),
        ({"peak_ram_bytes": 129}, "MOCK_RESOURCE_REGRESSION"),
        ({"error_rate": 0.1}, "MOCK_ERROR_RATE_REGRESSION"),
        ({"functional_status": "FAIL"}, "CANDIDATE_FUNCTION_OR_QUALITY_FAILED"),
        ({"quality_preserved": False}, "CANDIDATE_FUNCTION_OR_QUALITY_FAILED"),
        ({"peak_ram_bytes": 2**30 + 1}, "MOCK_OBSERVED_RESOURCE_LIMIT"),
    ],
)
def test_latency_improvement_does_not_override_quality_resources_errors(prepared, changes, reason):
    result = IncubationEngine.adapt_mock(optimize_request(prepared, trials=(trial(**changes),)))
    outcome = result.outcomes[0]
    assert outcome.decision == "MOCK_REJECTED" and reason in outcome.reasons
    assert result.selected_candidate_id is None
    assert result.final_specification == result.baseline_specification


def test_cpu_limit_uses_wall_time_from_the_same_run(prepared):
    # The first Run exceeds 4 CPU seconds per wall second. The longest Run
    # must not lend its time budget to that different Run during aggregation.
    request = optimize_request(
        prepared,
        baseline=(sample(cpu_seconds=5),) * 3,
        trials=(
            trial(
                samples=(
                    sample(1, cpu_seconds=4.01),
                    sample(1.01, cpu_seconds=1),
                    sample(1.02, cpu_seconds=1),
                )
            ),
        ),
    )
    result = IncubationEngine.adapt_mock(request)
    assert result.outcomes[0].decision == "MOCK_REJECTED"
    assert "MOCK_OBSERVED_RESOURCE_LIMIT" in result.outcomes[0].reasons
    assert result.selected_candidate_id is None
    assert result.final_specification == result.baseline_specification


@pytest.mark.parametrize(
    "field", ["cpu_seconds", "peak_ram_bytes", "error_rate", "quality_preserved"]
)
def test_unknown_metrics_cannot_be_accepted(prepared, field):
    result = IncubationEngine.adapt_mock(
        optimize_request(prepared, trials=(trial(**{field: None}),))
    )
    assert result.outcomes[0].decision == "INCONCLUSIVE" and result.selected_candidate_id is None
    assert result.verification_status == "UNKNOWN"


def test_runtime_failure_is_not_fabricated_from_cpu_metric(prepared):
    result = IncubationEngine.adapt_mock(
        optimize_request(prepared, baseline=(sample(cpu_percent=None),) * 3)
    )
    assert not result.outcomes and result.selected_candidate_id is None
    assert result.final_specification == result.baseline_specification
    assert result.used_runs == 3


def test_resource_excess_is_rejected_during_planning(prepared):
    result = IncubationEngine.adapt_mock(
        optimize_request(
            prepared,
            trials=(trial(), trial(4.0, 8.0, 7)),
            budget=AdaptationBudget(max_total_seconds=200),
        )
    )
    assert [o.decision for o in result.outcomes] == ["MOCK_ACCEPTED", "MOCK_ACCEPTED"]
    assert result.final_specification.resource_limits.cpu_cores == 8
    assert result.planning_rejections[-1].reason == "TARGET_RESOURCE_LIMIT"
    assert result.planning_rejections[-1].patch.after == 16
    assert result.used_runs == 9


def test_duplicate_observations_never_repeat_an_effective_candidate(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared, trials=(trial(seconds=11),)))
    assert (
        len(result.baseline) == 3
    )  # Three identical pressure observations, one hypothesis operation.
    assert len(result.outcomes) == 1 and result.used_runs == 6
    assert result.stop_reason == "NO_SUPPORTED_UNSEEN_CANDIDATE"
    req = optimize_request(prepared)
    with pytest.raises(ValidationError, match="DUPLICATE_MOCK_TRIAL_FIXTURE"):
        alter(req, trials=(req.trials[0], req.trials[0]))


@pytest.mark.parametrize(
    "changes,stop",
    [
        ({"max_iterations": 1}, "ITERATION_LIMIT"),
        ({"budget": AdaptationBudget(max_candidates=1, max_total_seconds=100)}, "CANDIDATE_LIMIT"),
        (
            {"budget": AdaptationBudget(max_runs=5, max_total_seconds=100)},
            "EXPERIMENT_BUDGET_EXHAUSTED",
        ),
        ({"budget": AdaptationBudget(max_total_seconds=50)}, "EXPERIMENT_BUDGET_EXHAUSTED"),
        ({"budget": AdaptationBudget(max_total_seconds=20)}, "BASELINE_BUDGET_EXHAUSTED"),
    ],
)
def test_iteration_candidate_run_and_simulated_time_budgets(prepared, changes, stop):
    req = optimize_request(prepared, **changes)
    result = IncubationEngine.adapt_mock(req)
    assert result.stop_reason == stop
    assert result.iterations <= min(req.max_iterations, req.budget.max_candidates)
    assert result.used_runs <= req.budget.max_runs
    assert result.elapsed_simulated_seconds <= req.budget.max_total_seconds


def test_no_improvement_limit_and_baseline_goal_stop(prepared):
    req = optimize_request(
        prepared, trials=(trial(seconds=11),), budget=AdaptationBudget(max_no_improvement=1)
    )
    result = IncubationEngine.adapt_mock(req)
    assert result.stop_reason == "NO_IMPROVEMENT_LIMIT" and not result.selected_candidate_id
    result = IncubationEngine.adapt_mock(
        alter(req, budget=AdaptationBudget(target_latency_seconds=10))
    )
    assert result.stop_reason == "GOAL_REACHED" and not result.outcomes


def test_selected_goal_stops_without_testing_more_candidates(prepared):
    req = optimize_request(prepared, budget=AdaptationBudget(target_latency_seconds=8))
    result = IncubationEngine.adapt_mock(req)
    assert result.stop_reason == "GOAL_REACHED" and len(result.outcomes) == 1


def test_missing_trial_or_unknown_cost_does_not_generate_fake_benchmark(prepared):
    for trials in ((), (trial(wall_seconds=None),)):
        result = IncubationEngine.adapt_mock(optimize_request(prepared, trials=trials))
        assert result.used_runs == 3 and not result.selected_candidate_id
        assert not result.outcomes[0].benchmarks


@pytest.mark.parametrize(
    "baseline",
    [
        (sample(wall_seconds=None),) * 3,
        (sample(functional_status="UNKNOWN"),) * 3,
        (sample(),) * 2,
        (sample(warmup=True),) * 3,
    ],
)
def test_insufficient_or_unknown_baseline_preserves_original(prepared, baseline):
    result = IncubationEngine.adapt_mock(optimize_request(prepared, baseline=baseline))
    assert result.stop_reason == "BASELINE_UNKNOWN" and not result.outcomes
    assert result.selected_candidate_id is None
    assert result.final_specification == result.baseline_specification


def test_warmup_excluded_from_statistics_but_included_in_budget(prepared):
    rows = (sample(100, warmup=True),) + (sample(8),) * 3
    result = IncubationEngine.adapt_mock(
        optimize_request(
            prepared,
            trials=(trial(samples=rows),),
            max_iterations=1,
            budget=AdaptationBudget(max_total_seconds=200),
        )
    )
    assert result.outcomes[0].decision == "MOCK_ACCEPTED"
    c = result.outcomes[0].comparison.comparison
    assert c.candidate_statistics["wall_clock"].count == 3
    assert c.candidate_statistics["wall_clock"].median == 8
    assert result.used_runs == 7 and result.elapsed_simulated_seconds == 154


def test_unstable_repetitions_are_inconclusive(prepared):
    rows = (sample(3), sample(8), sample(11))
    result = IncubationEngine.adapt_mock(optimize_request(prepared, trials=(trial(samples=rows),)))
    assert result.outcomes[0].decision == "INCONCLUSIVE"
    assert "UNSTABLE_REPETITIONS" in result.outcomes[0].reasons


def test_real_comparison_and_hypothesis_gates_still_reject_simulated_results(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    candidate = result.outcomes[0]
    actual = BenchmarkComparisonEngine().compare(result.baseline, candidate.benchmarks)
    assert actual.decision == "INCONCLUSIVE" and not actual.comparable
    assert "EXECUTION_NOT_MEASURED" in actual.reasons
    from adaptive_agent_harness.contracts.runtime import BaselinePlan

    findings = BottleneckAnalyzer().analyze_simulated(result.baseline)
    assert (
        HypothesisGenerator().generate(
            result.baseline[0],
            findings,
            result.baseline_specification,
            BaselinePlan(input_sha256="a" * 64, timeout_seconds=1),
        )
        == ()
    )
    with pytest.raises(ValidationError, match="actual execution evidence"):
        alter(candidate.plan.candidate, decision="ACCEPTED", validation=candidate.benchmarks[0])


def test_input_environment_and_target_mismatch_block_comparison(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    rows = result.outcomes[0].benchmarks
    changed = [alter(b, conditions=alter(b.conditions, input_sha256="f" * 64)) for b in rows]
    comparison = BenchmarkComparisonEngine().compare_simulated(result.baseline, changed)
    assert comparison.decision == "INCONCLUSIVE" and not comparison.comparison.comparable


def test_tampered_result_or_non_selected_plan_cannot_reach_fifo(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    workflow = coordinator()
    selected = result.final_plan
    request = alter(workflow_request(selected), limits=result.final_specification.resource_limits)
    forged = result.model_copy(update={"stop_reason": "forged result"})
    with pytest.raises(ValueError, match="MOCK_OPTIMIZATION_RESULT_MISMATCH"):
        workflow.submit_optimized(forged, request, review(request))
    old = workflow_request(result.request.plan)
    with pytest.raises(ValueError, match="MOCK_SELECTED_PLAN_MISMATCH"):
        workflow.submit_optimized(result, old, review(old))
    with pytest.raises(ValueError, match="MOCK_REVIEW_MISMATCH"):
        workflow.submit_optimized(result, request, review(old))
    assert not workflow.host.requests() and not workflow.host.resource_snapshot().reservations


def test_source_or_target_tamper_invalidates_analysis_and_selection(prepared):
    source, original = prepared
    request = optimize_request(prepared)
    result = IncubationEngine.adapt_mock(request)
    with pytest.raises(ValueError, match="WORKFLOW_CONTEXT_MISMATCH"):
        altered = request.model_copy(
            update={
                "plan": original.model_copy(
                    update={
                        "context": original.context.model_copy(update={"target_sha256": "f" * 64})
                    }
                )
            }
        )
        IncubationEngine.adapt_mock(altered)
    (source / "app.py").write_text('raise RuntimeError("changed source must never execute")\n')
    with pytest.raises(ValueError, match="WORKFLOW_SOURCE_OR_EVIDENCE_CHANGED"):
        IncubationEngine.validate_mock_result(result)


def test_store_reuses_atomic_no_overwrite_and_json_replay(prepared, tmp_path):
    directory = tmp_path / "experiments"
    directory.mkdir(mode=0o700)
    store = JsonExperimentStore(directory)
    request = optimize_request(prepared)
    result = IncubationEngine.adapt_mock(request, store=store)
    path = directory / f"{result.session_id}.json"
    before = path.read_bytes()
    restored = MockOptimizationResult.model_validate_json(before)
    IncubationEngine.validate_mock_result(restored)
    with pytest.raises(FileExistsError):
        IncubationEngine.adapt_mock(request, store=store)
    assert path.read_bytes() == before
    assert len(list(directory.iterdir())) == 1


def test_store_failure_does_not_publish_or_mutate_baseline(prepared):
    class FailingStore:
        def save(self, record):
            raise OSError("fixed inert store failure")

    request = optimize_request(prepared)
    before = fingerprint(request.plan)
    with pytest.raises(OSError):
        IncubationEngine.adapt_mock(request, store=FailingStore())
    assert fingerprint(request.plan) == before


def test_unknown_resource_and_non_resource_patch_remain_blocked(prepared):
    req = optimize_request(prepared)
    with pytest.raises(ValueError, match="WORKFLOW_RESOURCE_UNKNOWN"):
        IncubationEngine.adapt_mock(alter(req, baseline_limits=ResourceLimits(cpu_cores=2.0)))
    with pytest.raises(ValidationError, match="RESOURCE_PATCHES_ONLY"):
        MockTrialFixture(patch=ConfigurationPatch(field="timeout_seconds", before=1, after=2))


def test_legacy_json_unchanged_and_new_selected_budget_exact(prepared):
    _, original = prepared
    raw = json.loads(original.model_dump_json())
    assert "mock_harness_specification" not in raw
    assert "hardware_plan_sha256" not in raw["context"]
    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    with pytest.raises(ValidationError, match="MOCK_SELECTED_RESOURCE_BUDGET_MISMATCH"):
        MockWorkflowRequest(
            plan=result.final_plan,
            limits=ResourceLimits(cpu_cores=2.0, ram_bytes=2**30),
            soc_revision="e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b",
        )


def test_improved_vs_baseline_but_worse_than_selected_is_not_adopted(prepared):
    result = IncubationEngine.adapt_mock(
        optimize_request(prepared, trials=(trial(), trial(4.0, 8.0, 9)))
    )
    assert result.outcomes[1].comparison.decision == "MOCK_ACCEPTED"
    assert result.outcomes[1].decision == "MOCK_REJECTED"
    assert "NOT_BETTER_THAN_SELECTED" in result.outcomes[1].reasons
    assert result.selected_candidate_id == result.outcomes[0].plan.candidate.candidate_id
    assert result.final_specification.resource_limits.cpu_cores == 4


def test_integer_cpu_patch_is_equivalent_and_duplicate_is_rejected(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared, trials=(trial(2, 4),)))
    assert result.outcomes[0].decision == "MOCK_ACCEPTED"
    with pytest.raises(ValidationError, match="DUPLICATE_MOCK_TRIAL_FIXTURE"):
        optimize_request(prepared, trials=(trial(2, 4), trial(2.0, 4.0)))


def test_explicit_mock_growth_budget_is_bound_to_request(prepared):
    req = optimize_request(prepared, trials=(trial(cpu_seconds=5),), max_cpu_growth_fraction=0.25)
    result = IncubationEngine.adapt_mock(req)
    assert result.outcomes[0].decision == "MOCK_ACCEPTED"
    changed_request = alter(req, max_cpu_growth_fraction=0)
    with pytest.raises(ValueError, match="MOCK_OPTIMIZATION_RESULT_MISMATCH"):
        IncubationEngine.validate_mock_result(
            result.model_copy(update={"request": changed_request})
        )


def test_tampered_numeric_comparison_cannot_reach_fifo(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    outcome = result.outcomes[0]
    comparison = outcome.comparison.comparison
    changed = alter(
        comparison, improvement_fraction=alter(comparison.improvement_fraction, value=0.99)
    )
    forged = alter(
        result,
        outcomes=(
            alter(outcome, comparison=alter(outcome.comparison, comparison=changed)),
            *result.outcomes[1:],
        ),
    )
    workflow = coordinator()
    queued = workflow_request(forged.final_plan)
    with pytest.raises(ValueError, match="MOCK_OPTIMIZATION_RESULT_MISMATCH"):
        workflow.submit_optimized(forged, queued, review(queued))
    assert not workflow.host.requests()


def test_budget_and_benchmark_context_tampering_is_rejected_by_contract(prepared):
    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    with pytest.raises(ValidationError, match="MOCK_TIME_BUDGET_MISMATCH"):
        alter(result, elapsed_simulated_seconds=1)
    changed = alter(
        result.baseline[0], conditions=alter(result.baseline[0].conditions, input_sha256="f" * 64)
    )
    with pytest.raises(ValidationError, match="MOCK_BENCHMARK_CONTEXT_MISMATCH"):
        alter(result, baseline=(changed, *result.baseline[1:]))


def test_unknown_resources_do_not_override_known_quality_failure(prepared):
    result = IncubationEngine.adapt_mock(
        optimize_request(prepared, trials=(trial(quality_preserved=False, cpu_seconds=None),))
    )
    assert result.outcomes[0].decision == "MOCK_REJECTED"


def test_mock_fixture_cannot_contain_commands_provider_context_or_credentials():
    for name in ("argv", "provider_context", "credential", "stdout"):
        with pytest.raises(ValidationError, match="Extra inputs"):
            MockBenchmarkSample.model_validate({name: "inert forbidden extra field"})


def test_selected_target_candidate_cannot_exceed_host_mock_pool(prepared):
    req = optimize_request(
        prepared,
        trials=(trial(), trial(4.0, 8.0, 7)),
        budget=AdaptationBudget(max_total_seconds=200),
    )
    result = IncubationEngine.adapt_mock(req)
    assert result.final_specification.resource_limits.cpu_cores == 8
    workflow = coordinator()  # Target has 8 cores, this independent Mock Host pool has 4.
    queued = workflow_request(result.final_plan)
    with pytest.raises(ValueError, match="RESOURCE_UNSATISFIABLE"):
        workflow.submit_optimized(result, queued, review(queued))
    assert not workflow.host.requests() and not workflow.host.resource_snapshot().reservations
