"""Synthetic advisor outputs only. Never download, load or run Laya/OpenAI/Agent code."""

import time
from uuid import NAMESPACE_URL, uuid5

import pytest
from pydantic import ValidationError
from tests.unit.test_adaptation import adaptation_case as adaptation_fixture
from tests.unit.test_interactive_harness import Model, approve
from tests.unit.test_interactive_harness import context as core_fixture

from adaptive_agent_harness.advisor.adapters import MOCK_MODEL, MockAdapter
from adaptive_agent_harness.advisor.service import DecisionAdvisorService, policy_hash
from adaptive_agent_harness.contracts import ResourceLimits, known
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorConfiguration,
    AdvisorInput,
    AdvisorModel,
    AdvisorRecord,
    FailureEvidence,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.llm import LLMConfiguration, ModelResponse, ModelToolCall
from adaptive_agent_harness.contracts.optimization import ComparisonPolicy
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator, deadline
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools
from adaptive_agent_harness.optimizer.advisor import candidate_context, compare_with_advice
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


@pytest.fixture
def core_context(container_inputs, tmp_path, monkeypatch):
    return core_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)


@pytest.fixture
def adaptation_case(container_inputs, tmp_path):
    return adaptation_fixture.__wrapped__(container_inputs, tmp_path)


@pytest.fixture
def context(agent, target):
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
    candidates = {
        uuid5(NAMESPACE_URL, k): ResourceLimits(cpu_cores=cpu, ram_bytes=ram)
        for k, cpu, ram in [("A", 1, 512 * 1024**2), ("B", 2, 1024**3), ("C", 2, 2 * 1024**3)]
    }
    return candidate_context(agent, target, candidates, objective="LATENCY")


def cfg(**changes):
    return AdvisorConfiguration(
        mode="ADVISORY",
        backend="MOCK",
        model=MOCK_MODEL,
        reviewed_policy_sha256=policy_hash(),
        **changes,
    )


def test_disabled_no_adapter_no_core_order_change(context):
    adapter = MockAdapter()
    record = DecisionAdvisorService(adapter=adapter).evaluate_candidates(context)
    assert record.status == "DISABLED" and adapter.calls == 0
    assert record.core_order == tuple(c.candidate_id for c in context.candidates)
    assert not record.advisory_order and record.selected_candidate_id is None
    assert (
        LLMConfiguration(provider="openai", model="gpt-5.4-mini")
        .model_dump()
        .get("decision_advisor")
        is None
    )
    assert "decision_advisor" not in LLMConfiguration(
        provider="openai", model="gpt-5.4-mini"
    ).model_dump(mode="json")


def test_high_score_incompatible_candidate_not_eligible(context):
    scores = {c.candidate_id: v for c, v in zip(context.candidates, [0.99, 0.4, 0.2], strict=True)}
    record = DecisionAdvisorService(cfg(), adapter=MockAdapter(scores)).evaluate_candidates(context)
    assert record.status == "ADVISORY" and record.evidence_kind == "MOCK_VERIFIED"
    first = context.candidates[0].candidate_id
    assert record.advisory_order[0] == first
    assert context.candidates[0].compatibility != "FIT"
    assert first not in record.eligible_candidate_ids
    assert record.selected_candidate_id is None and not record.execution_authority
    assert all(s.confidence is None for s in record.response.scores)


@pytest.mark.parametrize("mode", ["EVALUATED", "ADVISORY"])
def test_explicit_policy_and_evaluated_gate(mode):
    with pytest.raises(ValidationError):
        AdvisorConfiguration(mode=mode)


def test_stale_policy_no_adapter_call(context):
    config = cfg().model_copy(update={"reviewed_policy_sha256": "f" * 64})
    adapter = MockAdapter()
    record = DecisionAdvisorService(config, adapter=adapter).evaluate_candidates(context)
    assert record.error_code == "POLICY_CHANGED" and adapter.calls == 0


@pytest.mark.parametrize(
    "mutation",
    ["duplicate", "missing", "foreign", "score", "nan", "extra", "rank", "model", "evidence"],
)
def test_untrusted_response_rejected(context, mutation):
    good = MockAdapter().evaluate_candidates(context).model_dump(mode="json")
    if mutation == "duplicate":
        good["scores"][1] = good["scores"][0]
    elif mutation == "missing":
        good["scores"].pop()
    elif mutation == "foreign":
        good["scores"][0]["candidate_id"] = str(uuid5(NAMESPACE_URL, "foreign"))
    elif mutation == "score":
        good["scores"][0]["score"] = 2
    elif mutation == "nan":
        good["scores"][0]["score"] = float("nan")
    elif mutation == "extra":
        good["execution_authority"] = True
    elif mutation == "rank":
        good["scores"][0]["rank"] = 1
    elif mutation == "model":
        good["model"]["weights_sha256"] = "e" * 64
    else:
        good["input_sha256"] = "e" * 64

    class Bad(MockAdapter):
        def evaluate_candidates(self, context):
            return good

    record = DecisionAdvisorService(cfg(), adapter=Bad()).evaluate_candidates(context)
    assert record.status == "ADVISOR_UNAVAILABLE" and record.response is None
    assert not record.advisory_order and not record.execution_authority
    assert record.error_code in ("MODEL_CHANGED", "EVIDENCE_CHANGED", "INVALID_RESPONSE")


@pytest.mark.parametrize(
    "error,code",
    [
        (ModuleNotFoundError, "MODEL_NOT_INSTALLED"),
        (TimeoutError, "TIMEOUT"),
        (MemoryError, "OOM"),
        (RuntimeError, "ADAPTER_ERROR"),
    ],
)
def test_adapter_failure_no_sensitive_exception_persistence(context, error, code):
    class Bad(MockAdapter):
        def evaluate_candidates(self, context):
            raise error("sensitive-fixture-secret-do-not-save")

    record = DecisionAdvisorService(cfg(), adapter=Bad()).evaluate_candidates(context)
    assert record.status == "ADVISOR_UNAVAILABLE" and record.error_code == code
    assert "sensitive-fixture-secret" not in record.model_dump_json()


def test_laya_boundary_never_imports_models(context, monkeypatch):
    import builtins

    original = builtins.__import__

    def guard(name, *args, **kwargs):
        if name.split(".")[0] in ("laya", "torch"):
            raise AssertionError("External model import forbidden")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guard)
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        reviewed_policy_sha256=policy_hash(),
        model=AdvisorModel(
            model_id="convaiinnovations/laya-multilingual",
            revision="1" * 40,
            weights_sha256="b" * 64,
        ),
    )
    record = DecisionAdvisorService(config).evaluate_candidates(context)
    assert record.error_code == "MODEL_EXECUTION_NOT_APPROVED"


def test_timeout_inside_outer_tool_deadline(context):
    class Slow(MockAdapter):
        def evaluate_candidates(self, context):
            time.sleep(0.05)
            return super().evaluate_candidates(context)

    with deadline(1):
        record = DecisionAdvisorService(
            cfg(timeout_seconds=0.005), adapter=Slow()
        ).evaluate_candidates(context)
    assert record.error_code == "TIMEOUT"


def test_busy_and_mock_memory_budget(context):
    service = DecisionAdvisorService(cfg())
    service._lock.acquire()
    try:
        assert service.evaluate_candidates(context).error_code == "BUSY"
    finally:
        service._lock.release()

    class Big(MockAdapter):
        def evaluate_candidates(self, context):
            return (
                super()
                .evaluate_candidates(context)
                .model_copy(update={"simulated_memory_peak_bytes": 3 * 1024**3})
            )

    assert (
        DecisionAdvisorService(cfg(), adapter=Big()).evaluate_candidates(context).error_code
        == "OOM"
    )
    service.evaluate_candidates(context)
    adapter = service._adapter
    service.close()
    assert adapter.closed and service._adapter is None


def test_duplicate_input_and_sensitive_input_fields(context):
    with pytest.raises(ValidationError):
        AdvisorInput.model_validate(
            {**context.model_dump(), "candidates": (context.candidates[0],) * 2}
        )
    with pytest.raises(ValidationError):
        AdvisorInput.model_validate({**context.model_dump(), "credential": "synthetic-secret"})


def test_input_output_limits_preserve_core(context):
    adapter = MockAdapter()
    record = DecisionAdvisorService(cfg(max_input_bytes=1024), adapter=adapter).evaluate_candidates(
        context
    )
    assert record.error_code == "INPUT_LIMIT" and adapter.calls == 0
    record = DecisionAdvisorService(cfg(max_output_bytes=1024)).evaluate_candidates(context)
    assert record.error_code == "INVALID_RESPONSE" and record.response is None


def test_sqlite_save_failure_does_not_publish_advice(core_context, monkeypatch):
    configuration = cfg()
    tools = core_context
    session = Session(
        tools.output / "save-failure.sqlite",
        tools,
        LLMConfiguration(provider="openai", model="gpt-5.4-mini", decision_advisor=configuration),
    )
    context = candidate_context(
        tools.agent,
        tools.target,
        {uuid5(NAMESPACE_URL, "persist-failure"): tools.target.simulated_limits},
    )
    record = DecisionAdvisorService(configuration).evaluate_candidates(context)

    def fail(*args, **kwargs):
        raise OSError("synthetic persistence failure")

    monkeypatch.setattr(session.store, "save", fail)
    try:
        with pytest.raises(OSError):
            session.record_advice(record)
        assert session.failed and not session.state.advisor_records
    finally:
        session.close()


def test_evidence_tamper_and_policy_resume(context):
    service = DecisionAdvisorService(cfg())
    record = service.evaluate_candidates(context)
    raw = record.model_dump(mode="json")
    raw["input_sha256"] = "e" * 64
    with pytest.raises(ValidationError):
        AdvisorRecord.model_validate(raw)
    changed = record.model_copy(
        update={
            "configuration": record.configuration.model_copy(
                update={"reviewed_policy_sha256": "d" * 64}
            )
        }
    )
    with pytest.raises(ValueError):
        service.restore(changed)


def test_single_compatibility_and_failure_methods(context):
    service = DecisionAdvisorService(cfg())
    one = context.model_copy(update={"task": "COMPATIBILITY", "candidates": context.candidates[:1]})
    assert service.score_compatibility(one).status == "ADVISORY"
    failure = context.model_copy(
        update={
            "task": "FAILURE_CAUSE",
            "candidates": (),
            "failures": (FailureEvidence(kind="OOM", evidence_sha256="a" * 64, observed=True),),
        }
    )
    record = service.classify_failure(failure)
    assert record.response.failure_ranking == ("OOM",)
    assert not record.execution_authority


def test_actual_evaluator_keeps_baseline(context, adaptation_case):
    ctx, *_ = adaptation_case
    baseline = ctx["baseline"]
    expected = ExperimentEvaluator(require_resource_evidence=True).compare(
        baseline, baseline, policy=ComparisonPolicy()
    )
    result, record = compare_with_advice(
        baseline,
        baseline,
        policy=ComparisonPolicy(),
        context=context,
        advisor=DecisionAdvisorService(cfg()),
        evaluator=ExperimentEvaluator(require_resource_evidence=True),
    )
    assert result[0] == expected[0] and result[0] != "IMPROVED"
    assert result[1].decision == expected[1].decision
    assert record.status == "ADVISORY" and record.selected_candidate_id is None


def test_core_disabled_output_identical(core_context):
    review = core_context.review("compare_compatibility", {})
    before = core_context.execute(review, approve(review, IntegrationAction.TOOL))
    # Keep the same Core snapshot: fresh analysis assigns new Agent/Target UUIDs.
    disabled = core_context
    disabled.advisor_configuration = AdvisorConfiguration()
    review2 = disabled.review("compare_compatibility", {})
    after = disabled.execute(review2, approve(review2, IntegrationAction.TOOL))
    assert content_hash(before.data) == content_hash(after.data)
    assert "decision_advice" not in after.data


def test_openai_mock_advice_atomic_sqlite_resume(core_context):
    config = cfg()
    tools = CoreTools(
        core_context.project,
        core_context.output,
        preparation=core_context.preparation,
        advisor_configuration=config,
    )
    llm = LLMConfiguration(
        provider="openai", model="gpt-5.4-mini", tools_supported=True, decision_advisor=config
    )
    path = tools.output / "advice.sqlite"
    session = Session(path, tools, llm)
    response = ModelResponse(
        calls=(ModelToolCall(call_id="call_advisor", name="compare_compatibility"),),
        input_tokens=1,
        output_tokens=1,
    )
    model = Model([response], llm)

    def gate(review, action):
        if action == IntegrationAction.CONNECT and model.calls == 1:
            return None
        return approve(review, action)

    loop = InteractiveOrchestrator(model, tools, session, gate)
    with pytest.raises(ValueError, match="APPROVAL_DENIED"):
        loop.turn("synthetic harness advice", stream=False)
    assert len(session.state.advisor_records) == 1
    record = session.state.advisor_records[0]
    assert record.status == "ADVISORY"
    assert any(
        e.kind == "ADVISOR" and e.result_sha256 == record.digest
        for e in session.state.reports.audit
    )
    session.close()
    restored = Session(path, tools, llm, resume=True)
    try:
        assert DecisionAdvisorService(config).restore(restored.state.advisor_records[0]) == record
        assert model.calls == 1
        grant = approve(record.model_dump(mode="json"), IntegrationAction.SESSION_OPEN)
        with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
            grant.require(IntegrationAction.TOOL, record.digest)
        with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
            grant.require(IntegrationAction.CONNECT, record.digest)
    finally:
        restored.close()
    with SQLiteHarnessStateStore(path) as store:
        store._connection.execute("UPDATE audit SET digest=? WHERE sequence=1", ("e" * 64,))
    with pytest.raises(HarnessStateError):
        SQLiteHarnessStateStore(path, read_only=True)


def test_resume_rejects_changed_hardware(core_context, monkeypatch):
    configuration = cfg()
    tools = CoreTools(
        core_context.project,
        core_context.output,
        preparation=core_context.preparation,
        advisor_configuration=configuration,
    )
    llm = LLMConfiguration(provider="openai", model="gpt-5.4-mini", decision_advisor=configuration)
    path = tools.output / "hardware-change.sqlite"
    Session(path, tools, llm).close()
    ram = tools.host.hardware.resources.ram_bytes
    host = tools.host.model_copy(
        update={
            "hardware": tools.host.hardware.model_copy(
                update={
                    "resources": tools.host.hardware.resources.model_copy(
                        update={"ram_bytes": ram.model_copy(update={"value": ram.value // 2})}
                    )
                }
            )
        }
    )
    monkeypatch.setattr("adaptive_agent_harness.llm.tools.local_profile", lambda: host)
    changed = CoreTools(
        tools.project,
        tools.output,
        preparation=tools.preparation,
        advisor_configuration=configuration,
    )
    with pytest.raises(ValueError, match="RESUME_CONTEXT_CHANGED"):
        Session(path, changed, llm, resume=True)
