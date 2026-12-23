"""Offline adaptation constraints, provenance, Pareto selection and durable no-replay."""

from pathlib import Path

import pytest
from tests.unit.test_interactive_harness import context as context

from adaptive_agent_harness.contracts.campaign import CandidateObservation, HarnessCandidate
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.orchestration.adaptation_campaign import (
    HarnessAdaptationCampaign,
    fixture_campaign,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


@pytest.fixture
def setup_campaign(container_inputs, tmp_path):
    agent, target, host, report, request = container_inputs
    spec = HarnessSpecificationGenerator().generate(agent, target, host, report, request)
    root = tmp_path / "campaign"
    root.mkdir(mode=0o700)
    state = fixture_campaign(spec, agent, target, path=root / "state.sqlite", campaign_id="test")
    return state, root, agent, target, host, spec


def test_eleven_meaningful_cycles_and_immutable_source(setup_campaign):
    state, root, agent, target, host, spec = setup_campaign
    assert len(state.cycles) == 11
    assert len({c.problem.kind for c in state.cycles}) == 11
    for cycle in state.cycles:
        assert cycle.automation == "AAH_AUTOMATED"
        assert all(
            c.binding.agent_source_sha256 == agent.source.content_sha256 for c in cycle.candidates
        )
        assert all(d for d in cycle.candidate_diffs)
        assert not cycle.optimization_verified
        if cycle.decision["disposition"] == "ADOPT_OFFLINE":
            assert cycle.decision["post_selection_revalidation"]["passed"]
        assert not any(c.execution_authority for c in cycle.candidates)
        assert len({o.provenance_sha256 for o in cycle.observations}) == 1
    assert any(c.decision["disposition"] == "ADOPT_OFFLINE" for c in state.cycles)
    assert any(c.decision["disposition"] == "HOLD" for c in state.cycles)
    assert any(c.decision["rejected"] for c in state.cycles)
    with SQLiteHarnessStateStore(root / "state.sqlite", read_only=True) as store:
        assert store.load() == state


def test_restart_does_not_evaluate_completed_cycle_again(setup_campaign, monkeypatch):
    state, root, agent, target, host, spec = setup_campaign
    monkeypatch.setattr(
        CandidatePlanner, "propose_harness_adaptation", lambda *_: pytest.fail("REPLAY")
    )
    restored = fixture_campaign(spec, agent, target, path=root / "state.sqlite", campaign_id="test")
    assert restored == state


def test_pin_existing_selection_without_new_candidate_generation(setup_campaign, monkeypatch):
    from adaptive_agent_harness.orchestration.adaptation_campaign import pin_campaign_selection

    state, *_ = setup_campaign
    cycle = next(c for c in state.cycles if c.problem.kind == "MEMORY")
    monkeypatch.setattr(
        CandidatePlanner, "propose_harness_adaptation", lambda *_: pytest.fail("NEW_CANDIDATE")
    )
    pair = pin_campaign_selection(cycle)
    assert pair["adapted_sha256"] == cycle.decision["frontier"][0]
    assert pair["candidate_diff"] and not pair["joint_candidate_composition"]
    assert not pair["runtime_ready"] and not pair["execution_authority"]
    assert pair["baseline"]["binding"]["model_files"] == pair["adapted"]["binding"]["model_files"]


@pytest.mark.parametrize(
    "mutation", ["winner", "rejected", "revalidation", "other_observation", "hold"]
)
def test_pin_rejects_changed_decision_and_unselected_pairs(setup_campaign, mutation):
    from adaptive_agent_harness.orchestration.adaptation_campaign import pin_campaign_selection

    state, *_ = setup_campaign
    cycle = next(c for c in state.cycles if c.problem.kind == "MEMORY")
    decision = dict(cycle.decision)
    if mutation == "winner":
        decision["frontier"] = ["f" * 64]
    elif mutation == "rejected":
        decision["rejected"] = []
    elif mutation == "revalidation":
        decision["post_selection_revalidation"] = {"passed": True, "candidate_sha256": "f" * 64}
    elif mutation == "other_observation":
        from adaptive_agent_harness.contracts.base import content_hash

        decision["post_selection_revalidation"] = {
            **decision["post_selection_revalidation"],
            "observation_sha256": content_hash(cycle.observations[0].model_dump(mode="json")),
        }
    else:
        cycle = next(c for c in state.cycles if c.problem.kind == "CPU")
        decision = cycle.decision
    with pytest.raises(ValueError, match="CAMPAIGN_SELECTION"):
        pin_campaign_selection(cycle.model_copy(update={"decision": decision}))


def test_changed_completed_input_is_blocked(setup_campaign):
    from adaptive_agent_harness.contracts.campaign import FixtureEnvelope

    state, root, *_ = setup_campaign
    c = state.cycles[0]
    wrong = FixtureEnvelope(
        agent_source_sha256=c.baseline.binding.agent_source_sha256,
        hardware_sha256=c.baseline.binding.hardware_sha256,
        cpu_capacity=1,
        ram_capacity_bytes=1,
        agent_bytes=1,
        frame_bytes=1,
        overhead_bytes=0,
        frame_ms=1,
        valid_runtime="x",
        valid_dependencies="x",
        valid_topic="x",
        valid_base="x",
        maximum_checkpoint=1,
        maximum_stream_rate=1,
    )
    with pytest.raises(ValueError, match="COMPLETED_INPUT_CHANGED"):
        HarnessAdaptationCampaign(root / "state.sqlite", "test").evaluate(
            c.cycle_id, c.baseline, c.problem, wrong
        )


def observation(sha, memory, latency, *, safe=True, scope="OFFLINE_FIXTURE"):
    return CandidateObservation(
        candidate_sha256=sha * 64,
        evidence_scope=scope,
        gates={"safe": safe},
        metrics={"memory": memory, "latency": latency},
        units={"memory": "bytes", "latency": "ms"},
        provenance_sha256="a" * 64,
    )


def test_safety_before_pareto_unknown_and_tradeoffs():
    rows = [
        observation("b", 10.0, 5.0),
        observation("c", 5.0, 10.0),
        observation("d", 1.0, 1.0, safe=False),
        observation("e", None, 0.0),
    ]
    result = ExperimentEvaluator().pareto_harness_candidates(
        rows, required_gates=("safe",), objectives={"memory": "min", "latency": "min"}
    )
    assert set(result["frontier"]) == {"b" * 64, "c" * 64}
    assert result["rejected"] == ["d" * 64] and result["unknown"] == ["e" * 64]
    assert result["selection"] == "HOLD_PARETO_TRADEOFF" and not result["optimization_verified"]


@pytest.mark.parametrize("fault", ["negative", "nan", "units", "scope", "provenance", "duplicate"])
def test_invalid_comparison_fails_closed(fault):
    a, b = observation("b", 10.0, 5.0), observation("c", 5.0, 4.0)
    raw = b.model_dump()
    if fault in {"negative", "nan"}:
        raw["metrics"]["memory"] = -1 if fault == "negative" else float("nan")
        with pytest.raises(ValueError):
            CandidateObservation.model_validate(raw)
        return
    if fault == "units":
        raw["units"]["memory"] = "MiB"
    if fault == "scope":
        raw["evidence_scope"] = "STATIC_EVIDENCE"
    if fault == "provenance":
        raw["provenance_sha256"] = "d" * 64
    if fault == "duplicate":
        raw["candidate_sha256"] = a.candidate_sha256
    b = CandidateObservation.model_validate(raw)
    with pytest.raises(ValueError):
        ExperimentEvaluator().pareto_harness_candidates(
            [a, b], required_gates=("safe",), objectives={"memory": "min"}
        )


def test_binding_and_policy_mutation_rejected(setup_campaign):
    state, *_ = setup_campaign
    data = state.cycles[0].baseline.model_dump()
    data["controls"]["memory_full_cap"] = 99
    with pytest.raises(ValueError):
        HarnessCandidate.model_validate(data)
    data = state.cycles[0].baseline.model_dump()
    data["binding"]["argv"] = ["unauthorized"]
    with pytest.raises(ValueError):
        HarnessCandidate.model_validate(data)


def test_workload_budget_not_fixed_three_gib(setup_campaign):
    _, _, _, _, host, _ = setup_campaign
    g = HarnessSpecificationGenerator()
    a = g.propose_resource_budget(
        host,
        available_ram_bytes=2 * 1024**3,
        cpu_quota=1,
        agent_bytes=64 * 1024**2,
        overhead_bytes=32 * 1024**2,
    )
    b = g.propose_resource_budget(
        host,
        available_ram_bytes=2 * 1024**3,
        cpu_quota=1,
        agent_bytes=256 * 1024**2,
        overhead_bytes=32 * 1024**2,
    )
    assert a.limits.ram_bytes == 96 * 1024**2 and b.limits.ram_bytes == 288 * 1024**2
    assert a.limits.cpu_cores == 1 and not a.execution_authority
    assert (
        g.propose_resource_budget(
            host,
            available_ram_bytes=None,
            cpu_quota=1,
            agent_bytes=None,
            overhead_bytes=32 * 1024**2,
        ).limits
        is None
    )
    assert (
        g.propose_resource_budget(
            host, available_ram_bytes=100, cpu_quota=1, agent_bytes=1000, overhead_bytes=32
        ).limits
        is None
    )


def test_campaign_no_false_live_or_repeated_cycle(setup_campaign):
    from adaptive_agent_harness.contracts.campaign import AdaptationCampaignState

    state, *_ = setup_campaign
    raw = state.model_dump()
    raw["execution_authority"] = True
    with pytest.raises(ValueError):
        AdaptationCampaignState.model_validate(raw)
    raw = state.model_dump()
    copy = dict(raw["cycles"][0])
    copy["cycle_id"] = "new-name-same-candidate"
    raw["cycles"] = (*raw["cycles"], copy)
    with pytest.raises(ValueError, match="REPEAT_NOT_NEW_CYCLE"):
        AdaptationCampaignState.model_validate(raw)


def test_hardware_scheduler_reservation_without_agent_start(setup_campaign):
    from uuid import uuid4

    from adaptive_agent_harness.contracts import known
    from adaptive_agent_harness.contracts.profiles import ResourceLimits
    from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
    from adaptive_agent_harness.orchestration.adaptation_campaign import queue_request
    from adaptive_agent_harness.orchestration.environments import HostHarnessManager

    state, *_ = setup_campaign
    c = state.cycles[0].candidates[0]
    limit = c.specification.resource_limits
    pool = ResourceLimits(cpu_cores=limit.cpu_cores, ram_bytes=limit.ram_bytes)
    manager = HostHarnessManager(
        pool,
        availability=HostResourceAvailability(
            cpu_cores=known(pool.cpu_cores, "inert fixture pool", "SIMULATED"),
            ram_bytes=known(pool.ram_bytes, "inert fixture pool", "SIMULATED"),
        ),
    )

    class Inert:
        def start(self):
            pytest.fail("Agent must not start")

        def stop(self):
            return True

    request = queue_request(c, uuid4())
    manager.submit(request, Inert())
    assert manager.reserve_next().reservation_held
    manager.cancel(request.request_id)
    assert manager.resource_snapshot().reserved_ram_bytes == 0


def test_chat_prepared_campaign_and_live_task_tree(context, tmp_path, monkeypatch):
    from adaptive_agent_harness.llm.project_chat import ProjectChat
    from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory
    from adaptive_agent_harness.orchestration.user_incubation import create_project

    path = create_project(
        context.project.parent, context.project.parent / "artifacts/campaign-ui", "offline campaign"
    )
    monkeypatch.setattr("adaptive_agent_harness.llm.project_chat.CoreTools", lambda *_: context)
    chat = ProjectChat(path)
    chat.bind_source(context.project)
    events = []
    result = chat.turn(
        "이 Agent의 적응 후보를 최소 10개 평가해줘", lambda _: True, progress=events.append
    )
    assert result["status"] == "STATIC_COMPLETE"
    assert (
        next(x for x in result["tools"] if x["tool"] == "evaluate_adaptation_campaign")[
            "evaluated_cycles"
        ]
        == 11
    )
    assert len([e for e in events if e.get("recorded_status") == "COMPLETED_OFFLINE"]) == 11
    tasks = TaskHistory(path).load().tasks
    assert len([t for t in tasks if t.label.startswith("OFFLINE · ")]) == 11
    assert all(t.status == "COMPLETED" for t in tasks)


def test_chat_campaign_no_preparation_stays_blocked(tmp_path):
    from adaptive_agent_harness.llm.project_chat import ProjectChat
    from adaptive_agent_harness.orchestration.user_incubation import create_project

    repo = tmp_path / "repo"
    repo.mkdir()
    src = repo / "agent"
    src.mkdir()
    (src / "main.py").write_text('raise RuntimeError("NEVER_RUN")\n')
    path = create_project(repo, repo / "artifacts/chat", "blocked campaign")
    chat = ProjectChat(path)
    chat.bind_source(src)
    result = chat.turn("적응 후보 최소 10개", lambda _: True)
    assert result["status"] == "BLOCKED"
    assert not result["execution_authority"]


def test_external_model_binding_without_agent_or_pickle_execution(setup_campaign, tmp_path):
    import hashlib

    _, _, agent, _, _, spec = setup_campaign
    root = tmp_path / "models"
    root.mkdir()
    (root / "model.pt").write_bytes(b"NEVER_UNPICKLE_MODEL")
    pins = {"model.pt": hashlib.sha256(b"NEVER_UNPICKLE_MODEL").hexdigest()}
    from adaptive_agent_harness.porting.manager import PortingManager

    g = PortingManager()
    b = g.bind_agent(spec, agent, model_files=pins, model_root=root)
    assert b.model_files == pins and b.model_mount == "READ_ONLY_PROPOSED_NOT_MOUNTED"
    (root / "model.pt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="MODEL_CHANGED"):
        g.bind_agent(spec, agent, model_files=pins, model_root=root)
    with pytest.raises(ValueError):
        g.bind_agent(spec, agent, model_files={"../escape": "a" * 64}, model_root=root)


def test_candidate_diff_tamper_and_network_changes_rejected(setup_campaign):
    from adaptive_agent_harness.contracts.campaign import AdaptationCycle

    state, *_ = setup_campaign
    raw = state.cycles[0].model_dump()
    raw["candidate_diffs"][0]["resources.ram_bytes"]["after"] = 1
    with pytest.raises(ValueError, match="DIFF_CHANGED"):
        AdaptationCycle.model_validate(raw)


def test_private_store_audit_corruption_is_detected(setup_campaign):
    import shutil
    import sqlite3

    from adaptive_agent_harness.storage.harness_state import HarnessStateError

    _, root, *_ = setup_campaign
    path = root / "corrupt.sqlite"
    shutil.copyfile(root / "state.sqlite", path)
    path.chmod(0o600)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE audit SET payload='{}' WHERE sequence=1")
    with pytest.raises(HarnessStateError):
        with SQLiteHarnessStateStore(path, read_only=True) as store:
            store.load()


def test_component_backends_used_and_unknowns_preserved(setup_campaign):
    state, *_ = setup_campaign
    dependency = next(c for c in state.cycles if c.problem.kind == "DEPENDENCY")
    assert dependency.observations[0].diagnostics["dependencies"]["status"] == "CONFLICT"
    assert any(
        o.diagnostics["dependencies"]["status"] == "SATISFIABLE"
        for o in dependency.observations[1:]
    )
    assert dependency.decision["unknown"]
    native = next(c for c in state.cycles if c.problem.kind == "ABI")
    assert native.observations[0].diagnostics["native"]["architecture_mismatches"]
    sensor = next(c for c in state.cycles if c.problem.kind == "TOPIC")
    assert any(
        o.diagnostics["sensor_adapter"].get("timestamp_preserved") for o in sensor.observations[1:]
    )
    assert all(v is None for v in sensor.observations[0].diagnostics["actual_runtime"].values())
    memory = next(c for c in state.cycles if c.problem.kind == "MEMORY")
    assert len(memory.candidates) == 2 and len(memory.decision["frontier"]) == 1


def test_project_campaign_evidence_view_requires_source_and_scope(setup_campaign, tmp_path):
    from adaptive_agent_harness.llm.project_chat import ProjectChat
    from adaptive_agent_harness.orchestration.adaptation_campaign import campaign_summary
    from adaptive_agent_harness.orchestration.user_incubation import (
        _artifact,
        create_project,
        load_project,
    )

    state, _, agent, *_ = setup_campaign
    path = create_project(
        Path(agent.source.root).parent,
        Path(agent.source.root).parent / "artifacts/view",
        "evidence view",
    )
    chat = ProjectChat(path)
    chat.bind_source(Path(agent.source.root))
    project = load_project(path)
    summary = campaign_summary(state)
    project = _artifact(project, "adaptation-campaign-summary.json", summary)
    with SQLiteHarnessStateStore(path) as store:
        store.save(project, operation="CHECKPOINT")
    assert (
        ProjectChat(path).conversation()["context"]["adaptation_campaign"]["evaluated_cycles"] == 11
    )
    for field, value in [
        ("agent_source_sha256", "f" * 64),
        ("scope", "LIVE_VERIFIED"),
        ("execution_authority", True),
    ]:
        other_path = create_project(
            Path(agent.source.root).parent,
            Path(agent.source.root).parent / ("artifacts/view-" + field),
            "scope guard",
        )
        other_chat = ProjectChat(other_path)
        other_chat.bind_source(Path(agent.source.root))
        wrong = {**summary, field: value}
        other_project = _artifact(
            load_project(other_path), "adaptation-campaign-summary.json", wrong
        )
        with SQLiteHarnessStateStore(other_path) as store:
            store.save(other_project, operation="CHECKPOINT")
        with pytest.raises(ValueError, match="SOURCE_OR_SCOPE_CHANGED"):
            ProjectChat(other_path).conversation()
    # Even an integrity-pinned file from another source must not bleed across projects.
    other = dict(summary)
    other["agent_source_sha256"] = "f" * 64
    project = _artifact(project, "other-campaign.json", other)
    raw = project.model_dump()
    raw["artifacts"]["adaptation-campaign-summary.json"] = raw["artifacts"]["other-campaign.json"]
    # The original file has a different digest: the existing project validator rejects it.
    with SQLiteHarnessStateStore(path) as store:
        store.save(type(project).model_validate(raw), operation="CHECKPOINT")
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        ProjectChat(path)


def test_binding_contract_is_pure_and_io_stays_in_porting_adapter(
    setup_campaign, monkeypatch, tmp_path
):
    _, _, agent, _, _, spec = setup_campaign
    monkeypatch.setattr(
        "adaptive_agent_harness.data.local.regular_file",
        lambda *_: pytest.fail("domain must not read files"),
    )
    binding = HarnessSpecificationGenerator.bind_agent(
        spec, agent, model_files={"model.pt": "a" * 64}, model_root=tmp_path
    )
    assert binding.model_files == {"model.pt": "a" * 64} and not binding.runtime_verified


def test_problem_is_diagnosed_by_aah_and_wrong_cause_cannot_override_evidence(setup_campaign):
    state, root, *_ = setup_campaign
    c = state.cycles[0]
    assert c.decision["diagnosis"]["origin"] == "AAH_AUTOMATED"
    assert c.problem.hypothesis.startswith("AAH offline diagnosis")
    wrong = type(c.problem).model_validate({**c.problem.model_dump(), "kind": "CPU"})
    with pytest.raises(ValueError, match="CAUSE_OR_CATALOG_MISMATCH"):
        HarnessAdaptationCampaign(root / "different.sqlite", "wrong-cause").evaluate(
            "attempt", c.baseline, wrong, c.fixture
        )
