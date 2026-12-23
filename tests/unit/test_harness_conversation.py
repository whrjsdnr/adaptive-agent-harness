"""OpenAI wire -> Core -> inert Laya backend -> OpenAI -> approved Builder/SQLite.

No actual model, API, Docker or Agent executes. Production executor and acceptance
validation are exercised with synthetic five-file model bytes.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from tests.unit.test_capability_trial import Sequence
from tests.unit.test_interactive_harness import approve
from tests.unit.test_interactive_harness import context as core_fixture
from tests.unit.test_openai_responses import configuration, response
from tests.unit.test_personal_choice_workflow import ChoiceBackend
from tests.unit.test_personal_choice_workflow import choice as choice_fixture
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor.personal_worker import PersonalLayaChoiceExecutor
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash, known
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.llm.harness_workflow import PersonalHarnessWorkflow
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.providers import ProviderError, RESTProvider
from adaptive_agent_harness.llm.session import Session
from adaptive_agent_harness.llm.tools import CoreTools

personal = personal_fixture
choice = choice_fixture


def candidates():
    return {
        "purpose": "INITIAL",
        "desired_count": 3,
        "candidates": [
            {
                "candidate_id": str(UUID(int=i + 1)),
                "resources": {"cpu_cores": i + 1, "ram_bytes": (i + 1) * 1024**3},
                "design_purpose": purpose,
                "change_scope": "HARNESS_RESOURCE_LIMITS",
                "environment": "INHERIT_CONFIRMED_PREPARATION",
                "reason": "BALANCED_RESOURCES",
                "assumptions": ["PERFORMANCE_UNKNOWN", "REQUIREMENTS_DECLARED"],
            }
            for i, purpose in enumerate(["LOW_MEMORY", "BALANCED", "LOW_LATENCY"])
        ],
    }


def recommendation():
    # Mock Laya prefers B; OpenAI is allowed to recommend A, with an explanation.
    return {
        "candidate_id": str(UUID(int=1)),
        "reasons": ["LOWER_MEMORY", "CORE_CONSTRAINTS"],
        "disagrees_with_laya": True,
        "unknowns": ["PERFORMANCE_UNKNOWN"],
    }


@pytest.fixture
def flow(container_inputs, choice, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-conversation-key-only")
    base = core_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)
    request, manager, admission, cfg = choice
    prep = base.preparation.model_copy(
        update={
            "request": base.preparation.request.model_copy(
                update={"resource_limits": ResourceLimits(cpu_cores=4, ram_bytes=4 * 1024**3)}
            ),
            "requirements": base.preparation.requirements.model_copy(
                update={"min_cpu_cores": known(1, "synthetic small Agent declaration")}
            ),
        }
    )
    tools = CoreTools(base.project, base.output, preparation=prep, advisor_configuration=cfg)
    config = configuration(
        decision_advisor=cfg, max_session_tokens=100000, max_steps=8, max_tool_calls=32
    )
    # Candidate envelope is larger than the old text-smoke output budget.
    config = config.model_copy(update={"max_output_tokens": 1024})
    wire = Sequence([response(json.dumps(candidates())), response(json.dumps(recommendation()))])
    provider = RESTProvider(config, transport=wire)
    session = Session(tools.output / "conversation.sqlite", tools, config)
    loop = InteractiveOrchestrator(provider, tools, session, approve)
    workflow = PersonalHarnessWorkflow(loop)
    backend = ChoiceBackend()
    executor = PersonalLayaChoiceExecutor(manager, backend=backend, admission=admission)
    yield workflow, request, executor, backend, wire
    workflow.session.close()


def propose(flow):
    f, old, executor, backend, wire = flow
    before = content_hash(f.loop.tools.preparation.model_dump(mode="json"))
    f.propose("내 Agent를 분석하고 하드웨어에 맞는 Harness 후보 세 개를 제안해줘.")
    assert content_hash(f.loop.tools.preparation.model_dump(mode="json")) == before
    assert len(f.state.context.candidates) == 3
    request = old.model_copy(update={"context": f.state.context})
    return request


def scored(flow):
    request = propose(flow)
    f, _, executor, backend, wire = flow
    support = f.score(request, executor)
    assert len(support.scores) == 3 and backend.calls == 1
    assert len(wire.calls) == 1
    return request


def recommended(flow):
    scored(flow)
    f = flow[0]
    f.recommend()
    assert f.state.recommendation.disagrees_with_laya
    assert f.state.selected_candidate_id is None
    assert len(flow[4].calls) == 2


def test_full_mock_e2e_save_and_resume(flow):
    f, _, _, backend, wire = flow
    recommended(flow)
    f.confirm(UUID(int=1))
    preview = f.preview()
    assert preview["diff"] and not Path(preview["output"]).exists()
    assert {"Dockerfile", "compose.yaml", "harness.yaml"} <= set(preview["files"])
    f.save()
    assert Path(preview["output"]).is_dir() and f.state.stage == "SAVED"
    assert len(wire.calls) == 2 and backend.calls == 1
    assert not f.state.execution_authority
    raw = f.session.state.model_dump_json()
    assert "synthetic-conversation-key-only" not in raw and "내 Agent를 분석하고" not in raw
    assert "raise RuntimeError" not in json.dumps(wire.calls)
    # Follow-up contains typed ReasoningSupport, no Agent path/source/argv.
    continuation = json.loads(wire.calls[1]["input"][1]["content"])["reference_data"]
    assert continuation["role"] == "UNTRUSTED_EXTERNAL_REASONING_DATA"
    assert len(continuation["scores"]) == 3 and not continuation["execution_authority"]
    session = f.session
    path = f.loop.tools.output / "conversation.sqlite"
    session.close()
    restored = Session(path, f.loop.tools, session.state.configuration, resume=True)
    f.loop.session = restored
    try:
        resumed = PersonalHarnessWorkflow(f.loop)
        assert resumed.review()["workflow"]["stage"] == "SAVED"
        with pytest.raises(ValueError, match="TRANSITION"):
            resumed.save()
    finally:
        restored.close()


@pytest.mark.parametrize("count", [1, 2])
def test_only_valid_candidates_are_scored(flow, count):
    f, old, executor, backend, wire = flow
    raw = candidates()
    for c in raw["candidates"][count:]:
        c["resources"]["cpu_cores"] = 999
    wire.replies[0] = response(json.dumps(raw))
    f.propose("합성 후보 비교")
    assert len(f.state.context.candidates) == count
    request = old.model_copy(update={"context": f.state.context})
    assert len(f.score(request, executor).scores) == count and backend.calls == 1


@pytest.mark.parametrize("fault", ["all_bad", "duplicate", "extra", "missing", "type"])
def test_invalid_proposals_fail_closed(flow, fault):
    f, _, _, backend, wire = flow
    raw = candidates()
    if fault == "all_bad":
        for c in raw["candidates"]:
            c["resources"]["cpu_cores"] = 999
    elif fault == "duplicate":
        raw["candidates"][1] = raw["candidates"][0]
    elif fault == "extra":
        raw["candidates"][0]["argv"] = ["shell"]
    elif fault == "missing":
        del raw["candidates"][0]["candidate_id"]
    else:
        raw["candidates"][0]["resources"]["ram_bytes"] = "huge"
    wire.replies[0] = response(json.dumps(raw))
    with pytest.raises((ValueError, RuntimeError)):
        f.propose("合成 Fixture")
    assert f.state.stage == "BLOCKED" and backend.calls == 0
    with pytest.raises(ValueError, match="ALREADY_RESERVED"):
        f.propose("no automatic regeneration")
    assert len(wire.calls) == 1


@pytest.mark.parametrize(
    "error", ["PROVIDER_TIMEOUT", "PROVIDER_RATE_LIMIT", "PROVIDER_HTTP_ERROR"]
)
def test_provider_failure_audited_without_retry(flow, error):
    f, _, _, backend, wire = flow
    wire.replies[0] = ProviderError(error)
    with pytest.raises(ProviderError):
        f.propose("synthetic")
    assert f.state.stage == "BLOCKED" and f.state.error_stage == "PROPOSING"
    assert len(wire.calls) == 1 and backend.calls == 0
    assert "ERROR" in [e.kind for e in f.session.state.reports.audit]


@pytest.mark.parametrize("step", ["CONNECT", "TOOL", "FOLLOWUP", "CONFIRM", "PACKAGE"])
def test_separate_approval_denials(flow, step):
    f, old, executor, backend, wire = flow
    if step == "CONNECT":
        f.loop.approve = lambda *_: None
        with pytest.raises(ValueError, match="DENIED"):
            f.propose("synthetic")
        assert not wire.calls
        return
    if step == "TOOL":
        request = propose(flow)
        f.loop.approve = lambda *_: None
        with pytest.raises(ValueError, match="DENIED"):
            f.score(request, executor)
        assert backend.calls == 0
        return
    scored(flow)
    if step == "FOLLOWUP":
        f.loop.approve = lambda *_: None
        with pytest.raises(ValueError, match="DENIED"):
            f.recommend()
        assert len(wire.calls) == 1
        return
    f.recommend()
    if step == "CONFIRM":
        f.loop.approve = lambda *_: None
        with pytest.raises(ValueError, match="DENIED"):
            f.confirm(UUID(int=1))
        assert f.state.selected_candidate_id is None
        return
    f.confirm(UUID(int=1))
    preview = f.preview()
    f.prepared_loop.approve = lambda review, action: (
        None if action == IntegrationAction.PACKAGE else approve(review, action)
    )
    with pytest.raises(ValueError, match="DENIED"):
        f.save()
    assert f.state.stage == "BLOCKED" and not Path(preview["output"]).exists()


@pytest.mark.parametrize("fault", ["timeout", "oom", "cleanup", "hash", "input", "schema"])
def test_unsafe_worker_never_reaches_recommendation(flow, fault):
    request = propose(flow)
    f, _, executor, backend, wire = flow
    backend.mode = fault
    with pytest.raises((ValueError, RuntimeError)):
        f.score(request, executor)
    assert f.state.stage == "BLOCKED" and f.state.advisor_record_sha256 is None
    assert not f.session.state.advisor_records
    assert len(wire.calls) == 1


@pytest.mark.parametrize("fault", ["source", "hardware", "context", "expired"])
def test_context_resume_and_expiry_fail_closed(flow, monkeypatch, fault):
    request = propose(flow)
    f = flow[0]
    if fault == "source":
        (f.loop.tools.project / "app.py").write_text("changed")
    elif fault == "hardware":
        monkeypatch.setattr(
            "adaptive_agent_harness.llm.tools.local_profile",
            lambda: f.loop.tools.host.model_copy(
                update={
                    "hardware": f.loop.tools.host.hardware.model_copy(
                        update={
                            "resources": f.loop.tools.host.hardware.resources.model_copy(
                                update={"cpu_cores": known(1, "changed synthetic capacity")}
                            )
                        }
                    )
                }
            ),
        )
    elif fault == "context":
        f.loop.tools.preparation = None
    else:
        f._save("PROPOSED", expires_at=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(ValueError):
        f.score(request, flow[2])
    assert flow[3].calls == 0


def test_request_tamper_duplicate_and_resume_does_not_dispatch(flow):
    request = propose(flow)
    f = flow[0]
    with pytest.raises(ValueError, match="SCORING_REQUEST_CHANGED"):
        f.score(flow[1], flow[2])
    f.score(request, flow[2])
    with pytest.raises(ValueError, match="TRANSITION"):
        f.score(request, flow[2])
    assert flow[3].calls == 1
    f.session.close()
    restored = Session(
        f.loop.tools.output / "conversation.sqlite",
        f.loop.tools,
        f.loop.provider.configuration,
        resume=True,
    )
    f.loop.session = restored
    assert PersonalHarnessWorkflow(f.loop).review()["workflow"]["stage"] == "SCORED"
    assert flow[3].calls == 1 and len(flow[4].calls) == 1


@pytest.mark.parametrize("fault", ["unknown", "mislabeled", "permissions"])
def test_recommendation_cannot_create_authority(flow, fault):
    scored(flow)
    f = flow[0]
    raw = recommendation()
    if fault == "unknown":
        raw["candidate_id"] = str(UUID(int=999))
    elif fault == "mislabeled":
        raw["disagrees_with_laya"] = False
    else:
        raw["execution_authority"] = True
    flow[4].replies[1] = response(json.dumps(raw))
    with pytest.raises((ValueError, RuntimeError)):
        f.recommend()
    assert f.state.stage == "BLOCKED" and f.state.selected_candidate_id is None


def test_budget_exhaustion_stops_followup(flow):
    scored(flow)
    f = flow[0]
    f.session.event("OPEN", "0" * 64, requests=f.loop.provider.configuration.max_steps)
    with pytest.raises(ValueError, match="BUDGET"):
        f.recommend()
    assert len(flow[4].calls) == 1 and f.state.stage == "BLOCKED"


def test_receipt_save_failure_no_automatic_resume(flow, monkeypatch):
    request = propose(flow)
    f = flow[0]
    monkeypatch.setattr(
        f.session.store,
        "save",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("synthetic disk failure")),
    )
    with pytest.raises(OSError):
        f.score(request, flow[2])
    assert f.session.failed and flow[3].calls == 0


def test_natural_preparation_confirmation_then_three_candidate_workflow(flow):
    from adaptive_agent_harness.llm.natural_preparation import NaturalPreparationParser
    from adaptive_agent_harness.llm.preparation import PreparationAssistant

    f = flow[0]
    assistant = PreparationAssistant(f.loop.tools, f.session)
    assistant.start()
    flow[4].replies.insert(
        0,
        response(
            json.dumps(
                {
                    "proposals": [
                        {"field_id": "cpu", "value": "4", "source": "LLM_PROPOSED"},
                        {"field_id": "ram", "value": "4GiB", "source": "LLM_PROPOSED"},
                    ]
                }
            )
        ),
    )
    parser = NaturalPreparationParser(assistant, f.loop)
    before = assistant.state.draft.model_dump_json()
    review = parser.propose("CPU 4코어 RAM 4GiB로 맞춰줘.")
    assert assistant.state.draft.model_dump_json() == before
    parser.confirm(review, approve(review, IntegrationAction.TOOL))
    resources = next(v for v in assistant.state.draft.fields if v.field_id == "resources")
    assert resources.user_confirmed
    # Existing human preparation remains unchanged until all Guided fields and
    # the independent materialization review are confirmed. No hidden API follows.
    assert len(flow[4].calls) == 1 and flow[3].calls == 0
    request = propose(flow)
    f.score(request, flow[2])
    f.recommend()
    assert len(flow[4].calls) == 3 and f.state.selected_candidate_id is None


def test_missing_execution_configuration_asks_guided_questions(flow):
    f = flow[0]
    bare = CoreTools(
        f.loop.tools.project,
        f.loop.tools.output,
        advisor_configuration=f.loop.tools.advisor_configuration,
    )
    f.loop.tools = bare
    with pytest.raises(ValueError, match="PREPARATION_REQUIRED_USE_QUESTIONS"):
        f.propose("알아서 image와 실행 명령을 채워줘")
    assert not flow[4].calls and flow[3].calls == 0
    assert f.state is None


@pytest.mark.parametrize("count", [2, 3])
def test_adaptation_reuses_measured_baseline_contract_without_adoption(flow, benchmark, count):
    from adaptive_agent_harness.contracts.incubation import HarnessSpecification

    f, old, executor, backend, wire = flow
    tools = f.loop.tools
    harness = HarnessSpecification(
        agent_id=tools.agent.agent_id,
        agent_source_sha256=tools._source,
        target_id=tools.target.target_id,
        version="unit-fixture",
        execution_mode="PYTHON",
        argv=tools.preparation.request.argv,
        resource_limits=ResourceLimits(cpu_cores=2, ram_bytes=2 * 1024**3),
    )
    # Typed MEASURED fixture tests production binding rules; it is not a new
    # physical measurement or a claim of real Benchmark performance.
    run = benchmark.model_copy(
        update={
            "agent_id": tools.agent.agent_id,
            "agent_source_sha256": tools._source,
            "target": tools.target,
            "harness_id": harness.harness_id,
            "harness_sha256": content_hash(harness.model_dump(mode="json")),
        }
    )
    baseline_hash = content_hash(run.model_dump(mode="json"))
    raw = candidates()
    raw["purpose"] = "ADAPTATION"
    if count == 2:
        raw["candidates"][-1]["resources"]["cpu_cores"] = 999
    wire.replies[0] = response(json.dumps(raw))
    f.propose(
        "실측 병목에 맞는 수정 후보를 제안해줘.",
        purpose="ADAPTATION",
        baseline_metrics=(run,),
        baseline_harness=harness,
    )
    request = old.model_copy(update={"context": f.state.context})
    support = f.score(request, executor)
    assert support.scoring.purpose == "ADAPTATION" and len(support.scores) == count
    assert support.scoring.baseline_resources == harness.resource_limits
    f.recommend()
    assert f.state.selected_candidate_id is None and backend.calls == 1
    assert content_hash(run.model_dump(mode="json")) == baseline_hash
    assert not list(tools.output.glob("harness-*"))


@pytest.mark.parametrize("failure", ["missing", "simulated", "wrong_source"])
def test_adaptation_rejects_unverified_baseline_before_api(flow, benchmark, failure):
    f = flow[0]
    if failure == "missing":
        with pytest.raises(ValueError, match="MEASURED_BASELINE"):
            f.propose("modify", purpose="ADAPTATION")
    else:
        from adaptive_agent_harness.contracts.incubation import HarnessSpecification

        tools = f.loop.tools
        harness = HarnessSpecification(
            agent_id=tools.agent.agent_id,
            agent_source_sha256=tools._source,
            target_id=tools.target.target_id,
            version="fixture",
            execution_mode="PYTHON",
            argv=("python", "fixture.py"),
            resource_limits=tools.preparation.request.resource_limits,
        )
        run = benchmark.model_copy(
            update={
                "execution_evidence": EvidenceKind.SIMULATED
                if failure == "simulated"
                else EvidenceKind.MEASURED,
                "agent_source_sha256": "f" * 64,
                "metrics": () if failure == "simulated" else benchmark.metrics,
            }
        )
        with pytest.raises(ValueError, match="BASELINE_EVIDENCE"):
            f.propose(
                "modify", purpose="ADAPTATION", baseline_metrics=(run,), baseline_harness=harness
            )
    assert not flow[4].calls and flow[3].calls == 0


def test_restart_after_confirm_requires_fresh_preview(flow):
    recommended(flow)
    f = flow[0]
    f.confirm(UUID(int=1))
    f.preview()
    f.session.close()
    restored = Session(
        f.loop.tools.output / "conversation.sqlite",
        f.loop.tools,
        f.loop.provider.configuration,
        resume=True,
    )
    f.loop.session = restored
    new = PersonalHarnessWorkflow(f.loop)
    with pytest.raises(ValueError, match="FRESH_PREVIEW_REQUIRED_AFTER_RESUME"):
        new.save()
    preview = new.preview()
    new.save()
    assert new.state.stage == "SAVED" and Path(preview["output"]).is_dir()
    assert len(flow[4].calls) == 2 and flow[3].calls == 1


@pytest.mark.parametrize("fault", ["write", "tamper"])
def test_artifact_failure_is_audited_and_not_retried(flow, monkeypatch, fault):
    recommended(flow)
    f = flow[0]
    f.confirm(UUID(int=1))
    preview = f.preview()
    if fault == "write":
        monkeypatch.setattr(
            "adaptive_agent_harness.llm.tools.write_package",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("synthetic disk failure")),
        )
    else:
        f._save("PREVIEWED", preview_sha256="0" * 64)
    with pytest.raises((ValueError, OSError)):
        f.save()
    assert f.state.stage == "BLOCKED" and not Path(preview["output"]).exists()
    with pytest.raises(ValueError):
        f.save()
    assert len(flow[4].calls) == 2 and flow[3].calls == 1


def test_approval_reuse_blocked_across_session_resume(flow):
    f = flow[0]
    grants = []

    def gate(review, action):
        a = approve(review, action)
        grants.append(a)
        return a

    f.loop.approve = gate
    scored(flow)
    f.session.close()
    restored = Session(
        f.loop.tools.output / "conversation.sqlite",
        f.loop.tools,
        f.loop.provider.configuration,
        resume=True,
    )
    f.loop.session = restored
    # Rebind subject to the next review but retain a consumed approval ID.
    f.loop.approve = lambda review, action: grants[0].model_copy(
        update={"action": action, "subject_sha256": content_hash(review)}
    )
    with pytest.raises(ValueError, match="APPROVAL_REUSED"):
        PersonalHarnessWorkflow(f.loop).recommend()
    assert len(flow[4].calls) == 1 and flow[3].calls == 1


@pytest.mark.parametrize("fault", ["observation", "quarantine", "tampered_summary"])
def test_accepted_transfer_requires_safety_and_preserved_hash(flow, monkeypatch, fault):
    request = propose(flow)
    f, _, executor, backend, _ = flow
    if fault == "observation":
        original = backend.run

        def unsafe(req, stage):
            report = original(req, stage)
            report["local_memory_observation"]["monitoring_verified"] = False
            return report

        monkeypatch.setattr(backend, "run", unsafe)
    else:
        original = executor.run

        def changed(req, approval):
            receipt = original(req, approval)
            if fault == "quarantine":
                return receipt.model_copy(
                    update={
                        "preserved_result": receipt.preserved_result.model_copy(
                            update={"states": ("RESULT_PRODUCED", "RESULT_QUARANTINED")}
                        )
                    }
                )
            p = Path(req.output_root) / receipt.preserved_result.path
            p.write_text("{}")
            return receipt

        monkeypatch.setattr(executor, "run", changed)
    with pytest.raises(ValueError):
        f.score(request, executor)
    assert f.state.stage == "BLOCKED" and not f.session.state.advisor_records
    assert len(flow[4].calls) == 1 and backend.calls == 1


def test_review_only_never_dispatches_worker(flow):
    request = propose(flow)
    f = flow[0]
    f.loop.review_tools_only = True
    with pytest.raises(ValueError, match="REVIEW_ONLY_NO_DISPATCH"):
        f.score(request, flow[2])
    assert flow[3].calls == 0


def test_fresh_core_profiles_restore_without_treating_new_uuids_as_changed_hardware(flow):
    recommended(flow)
    f = flow[0]
    original = f.loop.tools
    f.session.close()
    fresh = CoreTools(
        original.project,
        original.output,
        preparation=original.preparation,
        advisor_configuration=original.advisor_configuration,
    )
    assert fresh.target.target_id != original.target.target_id
    assert fresh.agent.agent_id != original.agent.agent_id
    restored = Session(
        fresh.output / "conversation.sqlite", fresh, f.loop.provider.configuration, resume=True
    )
    f.loop = InteractiveOrchestrator(f.loop.provider, fresh, restored, approve)
    assert f.review()["workflow"]["stage"] == "RECOMMENDED"
    f.confirm(UUID(int=1))
    preview = f.preview()
    f.save()
    assert Path(preview["output"]).is_dir() and f.state.stage == "SAVED"
