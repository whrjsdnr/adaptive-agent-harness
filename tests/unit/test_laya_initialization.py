"""Initialization-only contracts and fake ML phases; no installed Torch/Laya execution."""

import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_interactive_harness import approve
from tests.unit.test_laya_timeout_diagnostics import fake_ml
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor.personal_worker import (
    PersonalLayaInitializationExecutor,
    PersonalLayaWorkerExecutor,
)
from adaptive_agent_harness.advisor.worker_diagnostics import StageObserver, read_events
from adaptive_agent_harness.advisor.worker_entry import initialize_only
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.laya_worker import InitializationOutput
from adaptive_agent_harness.contracts.personal_laya import (
    PersonalInitializationContext,
    PersonalLayaInitializationPlan,
    PersonalLayaInitializationRequest,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture


@pytest.fixture
def initialization(personal):
    request, manager, admission, _ = personal
    plan = PersonalLayaInitializationPlan.model_validate(
        {
            **request.plan.model_dump(),
            "operation": "PERSONAL_LAYA_CPU_INITIALIZE_ONCE",
            "inference_timeout_seconds": 0,
            "mode": "PERSONAL_LOCAL",
            "memory_enforcement": "RSS_WATCHDOG",
            "cgroup_parent": None,
        }
    )
    request = PersonalLayaInitializationRequest(
        plan=plan,
        context=PersonalInitializationContext(model=plan.model),
        output_root=request.output_root,
        ledger_path=request.ledger_path,
    )
    return request, manager, admission


class Backend:
    evidence_kind = "MOCK_VERIFIED"

    def __init__(self, mode="ok"):
        self.mode, self.calls = mode, 0

    def run(self, request, stage):
        self.calls += 1
        output = {
            "operation": "MODEL_INITIALIZATION_ONLY",
            "input_sha256": request.context.digest,
            "model_sha256": request.plan.model.weights_sha256,
            "model_ready": True,
            "initialization_ms": 1.0,
            "peak_rss_bytes": 1024,
            "cpu_seconds": 0.001,
            "inference_calls": 0,
        }
        result = {
            "personal_runtime_verified": True,
            "sandbox_verified": False,
            "cleanup_verified": self.mode != "cleanup",
            "container_exit_code": 0,
            "local_memory_observation": {
                "kernel_enforced": False,
                "monitoring_verified": True,
                "peak_tree_rss_bytes": 1024,
                "peak_tree_swap_bytes": 0,
                "samples": 2,
            },
            "diagnostics": {
                "status": "VALID",
                "events": [{"stage": "TORCH_IMPORT", "event": "START", "elapsed_ms": 0}],
                "last_stage": "TORCH_IMPORT",
                "cleanup_confirmed": self.mode != "cleanup",
            },
            "worker_output": output,
        }
        if self.mode == "timeout":
            result.update(timeout=True, container_exit_code=-9)
            result["diagnostics"]["timeout_source"] = "WORKER_WATCHDOG"
        elif self.mode == "limit":
            result["memory_threshold_exceeded"] = True
            result["local_memory_observation"]["termination_reason"] = "RSS_THRESHOLD_EXCEEDED"
        elif self.mode == "binding":
            output["input_sha256"] = "f" * 64
        elif self.mode == "inference":
            output["inference_calls"] = 1
        return result


@pytest.mark.parametrize(
    "mode,status",
    [
        ("ok", "SUCCESS"),
        ("timeout", "TIMEOUT"),
        ("limit", "MEMORY_LIMIT_EXCEEDED"),
        ("cleanup", "BLOCKED"),
        ("binding", "OUTPUT_INVALID"),
        ("inference", "OUTPUT_INVALID"),
    ],
)
def test_initialization_receipt_no_scores_and_no_duplicate(initialization, mode, status):
    request, manager, admission = initialization
    backend = Backend(mode)
    executor = PersonalLayaInitializationExecutor(manager, backend=backend, admission=admission)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    receipt = executor.run(request, approval)
    assert receipt.status == status and backend.calls == 1
    if mode == "cleanup":
        assert receipt.worker_status == "CLEANUP_UNKNOWN" and receipt.reservation_held
    if mode == "ok":
        assert isinstance(receipt.output, InitializationOutput)
        assert receipt.output.inference_calls == 0 and not hasattr(receipt.output, "scores")
    else:
        assert receipt.output is None
    assert not receipt.execution_authority
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        state = store.load()
    assert state.receipts[-1] == receipt
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED|OUTPUT_CONFLICT|TERMINATION_UNKNOWN"):
        executor.run(request, approval)
    assert backend.calls == 1


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "TORCH_IMPORT",
        "LAYA_IMPORT",
        "TOKENIZER_INITIALIZATION",
        "MODEL_CONFIGURATION",
        "SAFETENSORS_LOADING",
    ],
)
def test_initialization_mock_phases_never_predict(initialization, tmp_path, monkeypatch, failure):
    request = initialization[0]
    model = Path(request.output_root) / "stage/model"
    model.mkdir(parents=True)
    for item in request.plan.model_files:
        path = model / item.path
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(request.plan.model_root) / item.path, path)
    fake_ml(monkeypatch, request, failure)

    def prohibited(*_a, **_k):
        pytest.fail("Initialization-only must never predict")

    monkeypatch.setattr(sys.modules["laya"].Agent, "predict", prohibited)
    fd = os.open(tmp_path / "diagnostics.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        observer = StageObserver(fd)
        if failure:
            with pytest.raises(TimeoutError):
                initialize_only(request, model_root=str(model), observer=observer)
        else:
            output = InitializationOutput.model_validate(
                initialize_only(request, model_root=str(model), observer=observer)
            )
            assert output.model_ready and output.inference_calls == 0
    finally:
        os.close(fd)
    status, events = read_events(tmp_path)
    assert status == "VALID"
    assert not any(e.stage == "INFERENCE" for e in events)
    if failure:
        assert any(e.stage == failure and e.event == "START" for e in events)
        assert not any(e.stage == failure and e.event == "END" for e in events)
    else:
        assert any(e.stage == "MODEL_READY" and e.event == "END" for e in events)


@pytest.mark.parametrize("failure", ["missing", "expired", "scope", "resource", "mode"])
def test_init_approval_and_policy_fail_before_backend(initialization, failure):
    request, manager, admission = initialization
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    backend = Backend()
    if failure == "missing":
        approval = approval.model_copy(update={"status": "REQUESTED"})
    elif failure == "expired":
        approval = approval.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    elif failure == "scope":
        approval = approval.model_copy(update={"subject_sha256": "e" * 64})
    elif failure == "resource":
        request = request.model_copy(
            update={"plan": request.plan.model_copy(update={"ram_bytes": 4 * 1024**3})}
        )
    else:
        request = request.model_copy(
            update={"plan": request.plan.model_copy(update={"mode": "PERSONAL_ENFORCED"})}
        )
    with pytest.raises(ValueError):
        PersonalLayaInitializationExecutor(manager, backend=backend, admission=admission).run(
            request, approval
        )
    assert backend.calls == 0


def test_scoring_executor_rejects_initialization_scope(initialization):
    request, manager, admission = initialization
    with pytest.raises(ValueError):
        PersonalLayaWorkerExecutor(manager, backend=Backend(), admission=admission).run(
            request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
        )
    for field in ("inference_calls", "model_ready", "operation"):
        good = {
            "operation": "MODEL_INITIALIZATION_ONLY",
            "model_ready": True,
            "inference_calls": 0,
            "input_sha256": request.context.digest,
            "model_sha256": request.plan.model.weights_sha256,
            "initialization_ms": 1.0,
            "peak_rss_bytes": 1024,
            "cpu_seconds": 0.0,
        }
        good.pop(field)
        with pytest.raises(ValidationError):
            InitializationOutput.model_validate(good)


def test_receipt_failure_retains_init_diagnostics_and_consumed_state(initialization, monkeypatch):
    request, manager, admission = initialization
    original = os.open

    def fail(path, *args, **kwargs):
        if path == "receipt.json":
            raise OSError("synthetic disk failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", fail)
    backend = Backend()
    with pytest.raises(OSError):
        PersonalLayaInitializationExecutor(manager, backend=backend, admission=admission).run(
            request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
        )
    assert (Path(request.output_root) / "diagnostics.json").is_file()
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        state = store.load()
    assert (
        request.plan.request_id in state.used_requests
        and state.held_request == request.plan.request_id
    )
    assert not state.receipts and backend.calls == 1
