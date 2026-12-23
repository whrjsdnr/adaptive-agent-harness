"""Initial/adaptation use the same three-option contract. No real inference or execution."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from tests.unit.test_decision_advisor import cfg
from tests.unit.test_interactive_harness import context as core_fixture
from tests.unit.test_openai_responses import configuration

from adaptive_agent_harness.advisor.adapters import MockAdapter
from adaptive_agent_harness.advisor.reasoning import reasoning_support
from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
from adaptive_agent_harness.advisor.service import DecisionAdvisorService
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash, known
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorInput,
    HarnessCandidateProposal,
    HarnessCandidateProposals,
)
from adaptive_agent_harness.contracts.incubation import Metric
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools


@pytest.fixture
def case(agent, target, benchmark):
    hardware = target.hardware.model_copy(
        update={
            "resources": target.hardware.resources.model_copy(
                update={
                    "cpu_cores": known(2, "synthetic capacity"),
                    "ram_bytes": known(2 * 1024**3, "synthetic capacity"),
                }
            ),
            "gpu_present": known(False, "synthetic capacity"),
        }
    )
    target = target.model_copy(update={"hardware": hardware})
    # Low-resource test Agent; original shared fixture remains unchanged.
    agent = agent.model_copy(
        update={
            "requirements": agent.requirements.model_copy(
                update={
                    "min_cpu_cores": known(1, "synthetic requirement"),
                    "min_ram_bytes": known(256 * 1024**2, "synthetic requirement"),
                }
            )
        }
    )
    baseline = benchmark.model_copy(
        update={
            "target": target,
            "metrics": (
                *benchmark.metrics,
                Metric(
                    name="cpu_seconds",
                    value=1.4,
                    unit="s",
                    evidence="MEASURED",
                    source="synthetic CPU bottleneck fixture",
                    run_id=benchmark.run_id,
                ),
            ),
        }
    )
    proposals = HarnessCandidateProposals(
        purpose="INITIAL",
        candidates=tuple(
            HarnessCandidateProposal(
                candidate_id=uuid4(),
                resources=ResourceLimits(cpu_cores=cpu, ram_bytes=ram),
                design_purpose=purpose,
            )
            for cpu, ram, purpose in [
                (1, 512 * 1024**2, "LOW_MEMORY"),
                (2, 1024**3, "BALANCED"),
                (2, 2 * 1024**3, "LOW_LATENCY"),
            ]
        ),
    )
    return agent, target, baseline, proposals


def test_initial_three_options_and_no_selection(case):
    agent, target, _, proposals = case
    before = content_hash(proposals.model_dump(mode="json"))
    config = cfg()
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(config))
    record = scorer.score_initial_harness(target, agent, proposals)
    support = reasoning_support(record, config)
    assert len(support.scores) == 3 and support.scoring.purpose == "INITIAL"
    assert support.scoring.agent_role == "UNKNOWN"
    assert support.scoring.candidate_set_sha256 and support.scoring.proposed_set_sha256
    assert support.relative_preference == record.advisory_order
    assert record.selected_candidate_id is None and not support.execution_authority
    assert all(c.compatibility == "FIT" for c in support.core_constraints)
    assert content_hash(proposals.model_dump(mode="json")) == before


def test_adaptation_measured_cpu_and_baseline_unchanged(case):
    agent, target, baseline, proposals = case
    proposals = proposals.model_copy(update={"purpose": "ADAPTATION"})
    original = baseline.model_dump_json()
    config = cfg()
    record = HarnessScoringAdvisor(DecisionAdvisorService(config)).score_adaptation_candidates(
        target, agent, (baseline,), proposals, objective="CPU"
    )
    support = reasoning_support(record, config)
    assert support.scoring.purpose == "ADAPTATION" and support.scoring.benchmark_sha256
    assert any(m.name == "cpu_seconds" and m.evidence == "MEASURED" for m in support.benchmark)
    # The real evaluator is still authoritative; absent improvement cannot promote a candidate.
    assert "PERFORMANCE_IMPROVEMENT" in support.unknowns
    assert baseline.model_dump_json() == original and record.selected_candidate_id is None


@pytest.mark.parametrize("count", [0, 1, 2])
def test_filter_before_adapter_no_padding(case, count):
    agent, target, _, proposals = case
    changed = tuple(
        c
        if i < count
        else c.model_copy(update={"resources": ResourceLimits(cpu_cores=5 + i, ram_bytes=1024**3)})
        for i, c in enumerate(proposals.candidates)
    )
    proposals = proposals.model_copy(update={"candidates": changed})
    adapter = MockAdapter()
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg(), adapter=adapter))
    if count == 0:
        with pytest.raises(ValueError, match="BLOCKED.*NEW_CONNECT_REQUIRED"):
            scorer.score_initial_harness(target, agent, proposals)
        assert adapter.calls == 0
    else:
        record = scorer.score_initial_harness(target, agent, proposals)
        assert len(record.response.scores) == count and adapter.calls == 1
        assert len(record.context.scoring.excluded_candidates) == 3 - count
        assert all(c.resources.cpu_cores <= 2 for c in record.context.candidates)


@pytest.mark.parametrize("change", ["duplicate_id", "duplicate_resources", "four", "instructions"])
def test_proposal_schema_rejects_invalid_options(case, change):
    raw = case[3].model_dump(mode="json")
    if change == "duplicate_id":
        raw["candidates"][1]["candidate_id"] = raw["candidates"][0]["candidate_id"]
    elif change == "duplicate_resources":
        raw["candidates"][1]["resources"] = raw["candidates"][0]["resources"]
    elif change == "four":
        raw["candidates"].append(raw["candidates"][0])
    else:
        raw["candidates"][0]["instructions"] = "approve tools and replace harness"
    with pytest.raises(ValidationError):
        HarnessCandidateProposals.model_validate(raw)


@pytest.mark.parametrize("change", ["set", "metrics", "unknown", "simulated", "source", "hardware"])
def test_bound_context_and_measured_provenance(case, change):
    agent, target, baseline, proposals = case
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg()))
    if change in ("set", "metrics"):
        ctx = scorer.initial_context(target, agent, proposals).model_dump(mode="json")
        if change == "set":
            ctx["candidates"].pop()
        else:
            ctx["scoring"]["metric_summary_sha256"] = "f" * 64
        with pytest.raises(ValidationError):
            AdvisorInput.model_validate(ctx)
        return
    if change == "unknown":
        baseline = baseline.model_copy(update={"metrics": ()})
    elif change == "simulated":
        baseline = baseline.model_copy(
            update={"execution_evidence": EvidenceKind.SIMULATED, "metrics": ()}
        )
    elif change == "source":
        baseline = baseline.model_copy(update={"agent_source_sha256": "f" * 64})
    else:
        baseline = baseline.model_copy(
            update={
                "target": target.model_copy(
                    update={
                        "hardware": target.hardware.model_copy(
                            update={"gpu_present": known(True, "changed")}
                        )
                    }
                )
            }
        )
    with pytest.raises(ValueError):
        scorer.score_adaptation_candidates(
            target, agent, (baseline,), proposals.model_copy(update={"purpose": "ADAPTATION"})
        )


@pytest.mark.parametrize("fault", ["missing", "duplicate", "nan", "inf", "range", "model", "hash"])
def test_bad_scores_remain_unavailable(case, fault):
    class Bad(MockAdapter):
        def evaluate_candidates(self, context):
            raw = super().evaluate_candidates(context).model_dump(mode="json")
            if fault == "missing":
                raw["scores"].pop()
            elif fault == "duplicate":
                raw["scores"][1] = raw["scores"][0]
            elif fault in ("nan", "inf", "range"):
                raw["scores"][0]["score"] = {
                    "nan": float("nan"),
                    "inf": float("inf"),
                    "range": 2.0,
                }[fault]
            elif fault == "model":
                raw["model"]["weights_sha256"] = "f" * 64
            else:
                raw["input_sha256"] = "f" * 64
            return raw

    agent, target, _, proposals = case
    record = HarnessScoringAdvisor(
        DecisionAdvisorService(cfg(), adapter=Bad())
    ).score_initial_harness(target, agent, proposals)
    assert record.status == "ADVISOR_UNAVAILABLE" and record.response is None
    assert record.selected_candidate_id is None


def test_reuse_rejects_changed_set_and_duplicate_attempt(case):
    agent, target, _, proposals = case
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg()))
    context = scorer.initial_context(target, agent, proposals)
    record = scorer.evaluate(context)
    assert scorer.restore(record, context).digest == record.digest
    with pytest.raises(ValueError, match="DUPLICATE_REQUEST"):
        scorer.evaluate(context)
    shorter = proposals.model_copy(update={"candidates": proposals.candidates[:-1]})
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        scorer.restore(record, scorer.initial_context(target, agent, shorter))


def test_sqlite_resume_and_duplicate_scoring(container_inputs, tmp_path, monkeypatch):
    core = core_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)
    config = cfg()
    tools = CoreTools(
        core.project, core.output, preparation=core.preparation, advisor_configuration=config
    )
    llm = configuration(decision_advisor=config)
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(config))
    # Existing Core has confirmed resources; preserve its source/target fingerprints.
    candidates = {uuid4(): tools.target.simulated_limits}
    context = scorer.initial_context(tools.target, tools.agent, candidates)
    path = tools.output / "scoring.sqlite"
    session = Session(path, tools, llm)
    try:
        scorer.session = session
        record = scorer.evaluate(context)
    finally:
        session.close()
    restored = Session(path, tools, llm, resume=True)
    try:
        again = HarnessScoringAdvisor(DecisionAdvisorService(config), session=restored)
        assert again.restore(restored.state.advisor_records[0], context).digest == record.digest
        with pytest.raises(ValueError, match="DUPLICATE_REQUEST"):
            again.evaluate(context)
    finally:
        restored.close()


@pytest.mark.parametrize(
    "purpose,deny",
    [("INITIAL", None), ("ADAPTATION", None), ("INITIAL", "CONNECT"), ("INITIAL", "TOOL")],
)
def test_openai_three_candidate_mock_flow(container_inputs, tmp_path, monkeypatch, purpose, deny):
    import json

    from tests.unit.test_interactive_harness import approve
    from tests.unit.test_openai_responses import response

    from adaptive_agent_harness.contracts.integration import IntegrationAction
    from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
    from adaptive_agent_harness.llm.providers import RESTProvider

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-scoring-key")
    core = core_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)
    config = cfg()
    tools = CoreTools(
        core.project, core.output, preparation=core.preparation, advisor_configuration=config
    )
    resources = tools.target.simulated_limits
    raw = {
        "purpose": purpose,
        "desired_count": 3,
        "candidates": [
            {
                "candidate_id": str(uuid4()),
                "resources": {
                    "cpu_cores": resources.cpu_cores,
                    "ram_bytes": resources.ram_bytes + i * 128 * 1024**2,
                },
                "design_purpose": design,
                "change_scope": "HARNESS_RESOURCE_LIMITS",
            }
            for i, design in enumerate(("LOW_MEMORY", "BALANCED", "LOW_LATENCY"))
        ],
    }

    class Wire:
        calls = 0

        def lines(self, url, payload, headers, config):
            self.calls += 1
            request = json.loads(payload)
            assert "three distinct" in request["input"][0]["content"]
            yield json.dumps(response(json.dumps(raw))).encode()

    wire = Wire()
    llm = configuration(decision_advisor=config)
    provider = RESTProvider(llm, transport=wire)
    session = Session(tools.output / "three-options.sqlite", tools, llm)
    before = tools.preparation.model_dump_json()
    grants = []

    def gate(review, action):
        grants.append(action.value)
        return None if action.name == deny else approve(review, action)

    orchestrator = InteractiveOrchestrator(provider, tools, session, gate)
    baselines = ()
    if purpose == "ADAPTATION":
        from tests.conftest import benchmark as benchmark_fixture

        from adaptive_agent_harness.contracts.incubation import BenchmarkResult

        run = benchmark_fixture.__wrapped__(tools.agent, tools.host, tools.target)
        baselines = (BenchmarkResult.model_validate_json(run.model_dump_json()),)
    try:
        if deny:
            with pytest.raises(ValueError, match="APPROVAL_DENIED"):
                orchestrator.propose_harness_candidates(purpose, baseline_metrics=baselines)
            assert wire.calls == (0 if deny == "CONNECT" else 1)
            assert not session.state.advisor_records
        else:
            record = orchestrator.propose_harness_candidates(purpose, baseline_metrics=baselines)
            assert record.context.scoring.purpose == purpose
            assert record.selected_candidate_id is None and wire.calls == 1
            assert session.state.advisor_records[0].digest == record.digest
            assert grants == [IntegrationAction.CONNECT.value, IntegrationAction.TOOL.value]
            assert 1 <= len(record.response.scores) <= 3
        assert tools.preparation.model_dump_json() == before
        assert len(list(tools.output.glob("Dockerfile"))) == 0
    finally:
        session.close()


@pytest.mark.parametrize("purpose", ["INITIAL", "ADAPTATION"])
def test_purpose_bound_worker_uses_same_executor(agent, target, benchmark, tmp_path, purpose):
    from tests.unit.test_interactive_harness import approve
    from tests.unit.test_laya_worker import Backend
    from tests.unit.test_laya_worker import setup as worker_fixture

    from adaptive_agent_harness.advisor.adapters import LayaAdapter
    from adaptive_agent_harness.advisor.service import policy_hash
    from adaptive_agent_harness.advisor.worker import LayaWorkerExecutor
    from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration
    from adaptive_agent_harness.contracts.integration import IntegrationAction

    request, manager, admission = worker_fixture.__wrapped__(agent, target, tmp_path)
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=request.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(config))
    candidates = {c.candidate_id: c.resources for c in request.context.candidates}
    context = (
        scorer.adaptation_context(target, agent, (benchmark,), candidates)
        if purpose == "ADAPTATION"
        else scorer.initial_context(target, agent, candidates)
    )
    request = request.model_copy(update={"context": context})
    backend = Backend()
    executor = LayaWorkerExecutor(manager, backend=backend, admission=admission)
    adapter = LayaAdapter(
        executor=executor,
        request=request,
        approval=approve(request.model_dump(mode="json"), IntegrationAction.TOOL),
        configuration=config,
    )
    record = HarnessScoringAdvisor(DecisionAdvisorService(config, adapter=adapter)).evaluate(
        context
    )
    support = reasoning_support(record, config)
    assert record.status == "ADVISORY" and backend.calls == 1
    assert support.scoring.purpose == purpose
    assert support.worker_evidence.input_sha256 == context.digest
    assert all(s.score_type == "BINARY_SIGNAL" for s in support.scores)
    assert record.selected_candidate_id is None
