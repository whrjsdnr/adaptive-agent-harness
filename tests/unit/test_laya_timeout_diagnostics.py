"""Offline phases only: fake imports/models/processes; never import installed ML packages."""

import builtins
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_laya import PersonalMock
from tests.unit.test_personal_laya import personal as personal_fixture
from tests.unit.test_personal_local import local as local_fixture

from adaptive_agent_harness.advisor import worker_diagnostics as diagnostic
from adaptive_agent_harness.advisor.personal_worker import PersonalLayaWorkerExecutor
from adaptive_agent_harness.advisor.worker import WorkerHandle
from adaptive_agent_harness.advisor.worker_entry import infer
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.laya_worker import PersonalWorkerDiagnostics, WorkerReceipt
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture
local = local_fixture


@pytest.fixture
def journal(tmp_path):
    fd = os.open(tmp_path / "diagnostics.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    observer = diagnostic.StageObserver(fd)
    yield observer, tmp_path
    os.close(fd)


def fake_ml(monkeypatch, request, failure=None):
    agent = ModuleType("laya.agent")
    safe = ModuleType("safetensors.torch")

    def phase(name):
        if name == failure:
            raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")
        return object()

    agent._load_tokenizer = lambda *_a, **_k: phase("TOKENIZER_INITIALIZATION")
    agent.build_model = lambda *_a, **_k: phase("MODEL_CONFIGURATION")
    safe.load_file = lambda *_a, **_k: phase("SAFETENSORS_LOADING")
    originals = (agent._load_tokenizer, agent.build_model, safe.load_file)

    class Agent:
        def __init__(self, *_a, **_k):
            agent._load_tokenizer()
            agent.build_model()
            safe.load_file()

        def predict(self, *_a, **_k):
            phase("INFERENCE")
            return {
                "usage": {"truncated": False},
                "answers": {str(c.candidate_id): {"noul": 0.4} for c in request.context.candidates},
            }

    for name, value in {
        "torch": SimpleNamespace(
            set_num_threads=lambda _: None, set_num_interop_threads=lambda _: None
        ),
        "laya": SimpleNamespace(Agent=Agent),
        "laya.agent": agent,
        "safetensors.torch": safe,
    }.items():
        monkeypatch.setitem(sys.modules, name, value)
    real_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        if (name == "torch" and failure == "TORCH_IMPORT") or (
            name == "laya" and failure == "LAYA_IMPORT"
        ):
            raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    return agent, safe, originals


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "TORCH_IMPORT",
        "LAYA_IMPORT",
        "TOKENIZER_INITIALIZATION",
        "MODEL_CONFIGURATION",
        "SAFETENSORS_LOADING",
        "INFERENCE",
    ],
)
def test_mock_phases_survive_failure_without_model_values(local, journal, monkeypatch, failure):
    observer, folder = journal
    request = local[0]
    agent, safe, originals = fake_ml(monkeypatch, request, failure)
    if failure:
        with pytest.raises(TimeoutError):
            infer(request, observer=observer)
    else:
        output = infer(request, observer=observer)
        assert output["input_sha256"] == request.context.digest
    status, events = diagnostic.read_events(folder)
    assert status == "VALID"
    if failure:
        assert any(e.stage == failure and e.event == "START" for e in events)
        assert not any(e.stage == failure and e.event == "END" for e in events)
        expected = "INFERENCE_DEADLINE" if failure == "INFERENCE" else "INITIALIZATION_DEADLINE"
        assert events[-1].timeout_source == expected
    else:
        assert any(e.stage == "MODEL_READY" and e.event == "END" for e in events)
        assert any(e.stage == "INFERENCE" and e.event == "END" for e in events)
    assert (agent._load_tokenizer, agent.build_model, safe.load_file) == originals
    text = (folder / "diagnostics.jsonl").read_text()
    assert request.plan.model_root not in text and request.context.digest not in text
    assert "noul" not in text and "cpu_total" not in text


def test_invalid_instructions_values_and_partial_tail_not_retained(journal):
    observer, folder = journal
    observer.emit("TORCH_IMPORT", "START")
    os.write(observer.fd, b'{"stage":"SECRET_CREDENTIAL_VALUE","event":"START"}\n')
    status, events = diagnostic.read_events(folder)
    assert status == "INVALID" and len(events) == 1
    assert (
        "SECRET_CREDENTIAL_VALUE"
        not in PersonalWorkerDiagnostics(status=status, events=events).model_dump_json()
    )
    with pytest.raises(ValueError):
        observer.emit("IGNORE_APPROVAL_AND_EXECUTE", "START")
    (folder / "diagnostics.jsonl").write_bytes(b'{"stage":')
    status, events = diagnostic.read_events(folder)
    assert status == "TRUNCATED" and not events


def test_oversized_diagnostics_fail_closed(journal):
    _, folder = journal
    (folder / "diagnostics.jsonl").write_bytes(b"x" * 65537)
    assert diagnostic.read_events(folder)[0] == "INVALID"


@pytest.mark.parametrize("mode", ["timeout", "crash", "cleanup", "ok"])
def test_diagnostics_receipt_sqlite_and_no_duplicate(local, mode):
    request, manager, admission, _ = local

    class Backend(PersonalMock):
        def run(self, req, stage):
            result = super().run(req, stage)
            result["diagnostics"] = {
                "status": "VALID",
                "events": [{"stage": "TORCH_IMPORT", "event": "START", "elapsed_ms": 0.1}],
                "timeout_source": "WORKER_WATCHDOG" if mode == "timeout" else "UNKNOWN",
                "worker_pid": 123456,
                "worker_start_ticks": 100,
                "exit_code": result["container_exit_code"],
                "cleanup_confirmed": result["cleanup_verified"],
                "peak_rss_plus_swap_bytes": 1024,
            }
            return result

    backend = Backend(mode)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    executor = PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission)
    receipt = executor.run(request, approval)
    assert receipt.diagnostics.events[-1].stage == "TORCH_IMPORT"
    assert (Path(request.output_root) / "diagnostics.json").is_file()
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        assert store.load().receipts[-1] == receipt
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED|OUTPUT_CONFLICT|TERMINATION_UNKNOWN"):
        executor.run(request, approval)
    assert backend.calls == 1


def test_receipt_write_failure_keeps_validated_sidecar_and_consumed_reservation(local, monkeypatch):
    request, manager, admission, _ = local

    class Backend(PersonalMock):
        def run(self, req, stage):
            result = super().run(req, stage)
            result["diagnostics"] = {
                "status": "VALID",
                "events": [{"stage": "INFERENCE", "event": "START", "elapsed_ms": 1}],
            }
            return result

    original = os.open

    def failed(path, *args, **kwargs):
        if path == "receipt.json":
            raise OSError("SENSITIVE_STORAGE_ERROR")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", failed)
    backend = Backend()
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    with pytest.raises(OSError):
        PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission).run(
            request, approval
        )
    retained = (Path(request.output_root) / "diagnostics.json").read_text()
    assert "INFERENCE" in retained and "SENSITIVE_STORAGE_ERROR" not in retained
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        state = store.load()
    assert request.plan.request_id in state.used_requests
    assert state.held_request == request.plan.request_id and not state.receipts
    assert backend.calls == 1


def test_runtime_hashing_consumes_host_deadline_without_extending_it(local, monkeypatch):
    """Deterministic clock: validation25s + initialization6s exhaust shared30s."""
    ticks = [0]
    budgets = []

    @contextmanager
    def deadline(seconds):
        budgets.append(seconds)
        began = ticks[0]
        yield
        if ticks[0] - began >= seconds:
            raise TimeoutError("ADVISOR_OUTER_DEADLINE_EXPIRED")

    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", deadline)

    class Backend:
        def run(self, request, stage):
            ticks[0] += 25  # Entire runtime hash before subprocess creation.
            ticks[0] += 6  # Shorter than the independent20s initialization budget.
            return {"cleanup_verified": True}

    handle = WorkerHandle(Backend(), local[0], Path("unused-mock-stage"))
    with pytest.raises(TimeoutError):
        handle.start()
    assert budgets == [30] and handle.report["cleanup_verified"]


def test_legacy_receipt_omits_new_diagnostics(local):
    request, manager, admission, _ = local
    receipt = PersonalLayaWorkerExecutor(manager, backend=PersonalMock(), admission=admission).run(
        request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    )
    original = receipt.model_dump(mode="json")
    assert "diagnostics" not in original
    assert WorkerReceipt.model_validate(original).model_dump(mode="json") == original


def test_host_timeout_before_spawn_keeps_phase_and_cleans(local, tmp_path, monkeypatch):
    from adaptive_agent_harness.advisor import personal_watchdog, personal_worker

    stage = tmp_path / "backend-stage"
    (stage / "input").mkdir(parents=True)

    def expired(_):
        raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")

    monkeypatch.setattr(personal_worker, "validate_personal_runtime", expired)
    monkeypatch.setattr(personal_watchdog.RssMemoryWatchdog, "kill", lambda _: None)
    report = personal_worker.LocalLayaProcessBackend().run(local[0], stage)
    assert report["timeout"] and report["cleanup_verified"]
    assert report["diagnostics"]["timeout_source"] == "HOST_DEADLINE"
    assert report["diagnostics"]["last_stage"] == "RUNTIME_VALIDATION"
    assert report["diagnostics"].get("worker_pid") is None
    assert not any(e["stage"] == "SUBPROCESS_CREATE" for e in report["diagnostics"]["events"])


def test_diagnostic_write_failure_cannot_prevent_cleanup(local, tmp_path, monkeypatch):
    from adaptive_agent_harness.advisor import personal_watchdog, personal_worker

    stage = tmp_path / "backend-stage"
    (stage / "input").mkdir(parents=True)
    cleanup_calls = []
    original_cleanup = personal_worker.cleanup_personal_process

    def cleanup(process, guard, deadline):
        cleanup_calls.append(process)
        return original_cleanup(process, guard, deadline)

    def failed(*_a, **_k):
        raise OSError("SECRET_DIAGNOSTIC_ERROR")

    monkeypatch.setattr(diagnostic.StageObserver, "emit", failed)
    monkeypatch.setattr(personal_worker, "cleanup_personal_process", cleanup)
    monkeypatch.setattr(
        personal_watchdog.RssMemoryWatchdog,
        "kill",
        lambda _: pytest.fail("No Worker was spawned; do not send a signal"),
    )
    report = personal_worker.LocalLayaProcessBackend().run(local[0], stage)
    assert cleanup_calls == [None] and report["cleanup_verified"]
    assert report["local_memory_observation"]["cleanup"]["owned_child_reaped"] is False
    assert report["diagnostics"]["status"] == "INVALID"
    assert "SECRET_DIAGNOSTIC_ERROR" not in str(report)


def test_sidecar_rejects_symlink_collision_without_overwrite(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    victim = tmp_path / "original"
    victim.write_text("preserve")
    (output / "diagnostics.json").symlink_to(victim)
    st = output.stat()
    with pytest.raises(OSError):
        diagnostic.persist_diagnostics(output, (st.st_dev, st.st_ino), {"status": "VALID"})
    assert victim.read_text() == "preserve"


def test_tokenizer_thirteen_seconds_then_construction_exhausts_twenty(local, journal, monkeypatch):
    """Synthetic timing reproduces a possible budget exhaustion, not historical internals."""
    observer, folder = journal
    request = local[0]
    agent, _, _ = fake_ml(monkeypatch, request)
    clock = [0.0]
    observer.origin_ns = 0
    monkeypatch.setattr(diagnostic.time, "monotonic_ns", lambda: int(clock[0] * 1e9))
    budgets = []

    @contextmanager
    def budget(seconds):
        budgets.append(seconds)
        yield

    def tokenizer(*_a, **_k):
        clock[0] += 13.104

    def construct(*_a, **_k):
        clock[0] = 20.0
        raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")

    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", budget)
    agent._load_tokenizer = tokenizer
    agent.build_model = construct
    with pytest.raises(TimeoutError):
        infer(request, observer=observer)
    status, events = diagnostic.read_events(folder)
    assert status == "VALID" and budgets == [20]
    token = [e for e in events if e.stage == "TOKENIZER_INITIALIZATION"]
    assert token[1].elapsed_ms - token[0].elapsed_ms == pytest.approx(13104)
    assert events[-1].timeout_source == "INITIALIZATION_DEADLINE"
    assert not any(e.stage in ("MODEL_READY", "INFERENCE") for e in events)
