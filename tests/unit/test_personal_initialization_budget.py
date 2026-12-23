"""V2 initialization budget, fake ML/processes only; no installed model imports."""

from contextlib import contextmanager
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_interactive_harness import approve
from tests.unit.test_laya_initialization import Backend
from tests.unit.test_laya_initialization import initialization as initialization_fixture
from tests.unit.test_laya_timeout_diagnostics import fake_ml
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor.personal_worker import PersonalLayaInitializationExecutor
from adaptive_agent_harness.advisor.worker import WorkerHandle
from adaptive_agent_harness.advisor.worker_diagnostics import StageObserver, read_events
from adaptive_agent_harness.advisor.worker_entry import initialize_model
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.personal_laya import (
    PersonalInitializationBudget,
    PersonalLayaInitializationRequest,
    PersonalLayaPlan,
)

personal = personal_fixture
initialization = initialization_fixture


@pytest.fixture
def revised(initialization):
    request, manager, admission = initialization
    data = request.model_dump(mode="json")
    data["plan"].update(
        time_budget=PersonalInitializationBudget().model_dump(mode="json"),
        initialization_timeout_seconds=60,
        timeout_seconds=90,
    )
    return PersonalLayaInitializationRequest.model_validate(data), manager, admission


def test_legacy_scope_and_inference_ten_remain(initialization, revised):
    old = initialization[0]
    assert old.plan.initialization_timeout_seconds == 20 and old.plan.timeout_seconds == 30
    assert "time_budget" not in old.plan.model_dump(mode="json")
    assert PersonalLayaPlan.model_fields["inference_timeout_seconds"].default == 10
    new = revised[0]
    assert new.plan.inference_timeout_seconds == 0 and not new.plan.inference_allowed
    assert new.digest != old.digest
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        approve(old.model_dump(mode="json"), IntegrationAction.TOOL).require(
            IntegrationAction.TOOL, new.digest
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("initialization_timeout_seconds", 90),
        ("timeout_seconds", 30),
        ("inference_timeout_seconds", 10),
    ],
)
def test_mixed_budgets_rejected(revised, field, value):
    data = revised[0].model_dump(mode="json")
    data["plan"][field] = value
    with pytest.raises(ValidationError):
        PersonalLayaInitializationRequest.model_validate(data)


def test_sixty_requires_explicit_policy(initialization):
    data = initialization[0].model_dump(mode="json")
    data["plan"]["initialization_timeout_seconds"] = 60
    with pytest.raises(ValidationError, match="BUDGET_MISMATCH"):
        PersonalLayaInitializationRequest.model_validate(data)


def test_success_journals_preparation_and_consumes_approval(revised):
    request, manager, admission = revised
    backend = Backend()
    executor = PersonalLayaInitializationExecutor(manager, backend=backend, admission=admission)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    receipt = executor.run(request, approval)
    assert receipt.status == "SUCCESS"
    assert [e.stage for e in receipt.preparation_events] == [
        "PREFLIGHT",
        "PREFLIGHT",
        "STAGING",
        "MODEL_VERIFICATION",
        "MODEL_VERIFICATION",
        "STAGING",
    ]
    assert [e.event for e in receipt.preparation_events] == [
        "START",
        "END",
        "START",
        "START",
        "END",
        "END",
    ]
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED|OUTPUT_CONFLICT"):
        executor.run(request, approval)
    assert backend.calls == 1


@pytest.mark.parametrize("stage", ["PREFLIGHT", "MODEL_VERIFICATION", "STAGING"])
def test_preparation_deadlines_never_start_worker(revised, monkeypatch, stage):
    request, manager, admission = revised
    backend = Backend()
    executor = PersonalLayaInitializationExecutor(manager, backend=backend, admission=admission)
    target = {"PREFLIGHT": 30, "MODEL_VERIFICATION": 20, "STAGING": 30}[stage]
    calls = []

    @contextmanager
    def bounded(seconds):
        calls.append(seconds)
        # Distinguish staging30 from preflight30 by call count.
        if seconds == target and (stage != "STAGING" or len(calls) >= 3):
            raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")
        yield

    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", bounded)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    if stage == "PREFLIGHT":
        with pytest.raises(TimeoutError):
            executor.run(request, approval)
        assert not Path(request.ledger_path).exists()
        events = executor.preparation_events()
    else:
        receipt = executor.run(request, approval)
        assert receipt.status == "TIMEOUT" and not receipt.process_attempted
        assert receipt.cleanup_confirmed
        events = receipt.preparation_events
    assert events[-1].timeout_source == f"{stage}_DEADLINE"
    assert backend.calls == 0


@pytest.mark.parametrize("construction,timeout", [(25, False), (50, True)])
def test_thirteen_second_tokenizer_and_delayed_model_under_sixty(
    revised, tmp_path, monkeypatch, construction, timeout
):
    request = revised[0]
    agent, safe, _ = fake_ml(monkeypatch, request)
    clock = [0]
    budgets = []

    @contextmanager
    def bounded(seconds):
        budgets.append(seconds)
        yield

    def phase(seconds):
        clock[0] += seconds
        if clock[0] >= 60:
            raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")

    agent._load_tokenizer = lambda: phase(13.104)
    agent.build_model = lambda: phase(construction)
    safe.load_file = lambda: phase(8)
    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", bounded)
    import os

    fd = os.open(tmp_path / "diagnostics.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        observer = StageObserver(fd)
        if timeout:
            with pytest.raises(TimeoutError):
                initialize_model(request, model_root="fake-local", observer=observer)
        else:
            initialize_model(request, model_root="fake-local", observer=observer)
            assert clock[0] == pytest.approx(46.104)
    finally:
        os.close(fd)
    assert budgets == [60]
    _, events = read_events(tmp_path)
    if timeout:
        assert events[-1].timeout_source == "INITIALIZATION_DEADLINE"
        assert not any(e.stage == "MODEL_READY" for e in events)
    else:
        assert events[-1].stage == "MODEL_READY" and events[-1].event == "END"
    assert not any(e.stage == "INFERENCE" for e in events)


def test_host_ninety_is_finite_and_does_not_retry(revised, monkeypatch):
    request = revised[0]
    calls = []

    @contextmanager
    def bounded(seconds):
        calls.append(seconds)
        yield
        raise TimeoutError("ADVISOR_OUTER_DEADLINE_EXPIRED")

    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", bounded)
    backend = type("Fake", (), {"run": lambda *_: {"cleanup_verified": True}})()
    handle = WorkerHandle(backend, request, Path("unused"))
    with pytest.raises(TimeoutError):
        handle.start()
    assert calls == [90] and handle.report["cleanup_verified"]


def test_v2_backend_caps_revalidation_and_spawn(revised, tmp_path, monkeypatch):
    from tests.unit.test_personal_local import test_backend_starts_without_cgroup_and_records_swap

    budgets = []

    @contextmanager
    def bounded(seconds):
        budgets.append(seconds)
        yield

    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", bounded)
    # Reuse the existing credential-free fake process/exit/cleanup fixture against V2.
    test_backend_starts_without_cgroup_and_records_swap(revised, tmp_path, monkeypatch, None)
    assert budgets == [20, 5]


def test_total_budget_expiry_leaves_one_consumed_mock_attempt(revised, monkeypatch):
    request, manager, admission = revised
    backend = Backend()
    calls = []

    @contextmanager
    def bounded(seconds):
        calls.append(seconds)
        yield
        if seconds == 165:
            raise TimeoutError("ADVISOR_OUTER_DEADLINE_EXPIRED")

    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", bounded)
    executor = PersonalLayaInitializationExecutor(manager, backend=backend, admission=admission)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    with pytest.raises(TimeoutError):
        executor.run(request, approval)
    assert calls[0] == 165 and backend.calls == 1
    with pytest.raises(ValueError, match="OUTPUT_CONFLICT|ALREADY_ATTEMPTED"):
        executor.run(request, approval)
    assert backend.calls == 1


@pytest.mark.parametrize(
    "reported_limit,expected", [(3221225472, "SUCCESS"), (2147483648, "BLOCKED")]
)
def test_three_gib_initialization_is_explicit_and_receipt_bound(revised, reported_limit, expected):
    request, manager, admission = revised
    data = request.model_dump(mode="json")
    data["plan"].update(ram_bytes=3221225472, memory_policy="PERSONAL_INITIALIZATION_3G_V1")
    new = PersonalLayaInitializationRequest.model_validate(data)
    assert new.digest != request.digest

    class ThreeGiBBackend(Backend):
        def run(self, req, stage):
            result = super().run(req, stage)
            result["local_memory_observation"]["limit_bytes"] = reported_limit
            return result

    receipt = PersonalLayaInitializationExecutor(
        manager, backend=ThreeGiBBackend(), admission=admission
    ).run(new, approve(new.model_dump(mode="json"), IntegrationAction.TOOL))
    assert receipt.status == expected


@pytest.mark.parametrize(
    "field,value", [("memory_policy", None), ("time_budget", None), ("ram_bytes", 4294967296)]
)
def test_three_gib_cannot_bypass_policy_or_expand_further(revised, field, value):
    data = revised[0].model_dump(mode="json")
    data["plan"].update(ram_bytes=3221225472, memory_policy="PERSONAL_INITIALIZATION_3G_V1")
    data["plan"][field] = value
    with pytest.raises(ValidationError):
        PersonalLayaInitializationRequest.model_validate(data)


def test_three_gib_requires_four_gib_available(revised, monkeypatch):
    from adaptive_agent_harness.advisor import personal_watchdog as watcher

    data = revised[0].model_dump(mode="json")
    data["plan"].update(ram_bytes=3221225472, memory_policy="PERSONAL_INITIALIZATION_3G_V1")
    request = PersonalLayaInitializationRequest.model_validate(data)
    monkeypatch.setattr(watcher, "system_memory", lambda: (4 * 1024**3 - 1, 0))
    with pytest.raises(ValueError, match="HEADROOM_INSUFFICIENT"):
        watcher.RssMemoryWatchdog(request.plan).create()
    monkeypatch.setattr(watcher, "system_memory", lambda: (4 * 1024**3, 0))
    watcher.RssMemoryWatchdog(request.plan).create()
