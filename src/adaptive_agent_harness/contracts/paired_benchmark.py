"""Exact ABBA trials and bounded parallelism; old four-run scopes are unchanged."""

from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, content_hash
from .incubation import HarnessSpecification
from .llm import SessionAudit
from .parallelism import Parallelism
from .personal_benchmark import PersonalBenchmarkPlan, PersonalBenchmarkReceipt
from .profiles import AgentProfile, HostProfile, TargetProfile


class ParallelCPUPlan(Contract):
    operation: Literal["PERSONAL_PARALLEL_CPU_BENCHMARK"] = "PERSONAL_PARALLEL_CPU_BENCHMARK"
    mode: Literal["DEV_TEST"] = "DEV_TEST"
    plan_id: UUID = Field(default_factory=uuid4)
    expires_at: AwareDatetime
    source_root: str
    source_files: dict[str, SHA256]
    python_executable: str
    python_sha256: SHA256
    time_executable: str
    time_sha256: SHA256
    implementation_sha256: SHA256
    agent: AgentProfile
    host: HostProfile
    target: TargetProfile
    harness: HarnessSpecification
    parallelism: Parallelism
    cpu_affinity: tuple[int, ...] = Field(min_length=1, max_length=4)
    timeout_seconds: Literal[30] = 30
    cleanup_seconds: Literal[5] = 5
    memory_poll_seconds: Literal[0.05] = 0.05
    reserve_headroom_bytes: Literal[1073741824] = 1073741824
    mem_available_bytes: Literal[4294967296] = 4294967296
    max_output_bytes: Literal[65536] = 65536
    reference_benchmark_id: UUID | None = None

    @property
    def ram_bytes(self) -> int:
        return self.harness.resource_limits.ram_bytes

    @model_validator(mode="after")
    def fixed_fixture(self):
        root = Path(__file__).absolute().parents[3] / "tests/fixtures/parallel_cpu_agent"
        limits = self.harness.resource_limits
        if (
            self.source_root != str(root)
            or set(self.source_files) != {"app.py", "workload.json"}
            or limits is None
            or limits.ram_bytes != 1024**3
            or limits.cpu_cores != len(self.cpu_affinity)
            or len(set(self.cpu_affinity)) != len(self.cpu_affinity)
            or min(self.cpu_affinity) < 0
            or self.harness.execution_mode != "PYTHON"
            or self.harness.environment_references
            or self.harness.argv
            != (
                self.python_executable,
                "-I",
                "-S",
                "-B",
                "app.py",
                "--workers",
                str(self.parallelism.workers),
                "--rounds",
                "1000",
            )
            or self.harness.agent_id != self.agent.agent_id
            or self.harness.agent_source_sha256 != self.agent.source.content_sha256
            or self.harness.target_id != self.target.target_id
            or self.target.based_on_host_id not in (None, self.host.host_id)
        ):
            raise ValueError("PARALLEL_CPU_SCOPE_INVALID")
        return self


class PairedBenchmarkPlan(Contract):
    operation: Literal["PERSONAL_ABBA_BENCHMARK"] = "PERSONAL_ABBA_BENCHMARK"
    plan_id: UUID = Field(default_factory=uuid4)
    expires_at: AwareDatetime
    baseline: PersonalBenchmarkPlan | ParallelCPUPlan
    adapted: PersonalBenchmarkPlan | ParallelCPUPlan
    output_root: str
    blocks: int = Field(default=5, ge=5, le=20)
    warmups_each: Literal[1] = 1
    bootstrap_samples: int = Field(default=2000, ge=1000, le=10000)
    bootstrap_seed: Literal[0] = 0
    minimum_improvement: Literal[0.05] = 0.05
    maximum_cv: Literal[0.10] = 0.10

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))

    @property
    def execution_count(self) -> int:
        return 2 + 4 * self.blocks

    @model_validator(mode="after")
    def comparable(self):
        a, b = self.baseline, self.adapted
        if (
            type(a) is not type(b)
            or a.source_root != b.source_root
            or a.source_files != b.source_files
            or a.agent != b.agent
            or a.host != b.host
            or a.target != b.target
            or a.python_sha256 != b.python_sha256
            or a.python_executable != b.python_executable
            or a.time_sha256 != b.time_sha256
            or a.time_executable != b.time_executable
            or a.implementation_sha256 != b.implementation_sha256
            or a.cpu_affinity != b.cpu_affinity
            or a.timeout_seconds != b.timeout_seconds
            or a.cleanup_seconds != b.cleanup_seconds
            or a.memory_poll_seconds != b.memory_poll_seconds
            or a.expires_at < self.expires_at
            or b.expires_at < self.expires_at
            or Path(self.output_root).is_absolute() is False
            or ".." in Path(self.output_root).parts
            or a.harness.environment_references != b.harness.environment_references
        ):
            raise ValueError("PAIRED_CONDITIONS_DIFFER")
        if isinstance(a, ParallelCPUPlan) and a.parallelism.workers != 1:
            raise ValueError("PARALLEL_BASELINE_REQUIRES_ONE_WORKER")
        return self


class PairedRecord(Contract):
    order: int = Field(ge=0)
    block: int | None = Field(default=None, ge=0)
    arm: Literal["A", "B"]
    warmup: bool
    started_at: AwareDatetime
    completed_at: AwareDatetime
    started_monotonic: float = Field(ge=0)
    completed_monotonic: float = Field(ge=0)
    receipt: PersonalBenchmarkReceipt

    @model_validator(mode="after")
    def times_and_warmup(self):
        if (
            self.completed_monotonic < self.started_monotonic
            or self.receipt.benchmark.conditions.warmup != self.warmup
            or (self.block is None) != self.warmup
        ):
            raise ValueError("PAIRED_RECORD_INVALID")
        return self


class PairedBenchmarkState(Contract):
    payload_kind: Literal["PERSONAL_ABBA_V1"] = "PERSONAL_ABBA_V1"
    plan: PairedBenchmarkPlan
    approval_id: UUID
    status: Literal["RUNNING", "COMPLETED", "FAILED"] = "RUNNING"
    records: tuple[PairedRecord, ...] = Field(default=(), max_length=82)
    pending_order: int | None = Field(default=None, ge=0)
    failure_code: str | None = Field(default=None, pattern=r"^[A-Z_]{1,80}$")
    reports: SessionAudit = Field(default_factory=SessionAudit)
