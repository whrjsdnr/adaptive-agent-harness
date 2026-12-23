"""Personal Worker mocks only: no installation, real child process or model import."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_interactive_harness import approve
from tests.unit.test_laya_worker import Backend
from tests.unit.test_laya_worker import setup as managed_setup

from adaptive_agent_harness.advisor.adapters import LayaAdapter
from adaptive_agent_harness.advisor.personal_worker import (
    LocalLayaProcessBackend,
    PersonalLayaWorkerExecutor,
    environment_fingerprint,
    personal_lock_packages,
)
from adaptive_agent_harness.advisor.service import DecisionAdvisorService, policy_hash
from adaptive_agent_harness.advisor.worker import LayaWorkerExecutor
from adaptive_agent_harness.advisor.worker_files import implementation_hash
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaPlan, PersonalLayaRequest
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class PersonalMock(Backend):
    def run(self, request, stage):
        report = super().run(request, stage)
        report.pop("host_policy_verified", None)
        report.pop("probe_passed", None)
        report.update(
            personal_runtime_verified=self.mode != "isolation",
            sandbox_verified=False,
            memory_observation={"enforced": True, "limit_bytes": 2147483648},
        )
        if request.plan.mode == "PERSONAL_LOCAL":
            report.pop("memory_observation")
            report["local_memory_observation"] = {
                "kernel_enforced": False,
                "monitoring_verified": True,
                "peak_tree_rss_bytes": 1024,
                "samples": 2,
            }
        return report


@pytest.fixture
def personal(agent, target, tmp_path):
    managed, manager, admission = managed_setup.__wrapped__(agent, target, tmp_path)
    environment = tmp_path / ".venv-laya"
    (environment / "bin").mkdir(parents=True)
    (environment / "bin/python").write_bytes(b"inert python fixture, never executed")
    (environment / "pyvenv.cfg").write_text(
        "version_info = 3.12.14\ninclude-system-site-packages = false\n"
    )
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'requires-python = "==3.12.*"\n'
        + "\n".join(
            f'[[package]]\nname = "{n}"\nversion = "{v}"\nsource = {{registry = "{url}"}}\n'
            for n, v, url in [
                ("laya", "0.4.12", "https://pypi.org/simple"),
                ("torch", "2.14.1+cpu", "https://download.pytorch.org/whl/cpu"),
            ]
        )
    )
    for n, v in [("laya", "0.4.12"), ("torch", "2.14.1+cpu")]:
        d = environment / f"lib/python3.12/site-packages/{n}-{v}.dist-info"
        d.mkdir(parents=True)
        (d / "METADATA").write_text(f"Name: {n}\nVersion: {v}\n")
    model = managed.plan.model.model_copy(
        update={"revision": "1c5edc17a7acd8701df6fc341c0d179f1c62c982"}
    )
    p = PersonalLayaPlan(
        mode="PERSONAL_ENFORCED",
        memory_enforcement="CGROUP_V2",
        model=model,
        model_root=managed.plan.model_root,
        model_files=managed.plan.model_files,
        environment_root=str(environment),
        python_sha256=hashlib.sha256((environment / "bin/python").read_bytes()).hexdigest(),
        environment_sha256=environment_fingerprint(environment),
        lockfile=str(lock),
        lockfile_sha256=hashlib.sha256(lock.read_bytes()).hexdigest(),
        implementation_sha256=implementation_hash(),
    )
    req = PersonalLayaRequest(
        plan=p,
        context=managed.context,
        output_root=managed.output_root,
        ledger_path=managed.ledger_path,
    )
    return req, manager, admission, managed


def execute(personal, mode="ok", action=IntegrationAction.TOOL):
    req, manager, admission, _ = personal
    backend = PersonalMock(mode)
    executor = PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission)
    approval = approve(req.model_dump(mode="json"), action)
    return executor.run(req, approval), backend, executor


def test_personal_reuses_host_sqlite_receipt_without_sandbox(personal):
    req, manager, _, _ = personal
    receipt, backend, _ = execute(personal)
    assert receipt.status == "SUCCESS" and backend.calls == 1
    assert receipt.evidence_kind == "MOCK_VERIFIED" and not receipt.execution_authority
    assert receipt.execution_scope == "PERSONAL_CPU_PROCESS"
    assert not req.plan.is_security_sandbox
    assert manager.resource_snapshot().reserved_ram_bytes == 0
    with SQLiteHarnessStateStore(req.ledger_path, read_only=True) as store:
        state = store.load()
    assert len(state.receipts) == 1 and state.receipts[0] == receipt
    assert [a.kind for a in state.reports.audit] == ["RESERVED", "RESULT"]
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED|OUTPUT_CONFLICT"):
        execute(personal)


@pytest.mark.parametrize(
    "action",
    [
        IntegrationAction.CONNECT,
        IntegrationAction.PACKAGE,
        IntegrationAction.INSTALL,
        IntegrationAction.SESSION_OPEN,
    ],
)
def test_no_approval_escalation(personal, action):
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        execute(personal, action=action)
    assert not Path(personal[0].output_root).exists()


def test_personal_and_managed_request_scopes_are_not_interchangeable(personal):
    req, manager, admission, managed = personal
    with pytest.raises(ValidationError):
        LayaWorkerExecutor(manager, backend=Backend(), admission=admission).run(
            req, approve(req.model_dump(mode="json"), IntegrationAction.TOOL)
        )
    with pytest.raises(ValidationError):
        PersonalLayaWorkerExecutor(manager, backend=PersonalMock(), admission=admission).run(
            managed, approve(managed.model_dump(mode="json"), IntegrationAction.TOOL)
        )


@pytest.mark.parametrize(
    "mode,status",
    [
        ("timeout", "TIMEOUT"),
        ("oom", "OOM"),
        ("missing", "MODEL_MISSING"),
        ("isolation", "BLOCKED"),
        ("schema", "OUTPUT_INVALID"),
        ("hash", "OUTPUT_INVALID"),
        ("duplicate", "OUTPUT_INVALID"),
        ("cleanup", "CLEANUP_UNKNOWN"),
    ],
)
def test_personal_failure_preserves_core_and_never_retries(personal, mode, status):
    before = personal[0].context.model_dump_json()
    receipt, backend, _ = execute(personal, mode)
    assert receipt.status == status and backend.calls == 1 and receipt.output is None
    assert personal[0].context.model_dump_json() == before


@pytest.mark.parametrize("what", ["environment", "lock", "python", "model"])
def test_changed_inputs_block(personal, what):
    req = personal[0]
    p = {
        "environment": Path(req.plan.environment_root) / "pyvenv.cfg",
        "lock": Path(req.plan.lockfile),
        "python": Path(req.plan.environment_root) / "bin/python",
        "model": Path(req.plan.model_root) / "encoder/config.json",
    }[what]
    p.write_bytes(b"changed")
    if what == "model":
        receipt, backend, _ = execute(personal)
        assert receipt.status != "SUCCESS" and backend.calls == 0
    else:
        with pytest.raises(ValueError):
            execute(personal)


def test_environment_external_link_denied(personal):
    root = Path(personal[0].plan.environment_root)
    (root / "external").symlink_to("/etc/passwd")
    with pytest.raises(ValueError, match="EXTERNAL_ENVIRONMENT_LINK"):
        environment_fingerprint(root)


def test_empty_uv_coordination_lock_is_not_executable_input(personal):
    root = Path(personal[0].plan.environment_root)
    before = environment_fingerprint(root)
    lock = root / ".lock"
    lock.write_bytes(b"")
    lock.chmod(0o666)
    assert environment_fingerprint(root) == before
    lock.write_bytes(b"not an empty uv lock")
    with pytest.raises(ValueError, match="UV_LOCK_FILE_INVALID"):
        environment_fingerprint(root)


def test_existing_uv_lock_cpu_only_and_separate():
    packages = personal_lock_packages(Path("environments/laya/uv.lock"))
    assert packages["torch"] == "2.14.1+cpu" and packages["laya"] == "0.4.12"
    assert not any(n.startswith("nvidia") for n in packages)


def test_personal_adapter_uses_existing_reasoning_service(personal):
    req, manager, admission, _ = personal
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=req.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    backend = PersonalMock()
    executor = PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission)
    adapter = LayaAdapter(
        executor=executor,
        request=req,
        approval=approve(req.model_dump(mode="json"), IntegrationAction.TOOL),
        configuration=config,
    )
    record = DecisionAdvisorService(config, adapter=adapter).evaluate_candidates(req.context)
    assert record.status == "ADVISORY" and backend.calls == 1
    assert record.selected_candidate_id is None


@pytest.mark.parametrize("purpose", ["INITIAL", "ADAPTATION"])
@pytest.mark.parametrize("all_fit", [False, True])
@pytest.mark.parametrize("personal_mode", ["PERSONAL_LOCAL", "PERSONAL_ENFORCED"])
def test_personal_three_candidate_scoring_and_no_adoption(
    personal, agent, target, benchmark, purpose, all_fit, personal_mode
):
    from adaptive_agent_harness.advisor.reasoning import reasoning_support
    from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
    from adaptive_agent_harness.contracts.base import known

    req, manager, admission, _ = personal
    if personal_mode == "PERSONAL_LOCAL":
        req = req.model_copy(
            update={
                "plan": PersonalLayaPlan.model_validate(
                    {
                        **req.plan.model_dump(),
                        "mode": "PERSONAL_LOCAL",
                        "memory_enforcement": "RSS_WATCHDOG",
                        "cgroup_parent": None,
                    }
                )
            }
        )
    cfg = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=req.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    scorer = HarnessScoringAdvisor(DecisionAdvisorService(cfg))
    candidates = {c.candidate_id: c.resources for c in req.context.candidates}
    assert len(candidates) == 3
    if all_fit:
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
    context = (
        scorer.initial_context(target, agent, candidates)
        if purpose == "INITIAL"
        else scorer.adaptation_context(target, agent, (benchmark,), candidates)
    )
    req = req.model_copy(update={"context": context})
    before = benchmark.model_dump_json()
    backend = PersonalMock()
    adapter = LayaAdapter(
        executor=PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission),
        request=req,
        approval=approve(req.model_dump(mode="json"), IntegrationAction.TOOL),
        configuration=cfg,
    )
    record = HarnessScoringAdvisor(DecisionAdvisorService(cfg, adapter=adapter)).evaluate(context)
    support = reasoning_support(record, cfg)
    assert record.status == "ADVISORY" and backend.calls == 1
    assert len(context.candidates) == (3 if all_fit else 2) and all(
        c.compatibility == "FIT" for c in context.candidates
    )
    assert len(support.scoring.excluded_candidates) == (0 if all_fit else 1)
    assert support.scoring.purpose == purpose and record.selected_candidate_id is None
    assert not support.execution_authority and benchmark.model_dump_json() == before


def test_existing_infer_is_reused_with_explicit_personal_model_path(personal, monkeypatch):
    import sys
    from types import SimpleNamespace

    from adaptive_agent_harness.advisor.worker_entry import infer

    request = personal[0]
    calls = []

    class Agent:
        def __init__(self, path, **kwargs):
            calls.append((path, kwargs))

        def predict(self, state, questions, **kwargs):
            return {
                "usage": {"truncated": False},
                "answers": {key: {"noul": 0.4} for key in questions},
            }

    torch = SimpleNamespace(set_num_threads=lambda n: None, set_num_interop_threads=lambda n: None)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "laya", SimpleNamespace(Agent=Agent))
    output = infer(request, model_root="/synthetic-private-stage/model")
    assert calls[0][0] == "/synthetic-private-stage/model"
    assert calls[0][1]["device"] == "cpu" and calls[0][1]["compile"] is False
    assert len(output["scores"]) == len(request.context.candidates)


@pytest.mark.parametrize("mode", ["ok", "timeout", "oom", "attach", "cleanup"])
def test_local_process_contract_without_starting_process(personal, tmp_path, monkeypatch, mode):
    req = personal[0]
    stage = tmp_path / "stage"
    (stage / "input").mkdir(parents=True)
    calls = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-sensitive-key")

    class Group:
        verified = True
        before = {"current_bytes": 0, "peak_bytes": 0, "events": {"oom_kill": 0}}

        def __init__(self, *args):
            pass

        def create(self):
            pass

        def attach(self, pid):
            assert pid == Process.pid
            if mode == "attach":
                raise ValueError("fixture attachment denied")

        def snapshot(self):
            return {
                "current_bytes": 0,
                "peak_bytes": 2147483648 if mode == "oom" else 1024,
                "events": {"oom_kill": int(mode == "oom")},
            }

        def kill(self):
            pass

        def cleanup(self, **kwargs):
            return mode != "cleanup"

    monkeypatch.setattr(
        "adaptive_agent_harness.advisor.personal_worker.PersonalMemoryCgroup", Group
    )

    class Process:
        pid = 123456789
        returncode = 0
        waits = 0

        def __init__(self, argv, **kwargs):
            calls.append((argv, kwargs))
            assert "OPENAI_API_KEY" not in kwargs["env"]
            kwargs["stdout"].write(b"{}")
            self.gate = os.dup(kwargs["pass_fds"][0])

        def wait(self, **kwargs):
            self.waits += 1
            if self.waits == 1:
                assert os.read(self.gate, 1) == (b"" if mode == "attach" else b"1")
                os.close(self.gate)
            if mode == "timeout" and self.waits == 1:
                self.returncode = None
                raise subprocess.TimeoutExpired("fixed-fixture", 30)
            self.returncode = -9 if mode in {"timeout", "oom", "attach"} else 0

    def killpg(pid, sig):
        assert pid == Process.pid
        if sig == 0:
            raise ProcessLookupError()

    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(os, "killpg", killpg)
    report = LocalLayaProcessBackend().run(req, stage)
    assert len(calls) == 1 and calls[0][0][1:4] == ["-I", "-B", "-S"]
    assert calls[0][1]["start_new_session"]
    assert report["cleanup_verified"] is (mode != "cleanup")
    assert not report["sandbox_verified"]
    assert report.get("timeout", False) is (mode == "timeout")
    assert report["oom_killed"] is (mode == "oom")
    assert report["memory_observation"]["enforced"] is (mode != "attach")
