"""Official choice semantics with synthetic bytes/modules only; no ML package import."""

import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from tests.unit.test_harness_scoring import case as case_fixture
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_laya import PersonalMock
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor.adapters import LayaAdapter
from adaptive_agent_harness.advisor.laya_choice import (
    QUESTION_ID,
    build_choice_input,
    choice_execution_input,
    parse_choice_result,
    require_staged_choice_model,
    validate_choice_binding,
    validate_choice_input,
)
from adaptive_agent_harness.advisor.personal_worker import PersonalLayaWorkerExecutor
from adaptive_agent_harness.advisor.reasoning import reasoning_support
from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
from adaptive_agent_harness.advisor.service import DecisionAdvisorService, policy_hash
from adaptive_agent_harness.benchmark.scoring import benchmark_fixture, prepare_benchmark
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration, LayaChoiceSignal
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.laya_choice import LayaChoiceInput
from adaptive_agent_harness.contracts.laya_worker import WorkerOutput

case = case_fixture
personal = personal_fixture


@pytest.mark.parametrize("purpose", ["INITIAL", "ADAPTATION"])
def test_personal_wire_state_is_lossless_and_hash_bound(purpose):
    from adaptive_agent_harness.contracts.base import content_hash

    _, context = prepared(purpose)
    typed = build_choice_input(context, allow_simulated_fixture=True)
    wire = choice_execution_input(context, allow_simulated_fixture=True)
    assert isinstance(wire["state"], str)
    if purpose == "INITIAL":
        assert json.loads(wire["state"]) == typed["state"]
    else:
        projected = json.loads(wire["state"])
        assert projected["projection"] == "ADAPTATION_BENCHMARK_SUMMARY_V2"
        assert projected["core_constraints"]["applies_to_all_candidates"] is True
        assert projected["baseline"]["resources"] == typed["state"]["baseline"]["resources"]
        assert [c["resources"] for c in projected["candidates"]] == [
            c["resources"] for c in typed["state"]["candidates"]
        ]
        assert sum(m["count"] for m in projected["baseline"]["metrics_summary"]) == len(
            typed["state"]["baseline"]["metrics"]
        )
        assert "metrics" in typed["state"]["baseline"]
    assert wire["questions"] == typed["questions"]
    signal = parse_choice_result(
        response(context),
        context,
        context.scoring.model,
        allow_simulated_fixture=True,
        execution_payload=wire,
    )
    assert signal.wire_input_sha256 == content_hash(wire)
    validate_choice_binding(context, context.scoring.model, signal)
    with pytest.raises(ValueError, match="WIRE_INPUT_CHANGED"):
        validate_choice_binding(
            context,
            context.scoring.model,
            signal.model_copy(update={"wire_input_sha256": "f" * 64}),
        )


def prepared(purpose):
    fixture = benchmark_fixture(purpose)
    return fixture, prepare_benchmark(fixture).context


def response(context):
    ids = [str(c.candidate_id) for c in context.candidates]
    values = [0.2, 0.5, 0.3] if len(ids) == 3 else [0.4, 0.6] if len(ids) == 2 else [1.0]
    return {
        "answers": {
            QUESTION_ID: {
                "type": "choice",
                "choice": ids[values.index(max(values))],
                "probabilities": dict(zip(ids, values, strict=True)),
                "confidence": 0.0628,
                "answer_confidence": max(values),
                "action": {"act_probability": 0.3},
            }
        },
        "usage": {"truncated": False},
    }


@pytest.mark.parametrize("purpose,count", [("INITIAL", 3), ("ADAPTATION", 2)])
def test_initial_and_adaptation_choice_set(purpose, count):
    fixture, context = prepared(purpose)
    original = fixture.model_dump_json()
    payload = build_choice_input(context, allow_simulated_fixture=True)
    assert validate_choice_input(payload, context, allow_simulated_fixture=True) == payload
    LayaChoiceInput.model_validate(payload)
    question = payload["questions"][QUESTION_ID]
    assert question["type"] == "choice"
    assert len(payload["state"]["candidates"]) == count
    assert set(question["criteria"]) == {str(c.candidate_id) for c in context.candidates}
    if purpose == "ADAPTATION":
        baseline = payload["state"]["baseline"]
        assert baseline["resources"]["cpu_cores"] == 2
        assert baseline["evidence"] == "SIMULATED"
        assert all(m["evidence"] == "SIMULATED" for m in baseline["metrics"])
        assert any(
            c["resource_changes"].get("cpu_cores") == {"before": 2, "after": 3}
            for c in payload["state"]["candidates"]
        )
        with pytest.raises(ValueError, match="SIMULATED"):
            build_choice_input(context)
    signal = parse_choice_result(
        response(context), context, context.scoring.model, allow_simulated_fixture=True
    )
    assert signal.model_selected_candidate_id in {c.candidate_id for c in context.candidates}
    assert not signal.execution_authority and signal.calibration_status == "UNVALIDATED_FOR_AAH"
    assert fixture.model_dump_json() == original


@pytest.mark.parametrize(
    "mutation",
    [
        "id",
        "missing",
        "extra",
        "sum",
        "nan",
        "inf",
        "bool",
        "choice",
        "confidence",
        "authority",
        "question",
        "truncated",
    ],
)
def test_bad_choice_output_rejected(mutation):
    _, context = prepared("INITIAL")
    result = response(context)
    answer = result["answers"][QUESTION_ID]
    first = next(iter(answer["probabilities"]))
    if mutation == "id":
        answer["probabilities"][str(uuid4())] = answer["probabilities"].pop(first)
    elif mutation == "missing":
        answer["probabilities"].pop(first)
    elif mutation == "extra":
        answer["probabilities"][str(uuid4())] = 0.0
    elif mutation == "sum":
        answer["probabilities"][first] = 0.8
    elif mutation in ("nan", "inf"):
        answer["probabilities"][first] = float(mutation)
    elif mutation == "bool":
        answer["probabilities"][first] = True
    elif mutation == "choice":
        answer["choice"] = first  # Not the maximum.
    elif mutation == "confidence":
        answer["confidence"] = 1.2
    elif mutation == "authority":
        answer["action"]["execute"] = True
    elif mutation == "question":
        result["answers"]["additional"] = deepcopy(answer)
    else:
        result["usage"]["truncated"] = True
    with pytest.raises((ValueError, KeyError)):
        parse_choice_result(result, context, context.scoring.model)


def test_duplicate_missing_criteria_and_set_binding():
    _, context = prepared("INITIAL")
    payload = build_choice_input(context)
    first = next(iter(payload["questions"][QUESTION_ID]["criteria"]))
    payload["questions"][QUESTION_ID]["criteria"].pop(first)
    with pytest.raises(ValueError):
        validate_choice_input(payload, context)
    with pytest.raises(ValidationError):
        LayaChoiceInput.model_validate(payload)
    good = parse_choice_result(response(context), context, context.scoring.model)
    raw = good.model_dump(mode="json")
    raw["probabilities"][1] = raw["probabilities"][0]
    with pytest.raises(ValidationError):
        LayaChoiceSignal.model_validate(raw)
    changed = good.model_copy(update={"candidate_set_sha256": "f" * 64})
    with pytest.raises(ValueError, match="EVIDENCE_CHANGED"):
        validate_choice_binding(context, context.scoring.model, changed)


def test_four_decimal_rounding_is_tolerated_without_renormalizing():
    _, context = prepared("INITIAL")
    result = response(context)
    answer = result["answers"][QUESTION_ID]
    answer["probabilities"] = dict.fromkeys(answer["probabilities"], 0.3333)
    answer["answer_confidence"] = 0.3333
    signal = parse_choice_result(result, context, context.scoring.model)
    assert sum(p.probability for p in signal.probabilities) == pytest.approx(0.9999)


def test_model_path_mismatch_blocks_before_router_or_agent(personal, tmp_path):
    request = personal[0]
    for path in ("convaiinnovations/laya", str(tmp_path / "other-model"), request.plan.model_root):
        with pytest.raises(ValueError, match="PATH_MISMATCH"):
            require_staged_choice_model(request, path)
    expected = Path(request.output_root) / "stage/model"
    with pytest.raises(ValueError, match="LOCAL_MODEL_REQUIRED"):
        require_staged_choice_model(request, expected)


@pytest.mark.parametrize("denied", [False, True])
def test_choice_through_worker_adapter_reasoning_and_user_gate(case, personal, denied):
    agent, target, _, proposals = case
    old_request, manager, admission, _ = personal
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=old_request.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    context = HarnessScoringAdvisor(DecisionAdvisorService(config)).initial_context(
        target, agent, proposals
    )
    request = old_request.model_copy(update={"context": context})
    before = context.model_dump_json()

    class Backend(PersonalMock):
        def run(self, req, stage):
            report = super().run(req, stage)
            signal = parse_choice_result(response(context), context, req.plan.model)
            output = report["worker_output"]
            output["choice_signal"] = signal.model_dump(mode="json")
            output["scores"] = [
                {
                    "candidate_id": str(p.candidate_id),
                    "raw_score": p.probability,
                    "score_type": "CHOICE_RELATIVE_PROBABILITY",
                }
                for p in signal.probabilities
            ]
            WorkerOutput.model_validate(output)
            return report

    backend = Backend()
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    if denied:
        approval = approval.model_copy(update={"status": "REQUESTED"})
    adapter = LayaAdapter(
        executor=PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission),
        request=request,
        approval=approval,
        configuration=config,
    )
    record = DecisionAdvisorService(config, adapter=adapter).evaluate_candidates(context)
    assert record.selected_candidate_id is None and not record.execution_authority
    assert context.model_dump_json() == before
    if denied:
        assert backend.calls == 0 and record.status == "ADVISOR_UNAVAILABLE"
    else:
        assert backend.calls == 1 and record.status == "ADVISORY"
        support = reasoning_support(record, config)
        assert support.choice_signal == record.response.choice_signal
        assert all(s.score_type == "CHOICE_RELATIVE_PROBABILITY" for s in support.scores)
        assert not support.execution_authority


def test_choice_worker_uses_local_agent_once_not_router(case, personal, monkeypatch):
    import shutil
    import sys
    from types import SimpleNamespace

    from adaptive_agent_harness.advisor.worker_entry import infer

    agent, target, _, proposals = case
    old_request = personal[0]
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=old_request.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    context = HarnessScoringAdvisor(DecisionAdvisorService(config)).initial_context(
        target, agent, proposals
    )
    request = old_request.model_copy(update={"context": context})
    stage_model = Path(request.output_root) / "stage/model"
    stage_model.mkdir(parents=True)
    for item in request.plan.model_files:
        destination = stage_model / item.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(request.plan.model_root) / item.path, destination)
    calls = []

    class Agent:
        def __init__(self, path, **kwargs):
            assert path == str(stage_model) and kwargs["device"] == "cpu"
            calls.append("local_agent")

        def predict(self, state, questions, **kwargs):
            assert questions[QUESTION_ID]["type"] == "choice"
            assert len(questions) == 1 and len(state["candidates"]) == 3
            calls.append("predict")
            return response(context)

    def prohibited(*_a, **_k):
        pytest.fail("Router or automatic model download must never be used")

    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(set_num_threads=lambda _: None, set_num_interop_threads=lambda _: None),
    )
    monkeypatch.setitem(
        sys.modules, "laya", SimpleNamespace(Agent=Agent, Router=prohibited, load=prohibited)
    )
    monkeypatch.setitem(
        sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=prohibited)
    )
    with pytest.raises(ValueError, match="PATH_MISMATCH"):
        infer(request, model_root="convaiinnovations/laya")
    assert not calls
    output = WorkerOutput.model_validate(infer(request, model_root=str(stage_model)))
    assert output.choice_signal and calls == ["local_agent", "predict"]
    assert len(output.scores) == 3 and all(
        s.score_type == "CHOICE_RELATIVE_PROBABILITY" for s in output.scores
    )


def test_real_adaptation_requires_matching_harness_manifest(case):
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.incubation import HarnessSpecification

    agent, target, baseline, proposals = case
    harness = HarnessSpecification(
        harness_id=baseline.harness_id,
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        target_id=target.target_id,
        version="fixture",
        execution_mode=baseline.conditions.execution_mode,
        argv=("python", "synthetic.py"),
        resource_limits=proposals.candidates[1].resources,
    )
    baseline = baseline.model_copy(
        update={"harness_sha256": content_hash(harness.model_dump(mode="json"))}
    )
    from tests.unit.test_decision_advisor import cfg

    scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg()))
    context = scorer.adaptation_context(
        target,
        agent,
        (baseline,),
        proposals.model_copy(update={"purpose": "ADAPTATION"}),
        baseline_harness=harness,
    )
    payload = build_choice_input(context)
    assert (
        payload["state"]["baseline"]["evidence"] == "MEASURED"
    )  # Synthetic unit fixture, no actual benchmark.
    assert payload["state"]["baseline"]["harness_sha256"] == [baseline.harness_sha256]
    with pytest.raises(ValueError, match="HARNESS_MISMATCH"):
        scorer.adaptation_context(
            target,
            agent,
            (baseline,),
            proposals.model_copy(update={"purpose": "ADAPTATION"}),
            baseline_harness=harness.model_copy(update={"version": "changed"}),
        )
