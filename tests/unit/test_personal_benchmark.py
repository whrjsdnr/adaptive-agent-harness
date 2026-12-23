"""Recorded/injected observations only: never dispatch the CPU Agent or GNU time."""

import hashlib
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_harness_conversation import choice as choice_fixture
from tests.unit.test_harness_conversation import flow as flow_fixture
from tests.unit.test_harness_conversation import personal as personal_fixture
from tests.unit.test_interactive_harness import approve

from adaptive_agent_harness.advisor.worker_files import implementation_hash
from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
from adaptive_agent_harness.benchmark.comparison import BenchmarkComparisonEngine
from adaptive_agent_harness.benchmark.personal import (
    PersonalBenchmarkRunner,
    command,
    summarize_batch,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.incubation import HarnessSpecification
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.optimization import ComparisonPolicy
from adaptive_agent_harness.contracts.personal_benchmark import (
    PersonalBenchmarkPlan,
    PersonalRunObservation,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

flow = flow_fixture
choice = choice_fixture
personal = personal_fixture


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def plan(flow, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "adaptive_agent_harness.benchmark.personal.system_memory", lambda: (5 * 1024**3, 0)
    )
    tools = flow[0].loop.tools
    source = Path(__file__).absolute().parents[1] / "fixtures/incubation_agent"
    agent = AgentAnalyzer().analyze(
        source, operational_requirements=tools.agent.requirements, include_requirement_analysis=True
    )
    python = Path(sys.executable).resolve()
    executable = Path("/usr/bin/time").resolve()
    return PersonalBenchmarkPlan(
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        source_root=str(source),
        source_files={p.name: sha(p) for p in source.iterdir() if p.is_file()},
        python_executable=str(python),
        python_sha256=sha(python),
        time_executable=str(executable),
        time_sha256=sha(executable),
        implementation_sha256=implementation_hash(),
        output_root=str(tmp_path / "cpu-batch"),
        agent=agent,
        host=tools.host,
        target=tools.target,
        cpu_affinity=(min(os.sched_getaffinity(0)),),
        harness=HarnessSpecification(
            agent_id=agent.agent_id,
            agent_source_sha256=agent.source.content_sha256,
            target_id=tools.target.target_id,
            version="baseline",
            execution_mode="PYTHON",
            argv=(str(python), "-I", "-S", "-B", "app.py", "--workers", "4", "--rounds", "1000"),
            resource_limits=ResourceLimits(cpu_cores=1, ram_bytes=1024**3),
        ),
    )


class Backend:
    def __init__(self, failure=None, wall=2):
        self.calls = 0
        self.failure = failure
        self.wall = wall

    def run(self, plan, directory, files):
        self.calls += 1
        values = dict(
            evidence="SIMULATED",
            exit_code=0,
            wall_seconds=self.wall,
            cpu_seconds_final=1,
            lifetime_peak_rss_bytes=16 * 1024**2,
            sampled_peak_rss_swap_bytes=16 * 1024**2,
            monitoring_verified=True,
            cleanup_verified=True,
            output_matches=True,
        )
        if self.failure:
            values.update(self.failure)
        return PersonalRunObservation(**values)


def run(plan, backend):
    return PersonalBenchmarkRunner(backend).run(
        plan, approve(plan.model_dump(mode="json"), IntegrationAction.EXECUTE)
    )


def test_batch_warmup_metrics_sqlite_and_duplicate_block(plan):
    backend = Backend()
    state = run(plan, backend)
    assert backend.calls == 4 and state.status == "COMPLETED"
    assert [r.benchmark.conditions.warmup for r in state.receipts] == [True, False, False, False]
    assert all(r.benchmark.execution_evidence == "SIMULATED" for r in state.receipts)
    assert summarize_batch(state)["repetitions"] == 3
    assert summarize_batch(state)["p95_seconds"] == 2
    db = Path(plan.output_root) / "benchmark.sqlite"
    before = sha(db)
    with SQLiteHarnessStateStore(db, read_only=True) as store:
        assert store.load() == state
    assert sha(db) == before
    with pytest.raises(FileExistsError):
        run(plan, backend)
    assert backend.calls == 4


@pytest.mark.parametrize(
    "action",
    [
        IntegrationAction.TOOL,
        IntegrationAction.CONNECT,
        IntegrationAction.PACKAGE,
        IntegrationAction.SESSION_OPEN,
    ],
)
def test_non_execution_approvals_cannot_start_agent(plan, action):
    backend = Backend()
    with pytest.raises(ValueError, match="EXECUTE_APPROVAL"):
        PersonalBenchmarkRunner(backend).run(plan, approve(plan.model_dump(mode="json"), action))
    assert backend.calls == 0 and not Path(plan.output_root).exists()


@pytest.mark.parametrize(
    "failure",
    [
        {"exit_code": 1, "error_code": "EXECUTION_FAILED"},
        {"timed_out": True, "error_code": "TIMEOUT"},
        {"error_code": "MEMORY_EXCEEDED"},
        {"monitoring_verified": False, "error_code": "OBSERVATION_FAILED"},
        {"cleanup_verified": False, "error_code": "CLEANUP_FAILED"},
        {"output_matches": False, "error_code": "OUTPUT_INVALID"},
    ],
)
def test_failure_is_recorded_and_stops_without_excluding_run(plan, failure):
    backend = Backend(failure)
    state = run(plan, backend)
    assert backend.calls == 1 and state.status == "FAILED" and len(state.receipts) == 1
    assert state.receipts[0].benchmark.functional_validation.status == "FAIL"
    assert state.reports.audit[-1].kind == "ERROR"


@pytest.mark.parametrize("field", ["implementation_sha256", "python_sha256", "time_sha256"])
def test_changed_hashes_block_before_backend(plan, field):
    backend = Backend()
    changed = plan.model_copy(update={field: "f" * 64})
    with pytest.raises(ValueError, match="CHANGED"):
        run(changed, backend)
    assert backend.calls == 0


def test_changed_subject_expired_approval_and_source_are_not_executed(plan):
    backend = Backend()
    grant = approve(plan.model_dump(mode="json"), IntegrationAction.EXECUTE)
    for change in (
        {"subject_sha256": "f" * 64},
        {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
    ):
        with pytest.raises(ValueError, match="EXECUTE_APPROVAL"):
            PersonalBenchmarkRunner(backend).run(plan, grant.model_copy(update=change))
    changed = plan.model_copy(
        update={"source_files": {**plan.source_files, "workload.json": "f" * 64}}
    )
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        run(changed, backend)
    assert backend.calls == 0


def test_resource_and_argv_scope_cannot_be_rebound(plan):
    for harness in (
        plan.harness.model_copy(update={"argv": ("sh", "-c", "whoami")}),
        plan.harness.model_copy(
            update={"resource_limits": ResourceLimits(cpu_cores=4, ram_bytes=1024**3)}
        ),
    ):
        with pytest.raises(ValidationError):
            PersonalBenchmarkPlan.model_validate_json(
                plan.model_copy(update={"harness": harness}).model_dump_json()
            )
    argv = command(plan)
    assert "sh" not in argv and argv[-1].endswith("personal_entry.py")


def test_worse_candidate_keeps_baseline_and_simulated_never_measured(plan, tmp_path):
    base = run(plan, Backend())
    candidate = plan.model_copy(
        update={
            "output_root": str(tmp_path / "adapted"),
            "reference_benchmark_id": base.receipts[1].benchmark.benchmark_id,
            "harness": plan.harness.model_copy(
                update={"harness_id": __import__("uuid").uuid4(), "version": "adapted"}
            ),
        }
    )
    adapted = run(candidate, Backend(wall=3))
    a = [r.benchmark for r in base.receipts]
    b = [r.benchmark for r in adapted.receipts]
    comparison = BenchmarkComparisonEngine().compare_simulated(a, b, policy=ComparisonPolicy())
    assert comparison.decision == "MOCK_REJECTED"
    real = BenchmarkComparisonEngine().compare(a, b, policy=ComparisonPolicy())
    assert real.decision != "ACCEPTED" and "EXECUTION_NOT_MEASURED" in real.reasons
    assert (
        content_hash(plan.harness.model_dump(mode="json"))
        == base.receipts[1].benchmark.harness_sha256
    )


def test_backend_failure_is_audited_without_fabricated_measurement(plan):
    class Broken:
        def run(self, *args):
            raise RuntimeError("sensitive upstream error must not be persisted")

    with pytest.raises(RuntimeError):
        run(plan, Broken())
    root = Path(plan.output_root)
    with SQLiteHarnessStateStore(root / "benchmark.sqlite", read_only=True) as store:
        state = store.load()
    assert state.status == "FAILED" and not state.receipts
    receipt = next(root.glob("*/failure-receipt.json")).read_text()
    assert "sensitive" not in receipt and '"execution_started": "UNKNOWN"' in receipt


def test_receipt_failure_keeps_sqlite_observation_and_prevents_replay(plan, monkeypatch):
    from adaptive_agent_harness.benchmark import personal

    original = personal._write

    def fail(path, data):
        if path.name == "receipt.json":
            raise OSError("disk full")
        original(path, data)

    monkeypatch.setattr(personal, "_write", fail)
    backend = Backend()
    with pytest.raises(OSError):
        run(plan, backend)
    with SQLiteHarnessStateStore(
        Path(plan.output_root) / "benchmark.sqlite", read_only=True
    ) as store:
        state = store.load()
    assert state.status == "FAILED" and len(state.receipts) == 1
    with pytest.raises(FileExistsError):
        run(plan, backend)
    assert backend.calls == 1


def test_host_memory_pressure_blocks_before_execution(plan, monkeypatch):
    monkeypatch.setattr(
        "adaptive_agent_harness.benchmark.personal.system_memory", lambda: (3 * 1024**3, 0)
    )
    backend = Backend()
    with pytest.raises(ValueError, match="HOST_MEMORY_PRESSURE"):
        run(plan, backend)
    assert backend.calls == 0
