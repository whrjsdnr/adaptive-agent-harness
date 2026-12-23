"""Three-candidate real-worker wiring with tiny mock bytes, never installed ML models."""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_interactive_harness import approve
from tests.unit.test_laya_choice_contract import response
from tests.unit.test_personal_laya import PersonalMock
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor.choice_workflow import completed_choice_support
from adaptive_agent_harness.advisor.laya_choice import parse_choice_result
from adaptive_agent_harness.advisor.model_guard import verified_model
from adaptive_agent_harness.advisor.personal_worker import PersonalLayaChoiceExecutor
from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
from adaptive_agent_harness.advisor.service import DecisionAdvisorService, policy_hash
from adaptive_agent_harness.advisor.worker_diagnostics import StageObserver
from adaptive_agent_harness.benchmark.scoring import benchmark_fixture
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.personal_laya import (
    PersonalChoiceBudget,
    PersonalLayaChoicePlan,
    PersonalLayaChoiceRequest,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture


@pytest.fixture
def choice(personal):
    old, manager, admission, _ = personal
    cfg = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=old.plan.model,
        reviewed_policy_sha256=policy_hash(),
        memory_budget_bytes=3 * 1024**3,
    )
    fixture = benchmark_fixture("INITIAL")
    context = HarnessScoringAdvisor(DecisionAdvisorService(cfg)).initial_context(
        fixture.target,
        fixture.agent,
        {c.candidate_id: c.resources for c in fixture.candidates},
        objective="MEMORY",
    )
    data = old.plan.model_dump(mode="json")
    data.update(
        operation="PERSONAL_LAYA_CPU_CHOICE_ONCE",
        mode="PERSONAL_LOCAL",
        memory_enforcement="RSS_WATCHDOG",
        cgroup_parent=None,
        ram_bytes=3 * 1024**3,
        memory_policy="PERSONAL_CHOICE_3G_V1",
        initialization_timeout_seconds=60,
        inference_timeout_seconds=10,
        timeout_seconds=90,
        time_budget=PersonalChoiceBudget().model_dump(mode="json"),
        max_sequence_tokens=1024,
    )
    request = PersonalLayaChoiceRequest(
        plan=PersonalLayaChoicePlan.model_validate(data),
        context=context,
        output_root=old.output_root,
        ledger_path=old.ledger_path,
    )
    return request, manager, admission, cfg


class ChoiceBackend(PersonalMock):
    def run(self, request, stage):
        result = super().run(request, stage)
        signal = parse_choice_result(response(request.context), request.context, request.plan.model)
        output = result["worker_output"]
        output.update(
            choice_signal=signal.model_dump(mode="json"),
            scores=[
                {
                    "candidate_id": str(p.candidate_id),
                    "raw_score": p.probability,
                    "score_type": "CHOICE_RELATIVE_PROBABILITY",
                }
                for p in signal.probabilities
            ],
        )
        with verified_model(request.plan, stage / "model", StageObserver()) as guard:
            output["model_binding"] = guard.binding.model_dump(mode="json")
        result["local_memory_observation"]["limit_bytes"] = 3 * 1024**3
        return result


def test_choice_mock_e2e_and_reasoning_support_no_reload(choice):
    request, manager, admission, cfg = choice
    before = request.context.model_dump_json()
    backend = ChoiceBackend()
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    executor = PersonalLayaChoiceExecutor(manager, backend=backend, admission=admission)
    receipt = executor.run(request, approval)
    assert receipt.status == "SUCCESS" and receipt.output.model_binding
    assert receipt.output.choice_signal is not None and backend.calls == 1
    record, support = completed_choice_support(request, receipt, cfg)
    assert support.choice_signal == receipt.output.choice_signal
    assert len(support.scores) == 3 and record.selected_candidate_id is None
    assert not record.execution_authority and not support.execution_authority
    assert request.context.model_dump_json() == before and backend.calls == 1
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        assert store.load().receipts[-1] == receipt
    with pytest.raises(ValueError, match="OUTPUT_CONFLICT|ALREADY_ATTEMPTED"):
        executor.run(request, approval)
    assert backend.calls == 1


@pytest.mark.parametrize("action", [IntegrationAction.CONNECT, IntegrationAction.PACKAGE])
def test_wrong_action_never_starts(choice, action):
    request, manager, admission, _ = choice
    backend = ChoiceBackend()
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        PersonalLayaChoiceExecutor(manager, backend=backend, admission=admission).run(
            request, approve(request.model_dump(mode="json"), action)
        )
    assert backend.calls == 0


@pytest.mark.parametrize(
    "change", ["gpu_mode", "memory", "timeout", "missing_candidate", "incompatible"]
)
def test_choice_request_cannot_expand_scope(choice, change):
    data = choice[0].model_dump(mode="json")
    if change == "gpu_mode":
        data["plan"]["mode"] = "PERSONAL_ENFORCED"
    elif change == "memory":
        data["plan"]["ram_bytes"] = 4 * 1024**3
    elif change == "timeout":
        data["plan"]["timeout_seconds"] = 120
    elif change == "missing_candidate":
        data["context"]["candidates"].pop()
    else:
        data["context"]["candidates"][0]["compatibility"] = "INCOMPATIBLE"
    with pytest.raises(ValidationError):
        PersonalLayaChoiceRequest.model_validate(data)


@pytest.mark.parametrize(
    "fault", ["write", "replace", "symlink", "hardlink", "hash", "root", "during_hash", "extra"]
)
def test_verified_model_rejects_mutation_and_path_replacement(personal, monkeypatch, fault):
    import hashlib

    request = personal[0]
    root = Path(request.plan.model_root)
    weight = root / "model.safetensors"
    if fault == "hash":
        weight.write_bytes(b"other-weight")
        with pytest.raises(ValueError):
            with verified_model(request.plan, root, StageObserver()):
                pass
        return
    if fault == "hardlink":
        os.link(weight, root / "alias")
        with pytest.raises(ValueError):
            with verified_model(request.plan, root, StageObserver()):
                pass
        return
    if fault == "during_hash":
        real = hashlib.file_digest

        def changing(stream, algorithm):
            result = real(stream, algorithm)
            os.utime(weight, ns=(1, 1))
            return result

        monkeypatch.setattr(hashlib, "file_digest", changing)
        with pytest.raises(ValueError, match="CHANGED_DURING_HASH"):
            with verified_model(request.plan, root, StageObserver()):
                pass
        return
    with pytest.raises(ValueError):
        with verified_model(request.plan, root, StageObserver()):
            if fault == "extra":
                (root / "unexpected.json").write_text("{}")
            elif fault == "write":
                weight.write_bytes(b"evil-weights")
            elif fault == "root":
                root.rename(root.with_name("old-root"))
                root.mkdir()
            else:
                weight.rename(root / "old-weight")
                if fault == "replace":
                    weight.write_bytes(b"mock-weights")
                else:
                    weight.symlink_to(root / "old-weight")


def test_failed_receipt_is_not_reasoning_success(choice):
    request, manager, admission, cfg = choice
    receipt = PersonalLayaChoiceExecutor(
        manager, backend=ChoiceBackend("timeout"), admission=admission
    ).run(request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL))
    assert receipt.status == "TIMEOUT"
    with pytest.raises(ValueError):
        completed_choice_support(request, receipt, cfg)


@pytest.mark.parametrize("hash_seconds,should_timeout", [(8, False), (21, True)])
def test_child_runtime_five_is_separate_from_model_twenty(
    choice, tmp_path, monkeypatch, hash_seconds, should_timeout
):
    """Call the entry with fake inference and tiny files; never start a worker/model."""
    import hashlib
    import io
    import json
    import resource
    import shutil
    import sys
    from contextlib import contextmanager
    from types import SimpleNamespace

    from adaptive_agent_harness.advisor import personal_entry, worker_entry, worker_files
    from adaptive_agent_harness.advisor.worker_diagnostics import read_events
    from adaptive_agent_harness.contracts.laya_worker import WorkerOutput

    request = choice[0]
    stage = tmp_path / "entry-stage"
    (stage / "input").mkdir(parents=True)
    shutil.copytree(request.plan.model_root, stage / "model")
    (stage / "input/request.json").write_text(request.model_dump_json())
    gate_read, gate_write = os.pipe()
    os.write(gate_write, b"1")
    os.close(gate_write)
    diagnostic = os.open(stage / "diagnostics.jsonl", os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    monkeypatch.setenv("AAH_LAYA_START_FD", str(gate_read))
    monkeypatch.setenv("AAH_LAYA_DIAGNOSTIC_FD", str(diagnostic))
    monkeypatch.setenv("AAH_LAYA_DIAGNOSTIC_ORIGIN_NS", "0")
    monkeypatch.chdir(stage)
    monkeypatch.setattr(sys, "executable", str(Path(request.plan.environment_root) / "bin/python"))
    monkeypatch.setattr(sys, "path", list(sys.path))
    output = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=output))
    monkeypatch.setattr(resource, "setrlimit", lambda *_: None)
    monkeypatch.setattr(
        worker_files, "implementation_hash", lambda: request.plan.implementation_sha256
    )
    clock, budgets, calls = [0], [], []
    real_digest = hashlib.file_digest

    def delayed(stream, algorithm):
        result = real_digest(stream, algorithm)
        clock[0] += hash_seconds / 5
        return result

    @contextmanager
    def bounded(seconds):
        budgets.append(seconds)
        started = clock[0]
        yield
        if clock[0] - started > seconds:
            raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")

    def fake_infer(req, **_kwargs):
        calls.append(req.digest)
        signal = parse_choice_result(response(req.context), req.context, req.plan.model)
        return {
            "input_sha256": req.context.digest,
            "model_sha256": req.plan.model.weights_sha256,
            "choice_signal": signal.model_dump(mode="json"),
            "scores": [
                {
                    "candidate_id": str(p.candidate_id),
                    "raw_score": p.probability,
                    "score_type": "CHOICE_RELATIVE_PROBABILITY",
                }
                for p in signal.probabilities
            ],
            "initialization_ms": 1.0,
            "inference_ms": 1.0,
            "peak_rss_bytes": 1,
            "cpu_seconds": 0.001,
        }

    monkeypatch.setattr(hashlib, "file_digest", delayed)
    monkeypatch.setattr("adaptive_agent_harness.advisor.time_budget.bounded", bounded)
    monkeypatch.setattr(worker_entry, "infer", fake_infer)
    try:
        if should_timeout:
            with pytest.raises(TimeoutError):
                personal_entry.main()
            assert not calls
        else:
            personal_entry.main()
            assert calls == [request.digest]
            assert WorkerOutput.model_validate(json.loads(output.getvalue())).model_binding
    finally:
        if should_timeout:
            os.close(diagnostic)
    assert budgets == [5, 20]
    status, events = read_events(stage)
    assert status == "VALID"
    if should_timeout:
        assert events[-1].timeout_source == "MODEL_VERIFICATION_DEADLINE"
    else:
        assert any(e.stage == "CHILD_VALIDATION" and e.event == "END" for e in events)
