"""Kernel seams and isolated result evidence, without ML or subprocess execution."""

import hashlib
import json
import os
from pathlib import Path

import pytest
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_choice_workflow import ChoiceBackend
from tests.unit.test_personal_choice_workflow import choice as choice_fixture
from tests.unit.test_personal_laya import personal as personal_fixture
from tests.unit.test_watchdog_exit_race import sampled as sampled_fixture

from adaptive_agent_harness.advisor import personal_proc, personal_watchdog
from adaptive_agent_harness.advisor.choice_workflow import completed_choice_support
from adaptive_agent_harness.advisor.personal_worker import PersonalLayaChoiceExecutor
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.laya_worker import LocalMemoryObservation
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture
choice = choice_fixture
sampled = sampled_fixture


@pytest.mark.parametrize("fault", [None, "identity", "owner", "missing", "group"])
def test_one_live_tid_per_group(monkeypatch, fault):
    root = Path("/proc/101")
    leader = root / "task/101"
    live = root / "task/102"
    calls = []

    def task_stat(path):
        calls.append(str(path))
        if fault == "owner":
            raise PermissionError
        if path == root / "stat":
            return "Z", 8 if fault == "identity" else 7
        return ("Z", 7) if path.parent == leader else ("S", 9)

    def read(path, *_a, **_k):
        return (
            ("Tgid: 999\n" if fault == "group" else "Tgid: 101\n")
            + "Threads: 2\n"
            + ("" if fault == "missing" else "VmRSS: 8192 kB\nVmSwap: 0 kB\n")
        )

    monkeypatch.setattr(personal_proc, "task_stat", task_stat)
    monkeypatch.setattr(personal_proc, "task_identity", lambda path: (*task_stat(path), 0))
    monkeypatch.setattr(Path, "iterdir", lambda _: iter((leader, live)))
    monkeypatch.setattr(Path, "read_text", read)
    if fault:
        with pytest.raises((ValueError, PermissionError)):
            personal_proc.group_memory(101, 7, {"Tgid": "101"})
    else:
        memory, event = personal_proc.group_memory(101, 7, {"Tgid": "101"})
        assert event["memory_tid"] == 102 and event["threads"] == 2
        assert memory["VmRSS"] == " 8192 kB"
        assert calls.count(str(live / "stat")) == 2


def test_zombie_leader_is_sampled_and_not_implicitly_cleaned(sampled, monkeypatch):
    guard, process, nodes, status = sampled
    nodes[101].update(zombie=True, state="Z")
    status[0] = "Tgid: 101\nThreads: 2\nState: Z\n"
    monkeypatch.setattr(guard, "exited_identity", lambda *_: False)
    monkeypatch.setattr(
        personal_watchdog,
        "group_memory",
        lambda *_: (
            {"VmRSS": "8192 kB", "VmSwap": "0 kB"},
            {
                "pid": 101,
                "tgid": 101,
                "starttime": 7,
                "leader_state": "Z",
                "threads": 2,
                "memory_tid": 102,
            },
        ),
    )
    guard.sample()
    assert guard.data["peak_tree_rss_bytes"] == 8 * 1024**2
    assert guard.data["process_events"][-1]["state"] == "LEADER_ZOMBIE_THREADS_ALIVE"
    assert not guard.cleanup(deadline=0)
    assert guard.data["process_events"][-1]["state"] == "CLEANUP_FAILED"
    LocalMemoryObservation.model_validate(guard.observation())


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "observation",
        "threshold",
        "timeout",
        "cleanup",
        "identity",
        "tamper",
        "diagnostics",
        "save",
        "receipt",
    ],
)
def test_result_preservation_and_no_quarantine_projection(choice, monkeypatch, fault):
    request, manager, admission, cfg = choice

    class Backend(ChoiceBackend):
        def run(self, request, stage):
            report = super().run(request, stage)
            if fault in ("observation", "identity"):
                report["local_memory_observation"].update(
                    monitoring_verified=False, termination_reason="OBSERVATION_FAILED"
                )
                report["container_exit_code"] = 70
            if fault == "threshold":
                report["memory_threshold_exceeded"] = True
            if fault == "timeout":
                report["timeout"] = True
            if fault == "cleanup":
                report["cleanup_verified"] = False
            if fault == "diagnostics":
                report["diagnostics"] = {"status": "INVALID"}
            if fault == "tamper":
                report["worker_output"]["input_sha256"] = "0" * 64
            return report

    if fault in ("save", "receipt"):
        real = os.open

        def denied(path, *args, **kwargs):
            if path == ("receipt.json" if fault == "receipt" else "choice-result-summary.json"):
                raise PermissionError("fixture")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os, "open", denied)
    executor = PersonalLayaChoiceExecutor(manager, backend=Backend(), admission=admission)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    if fault == "receipt":
        with pytest.raises(PermissionError):
            executor.run(request, approval)
        summary = json.loads(
            (Path(request.output_root) / "choice-result-summary.json").read_bytes()
        )
        assert "RESULT_ACCEPTED" not in summary["states"]
        with pytest.raises(ValueError):
            executor.run(request, approval)
        return
    receipt = executor.run(request, approval)
    path = Path(request.output_root) / "choice-result-summary.json"
    if fault == "save":
        assert receipt.status == "BLOCKED" and receipt.preserved_result is None
    else:
        assert path.stat().st_mode & 0o777 == 0o600
        assert receipt.preserved_result.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        summary = json.loads(path.read_bytes())
        assert summary["request_sha256"] == request.digest
        assert summary["candidate_set_sha256"] == request.context.scoring.candidate_set_sha256
        if fault is None:
            assert receipt.status == "SUCCESS"
            assert receipt.preserved_result.states[-1] == "RESULT_ACCEPTED"
            record, support = completed_choice_support(request, receipt, cfg)
            assert len(support.scores) == 3 and record.selected_candidate_id is None
        else:
            assert receipt.preserved_result.states[-1] == "RESULT_QUARANTINED"
            assert receipt.status != "SUCCESS" and receipt.output is None
            assert ("probabilities" in summary) == (fault != "tamper")
    if fault:
        with pytest.raises(ValueError):
            completed_choice_support(request, receipt, cfg)
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        assert store.load().receipts[-1] == receipt
    with pytest.raises(ValueError):
        executor.run(request, approval)


def test_pidfd_exit_is_not_popen_exit_authority(sampled, monkeypatch):
    guard, process, nodes, status = sampled
    status[0] = "State: Z\n"
    nodes[101]["zombie"] = True
    monkeypatch.setattr(guard, "exited_identity", lambda *_: True)
    guard.sample()
    assert guard.data["runner_state"] == "RUNNING"
    assert process.poll() is None
    process.returncode = 0
    assert guard.wait(process, 90) == {"container_exit_code": 0}


def test_process_observation_is_bounded_and_preserves_identity(sampled):
    guard, _, _, _ = sampled
    for i in range(200):
        guard.trace("RUNNING_OBSERVED" if i % 2 else "EXIT_CONFIRMED", pid=101, starttime=7)
    assert len(guard.data["process_events"]) == 64
    assert guard.data["process_events"][-1]["starttime"] == 7
    LocalMemoryObservation.model_validate(guard.observation())


def test_result_directory_conflict_blocks_and_preserves_old_file(choice):
    request, manager, admission, _ = choice

    class Conflict(ChoiceBackend):
        def run(self, request, stage):
            result = super().run(request, stage)
            target = Path(request.output_root) / "choice-result-summary.json"
            target.write_bytes(b"prior evidence")
            target.chmod(0o600)
            return result

    receipt = PersonalLayaChoiceExecutor(manager, backend=Conflict(), admission=admission).run(
        request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    )
    assert receipt.status == "BLOCKED" and receipt.output is None
    assert (
        Path(request.output_root) / "choice-result-summary.json"
    ).read_bytes() == b"prior evidence"


def test_quarantined_reference_cannot_be_promoted_to_success(choice):
    from adaptive_agent_harness.contracts.laya_worker import WorkerReceipt

    request, manager, admission, _ = choice
    receipt = PersonalLayaChoiceExecutor(manager, backend=ChoiceBackend(), admission=admission).run(
        request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    )
    data = receipt.model_dump(mode="json")
    data["preserved_result"]["states"] = [
        "RESULT_PRODUCED",
        "RESULT_VALIDATED",
        "RESULT_QUARANTINED",
    ]
    with pytest.raises(ValueError, match="QUARANTINED_RESULT_NOT_ACCEPTABLE"):
        WorkerReceipt.model_validate(data)
