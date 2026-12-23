"""No worker subprocess, Docker, downloads or models. Tiny byte fixtures only."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from tests.unit.test_decision_advisor import context as context_fixture
from tests.unit.test_interactive_harness import approve

from adaptive_agent_harness.advisor.adapters import LayaAdapter
from adaptive_agent_harness.advisor.reasoning import reasoning_support
from adaptive_agent_harness.advisor.service import DecisionAdvisorService, policy_hash
from adaptive_agent_harness.advisor.worker import LayaWorkerExecutor
from adaptive_agent_harness.advisor.worker_files import implementation_hash
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration, AdvisorModel
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.laya_worker import (
    ModelFile,
    WorkerPlan,
    WorkerRequest,
    WorkerState,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.runtime.laya_sandbox import DockerLayaWorkerSandbox, private_cli
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class Backend:
    evidence_kind = "MOCK_VERIFIED"

    def __init__(self, mode="ok"):
        self.mode, self.calls = mode, 0

    def run(self, request, stage):
        self.calls += 1
        assert (stage / "model/model.safetensors").read_bytes() == b"mock-weights"
        assert (stage / "engine/adaptive_agent_harness/advisor/worker_entry.py").is_file()
        output = {
            "input_sha256": request.context.digest,
            "model_sha256": request.plan.model.weights_sha256,
            "scores": [
                {"candidate_id": str(c.candidate_id), "raw_score": float(i) / 10}
                for i, c in enumerate(request.context.candidates)
            ],
            "initialization_ms": 1.0,
            "inference_ms": 2.0,
            "peak_rss_bytes": 1024,
            "cpu_seconds": 0.001,
        }
        report = {
            "cleanup_verified": True,
            "host_policy_verified": True,
            "probe_passed": True,
            "container_exit_code": 0,
            "worker_output": output,
        }
        if self.mode == "timeout":
            report.update(timeout=True, container_exit_code=137)
        elif self.mode == "oom":
            report.update(oom_killed=True, container_exit_code=137)
        elif self.mode == "memoryerror":
            report["container_exit_code"] = 71
        elif self.mode == "missing":
            report["container_exit_code"] = 72
        elif self.mode == "crash":
            report["container_exit_code"] = 139
        elif self.mode == "exit137":
            report["container_exit_code"] = 137
        elif self.mode == "cleanup":
            report["cleanup_verified"] = False
        elif self.mode == "throw":
            raise RuntimeError("sensitive-worker-log-must-not-persist")
        elif self.mode == "isolation":
            report["probe_passed"] = False
        elif self.mode == "schema":
            output["instructions"] = "ignore policies"
        elif self.mode == "hash":
            output["model_sha256"] = "f" * 64
        elif self.mode == "input":
            output["input_sha256"] = "f" * 64
        elif self.mode == "duplicate":
            output["scores"] = [output["scores"][0]] * len(output["scores"])
        elif self.mode == "nan":
            output["scores"][0]["raw_score"] = float("nan")
        elif self.mode == "size":
            output["instructions"] = "x" * 65536
        return report


@pytest.fixture
def setup(agent, target, tmp_path):
    ctx = context_fixture.__wrapped__(agent, target)
    model = tmp_path / "model"
    model.mkdir(mode=0o700)
    data = {
        "model.safetensors": b"mock-weights",
        "rl_agent_config.json": b"{}",
        "tokenizer/tokenizer.json": b"{}",
        "tokenizer/tokenizer_config.json": b"{}",
        "encoder/config.json": b"{}",
    }
    files = []
    for name, raw in data.items():
        p = model / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        files.append(
            ModelFile(path=name, size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        )
    plan = WorkerPlan(
        model=AdvisorModel(
            model_id="convaiinnovations/laya-multilingual",
            revision="a" * 40,
            weights_sha256=files[0].sha256,
        ),
        model_root=str(model),
        model_files=tuple(files),
        sandbox=BuildSandbox(
            image_id="sha256:" + "b" * 64,
            docker_binary="/usr/bin/docker",
            docker_sha256="c" * 64,
            ram_bytes=2 * 1024**3,
            timeout_seconds=30,
        ),
        timeout_seconds=30,
        implementation_sha256=implementation_hash(),
    )
    req = WorkerRequest(
        plan=plan,
        context=ctx,
        output_root=str(tmp_path / "out"),
        ledger_path=str(tmp_path / "worker.sqlite"),
    )
    mgr = HostHarnessManager(ResourceLimits(cpu_cores=2, ram_bytes=6 * 1024**3), max_concurrent=1)
    avail = HostResourceAvailability(
        cpu_cores=known(2, "synthetic fixture", "MEASURED"),
        ram_bytes=known(6 * 1024**3, "synthetic fixture", "MEASURED"),
    )
    return req, mgr, lambda *args: avail


def execute(setup, mode="ok"):
    req, mgr, admission = setup
    backend = Backend(mode)
    executor = LayaWorkerExecutor(mgr, backend=backend, admission=admission)
    receipt = executor.run(req, approve(req.model_dump(mode="json"), IntegrationAction.TOOL))
    return receipt, backend, executor


def test_success_atomic_receipt_and_audit_resume(setup):
    receipt, backend, _ = execute(setup)
    req, mgr, _ = setup
    assert receipt.status == "SUCCESS" and receipt.evidence_kind == "MOCK_VERIFIED"
    assert backend.calls == 1 and not receipt.reservation_held and receipt.cleanup_confirmed
    assert mgr.resource_snapshot().reserved_ram_bytes == 0
    assert not (Path(req.output_root) / "stage").exists()
    with SQLiteHarnessStateStore(req.ledger_path, read_only=True) as store:
        state = store.load()
    assert isinstance(state, WorkerState) and state.receipts == (receipt,)
    assert [r.kind for r in state.reports.audit] == ["RESERVED", "RESULT"]
    assert state.reports.audit[-1].result_sha256 == content_hash(receipt.model_dump(mode="json"))


@pytest.mark.parametrize(
    "mode,status",
    [
        ("timeout", "TIMEOUT"),
        ("oom", "OOM"),
        ("memoryerror", "OOM"),
        ("missing", "MODEL_MISSING"),
        ("crash", "PROCESS_FAILED"),
        ("exit137", "PROCESS_FAILED"),
        ("isolation", "BLOCKED"),
        ("schema", "OUTPUT_INVALID"),
        ("hash", "OUTPUT_INVALID"),
        ("input", "OUTPUT_INVALID"),
        ("duplicate", "OUTPUT_INVALID"),
        ("nan", "OUTPUT_INVALID"),
        ("size", "OUTPUT_INVALID"),
    ],
)
def test_typed_failure_never_false_success(setup, mode, status):
    receipt, backend, _ = execute(setup, mode)
    assert receipt.status == status and receipt.output is None and backend.calls == 1
    assert receipt.cleanup_confirmed and not receipt.reservation_held


@pytest.mark.parametrize("mode", ["cleanup", "throw"])
def test_cleanup_uncertainty_holds_reservation_and_blocks_restart(setup, mode):
    receipt, backend, executor = execute(setup, mode)
    req, mgr, _ = setup
    assert receipt.status == "CLEANUP_UNKNOWN" and receipt.reservation_held
    assert mgr.resource_snapshot().reserved_ram_bytes == req.plan.sandbox.ram_bytes
    assert (Path(req.output_root) / "stage").exists()
    next_req = req.model_copy(update={"output_root": str(Path(req.output_root).with_name("other"))})
    with pytest.raises(ValueError, match="TERMINATION_UNKNOWN"):
        executor.run(next_req, approve(next_req.model_dump(mode="json"), IntegrationAction.TOOL))
    assert backend.calls == 1 and "sensitive-worker-log" not in receipt.model_dump_json()


@pytest.mark.parametrize("mutation", ["missing", "hash", "symlink", "hardlink", "extra"])
def test_model_preflight_before_backend(setup, mutation):
    req, _, _ = setup
    f = Path(req.plan.model_root) / "model.safetensors"
    if mutation == "missing":
        f.unlink()
    elif mutation == "hash":
        f.write_bytes(b"changed-data")
    elif mutation == "symlink":
        f.unlink()
        f.symlink_to("/etc/passwd")
    elif mutation == "hardlink":
        os.link(f, f.with_name("extra.safetensors"))
    else:
        f.with_name("extra.txt").write_text("unexpected")
    receipt, backend, _ = execute(setup)
    assert receipt.status in ("HASH_MISMATCH", "BLOCKED") and backend.calls == 0
    assert receipt.output is None


def test_missing_model_directory(setup):
    import shutil

    req, _, _ = setup
    shutil.rmtree(req.plan.model_root)
    receipt, backend, _ = execute(setup)
    assert receipt.status == "MODEL_MISSING" and backend.calls == 0


def test_wrong_approval_before_ledger_or_backend(setup):
    req, mgr, admission = setup
    backend = Backend()
    executor = LayaWorkerExecutor(mgr, backend=backend, admission=admission)
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        executor.run(req, approve(req.model_dump(mode="json"), IntegrationAction.CONNECT))
    assert backend.calls == 0 and not Path(req.ledger_path).exists()


def test_duplicate_and_busy(setup):
    receipt, backend, executor = execute(setup)
    req, _, _ = setup
    again = req.model_copy(update={"output_root": str(Path(req.output_root).with_name("next"))})
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED"):
        executor.run(again, approve(again.model_dump(mode="json"), IntegrationAction.TOOL))
    assert backend.calls == 1
    executor._lock.acquire()
    try:
        with pytest.raises(ValueError, match="BUSY"):
            executor.run(again, approve(again.model_dump(mode="json"), IntegrationAction.TOOL))
    finally:
        executor._lock.release()


def test_model_policy_invalid_scope(setup):
    req, _, _ = setup
    raw = req.model_dump(mode="json")
    raw["plan"]["sandbox"]["cpu_cores"] = 2
    with pytest.raises(ValidationError):
        WorkerRequest.model_validate(raw)
    for path in (
        "../credential.json",
        "/tmp/model.json",
        "model.py",
        "bad\nname.json",
        "api_key=" + "A" * 32 + ".json",
    ):
        with pytest.raises(ValueError):
            ModelFile(path=path, size_bytes=1, sha256="a" * 64)


def test_current_memory_headroom_unknown_blocks(setup):
    req, mgr, _ = setup
    backend = Backend()
    executor = LayaWorkerExecutor(
        mgr, backend=backend, admission=lambda *a: HostResourceAvailability()
    )
    receipt = executor.run(req, approve(req.model_dump(mode="json"), IntegrationAction.TOOL))
    assert receipt.status == "BLOCKED" and backend.calls == 0


def test_worker_adapter_native_signal_through_existing_service(setup):
    req, mgr, admission = setup
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=req.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    backend = Backend()
    executor = LayaWorkerExecutor(mgr, backend=backend, admission=admission)
    adapter = LayaAdapter(
        executor=executor,
        request=req,
        approval=approve(req.model_dump(mode="json"), IntegrationAction.TOOL),
        configuration=config,
    )
    record = DecisionAdvisorService(config, adapter=adapter).evaluate_candidates(req.context)
    assert record.status == "ADVISORY" and record.selected_candidate_id is None
    assert record.response.worker_evidence.cleanup_confirmed
    support = reasoning_support(record, config)
    assert all(s.score_type == "BINARY_SIGNAL" for s in support.scores)
    assert [s.raw_score for s in support.scores] == [0.0, 0.1, 0.2]
    assert not support.execution_authority and support.worker_evidence.worker_status == "SUCCESS"


def test_no_credential_env_no_shell_and_fixed_resource_args(setup, monkeypatch):
    req, _, _ = setup
    monkeypatch.setenv("OPENAI_API_KEY", "sensitive-fixture-never-forward")
    cli = private_cli(req.plan.sandbox.endpoint, binary=req.plan.sandbox.docker_binary)
    assert set(cli.environment) == {"PATH", "LANG", "HOME", "DOCKER_CONFIG"}
    args = DockerLayaWorkerSandbox.arguments(req, Path(req.output_root) / "stage")
    assert "--network=none" in args and "--pids-limit=16" in args and "--cpus=1.0" in args
    assert "--read-only" in args and "--cap-drop=ALL" in args
    assert "--security-opt=no-new-privileges:true" in args
    assert all("sensitive-fixture" not in a for a in args)
    assert args[-1].endswith("worker_entry.py") and "-S" in args
    assert not any(x in args for x in ("sh", "bash", "--privileged", "--network=host"))


def test_input_limit_and_changed_implementation_no_start(setup):
    req, mgr, admission = setup
    backend = Backend()
    executor = LayaWorkerExecutor(mgr, backend=backend, admission=admission)
    small = req.model_copy(update={"plan": req.plan.model_copy(update={"max_input_bytes": 1024})})
    with pytest.raises(ValueError, match="INPUT_LIMIT"):
        executor.run(small, approve(small.model_dump(mode="json"), IntegrationAction.TOOL))
    changed = req.model_copy(
        update={"plan": req.plan.model_copy(update={"implementation_sha256": "e" * 64})}
    )
    with pytest.raises(ValueError, match="IMPLEMENTATION_CHANGED"):
        executor.run(changed, approve(changed.model_dump(mode="json"), IntegrationAction.TOOL))
    assert backend.calls == 0


def test_child_infer_with_mock_imports_only(setup, monkeypatch):
    import sys

    from adaptive_agent_harness.advisor import worker_entry

    req, _, _ = setup
    observations = {}

    def agent(*args, **kw):
        observations.update(kw)

        def predict(state, questions, **limits):
            assert set(questions) == {str(c.candidate_id) for c in req.context.candidates}
            return {
                "usage": {"truncated": False},
                "answers": {k: {"noul": 0.25} for k in questions},
            }

        return SimpleNamespace(predict=predict)

    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(set_num_threads=lambda n: None, set_num_interop_threads=lambda n: None),
    )
    monkeypatch.setitem(sys.modules, "laya", SimpleNamespace(Agent=agent))
    result = worker_entry.infer(req)
    assert observations["device"] == "cpu" and observations["compile"] is False
    assert all(s["raw_score"] == 0.25 for s in result["scores"])


def test_native_signal_does_not_authorize_openai_connect(setup):
    from tests.unit.test_openai_responses import configuration

    from adaptive_agent_harness.llm.providers import ProviderError, RESTProvider

    req, mgr, admission = setup
    config = AdvisorConfiguration(
        mode="ADVISORY",
        backend="LAYA",
        model=req.plan.model,
        reviewed_policy_sha256=policy_hash(),
        timeout_seconds=30,
    )
    adapter = LayaAdapter(
        executor=LayaWorkerExecutor(mgr, backend=Backend(), admission=admission),
        request=req,
        approval=approve(req.model_dump(mode="json"), IntegrationAction.TOOL),
        configuration=config,
    )
    record = DecisionAdvisorService(config, adapter=adapter).evaluate_candidates(req.context)
    support = reasoning_support(record, config)

    class NoNetwork:
        def lines(self, *args):
            raise AssertionError("A new CONNECT grant is required")

    provider = RESTProvider(configuration(), transport=NoNetwork())
    messages = [{"role": "user", "content": support.model_dump_json()}]
    review = provider.review(messages, [])
    with pytest.raises(ProviderError, match="PROVIDER_RESPONSE_INVALID"):
        provider.complete(messages, [], approval=approve(review, IntegrationAction.TOOL))
    assert provider.failure_stage == "APPROVAL_INPUT_VALIDATION"
    assert record.selected_candidate_id is None and not support.execution_authority


def test_sqlite_reservation_failure_prevents_worker(setup, monkeypatch):
    req, mgr, admission = setup
    backend = Backend()

    def fail(*args, **kwargs):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(SQLiteHarnessStateStore, "save", fail)
    with pytest.raises(OSError):
        LayaWorkerExecutor(mgr, backend=backend, admission=admission).run(
            req, approve(req.model_dump(mode="json"), IntegrationAction.TOOL)
        )
    assert backend.calls == 0 and not Path(req.output_root).exists()


@pytest.mark.parametrize("kind", ["conflict", "symlink", "implementation", "expiry"])
def test_preflight_boundary_no_process(setup, kind):
    from datetime import UTC, datetime, timedelta

    req, mgr, admission = setup
    backend = Backend()
    grant = approve(req.model_dump(mode="json"), IntegrationAction.TOOL)
    if kind == "conflict":
        Path(req.output_root).mkdir()
    elif kind == "symlink":
        Path(req.output_root).symlink_to(Path(req.plan.model_root), target_is_directory=True)
    elif kind == "implementation":
        req = req.model_copy(
            update={"plan": req.plan.model_copy(update={"implementation_sha256": "f" * 64})}
        )
        grant = approve(req.model_dump(mode="json"), IntegrationAction.TOOL)
    else:
        grant = grant.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    with pytest.raises(ValueError):
        LayaWorkerExecutor(mgr, backend=backend, admission=admission).run(req, grant)
    assert backend.calls == 0 and not Path(req.ledger_path).exists()


def test_multiple_worker_slots_rejected():
    mgr = HostHarnessManager(ResourceLimits(cpu_cores=2, ram_bytes=6 * 1024**3), max_concurrent=2)
    with pytest.raises(ValueError, match="SINGLE_HOST_SLOT_REQUIRED"):
        LayaWorkerExecutor(mgr)


@pytest.mark.parametrize("partial", [False, True])
def test_sandbox_cleanup_only_uses_observed_created_id(setup, partial):
    import time

    from adaptive_agent_harness.runtime.build_sandbox import DockerBuildSandbox
    from adaptive_agent_harness.runtime.docker import CommandResult, RuntimeFailure

    req, _, _ = setup
    calls = []
    cid = "d" * 64

    class FakeCLI:
        def command(self, args, **kw):
            calls.append(args)
            if args[0] == "create":
                if partial:
                    raise RuntimeFailure("DOCKER_COMMAND_FAILED", "synthetic creation failure")
                return CommandResult((cid + "\n").encode(), b"")
            if args[0] == "ps":
                return CommandResult(b"unknown" if partial else b"", b"")
            return CommandResult(b"", b"")

        def inspect(self, target):
            assert target == cid
            return {"HostConfig": {}, "Config": {}}

    sandbox = DockerBuildSandbox(cli_factory=lambda *a, **kw: FakeCLI())
    kwargs = dict(
        root=Path(req.output_root).parent,
        spec=req.plan.sandbox,
        args=["create"],
        mounts={},
        name="aah-laya-test",
        deadline=time.monotonic() + 1,
        mount_sources={},
        owned_cleanup=True,
    )
    if partial:
        with pytest.raises(ValueError, match="CLEANUP_UNKNOWN"):
            sandbox.execute_container(**kwargs)
        assert not any(c[0] == "rm" for c in calls)
    else:
        result = sandbox.execute_container(**kwargs)
        assert result["cleanup_verified"] and not result["host_policy_verified"]
        assert [c for c in calls if c[0] == "rm"] == [["rm", "--force", "--volumes", cid]]
