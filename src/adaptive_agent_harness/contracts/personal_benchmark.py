"""Exact trusted-fixture execution reviews, distinct from model TOOL permission."""

import math
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, content_hash
from .harness import HostPath
from .incubation import BenchmarkResult, HarnessSpecification
from .llm import SessionAudit
from .profiles import AgentProfile, HostProfile, TargetProfile


class PersonalBenchmarkPlan(Contract):
    operation: Literal["PERSONAL_FIXED_CPU_BENCHMARK"] = "PERSONAL_FIXED_CPU_BENCHMARK"
    mode: Literal["DEV_TEST"] = "DEV_TEST"
    plan_id: UUID = Field(default_factory=uuid4)
    expires_at: AwareDatetime
    source_root: HostPath
    source_files: dict[str, SHA256]
    python_executable: HostPath
    python_sha256: SHA256
    time_executable: HostPath
    time_sha256: SHA256
    implementation_sha256: SHA256
    output_root: HostPath
    agent: AgentProfile
    host: HostProfile
    target: TargetProfile
    harness: HarnessSpecification
    cpu_affinity: tuple[int, ...] = Field(min_length=1, max_length=3)
    repetitions: Literal[3] = 3
    warmups: Literal[0, 1] = 1
    timeout_seconds: Literal[30] = 30
    cleanup_seconds: Literal[5] = 5
    batch_timeout_seconds: Literal[145] = 145
    memory_poll_seconds: Literal[0.05] = 0.05
    reserve_headroom_bytes: Literal[1073741824] = 1073741824
    mem_available_bytes: Literal[4294967296] = 4294967296
    max_output_bytes: Literal[65536] = 65536
    network_policy: Literal["TRUSTED_OFFLINE_FIXTURE_NOT_SANDBOX"] = (
        "TRUSTED_OFFLINE_FIXTURE_NOT_SANDBOX"
    )
    reference_benchmark_id: UUID | None = None
    benchmark_group: Literal["BASELINE", "ADAPTED"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def exact_fixture(self):
        from pathlib import Path

        expected = Path(__file__).absolute().parents[3] / "tests/fixtures/incubation_agent"
        limits = self.harness.resource_limits
        if (
            Path(self.source_root) != expected
            or set(self.source_files) != {"app.py", "workload.json"}
            or self.harness.execution_mode != "PYTHON"
            or self.harness.agent_id != self.agent.agent_id
            or self.harness.agent_source_sha256 != self.agent.source.content_sha256
            or self.harness.target_id != self.target.target_id
            or self.target.based_on_host_id not in (None, self.host.host_id)
            or self.harness.argv
            != (
                self.python_executable,
                "-I",
                "-S",
                "-B",
                "app.py",
                "--workers",
                "4",
                "--rounds",
                "1000",
            )
            or self.harness.environment_references
            or limits is None
            or limits.cpu_cores not in (1, 2, 3)
            or limits.ram_bytes
            not in (268435456, 536870912, 805306368, 1073741824, 2147483648, 3221225472)
            or len(self.cpu_affinity) != limits.cpu_cores
            or len(set(self.cpu_affinity)) != len(self.cpu_affinity)
            or min(self.cpu_affinity) < 0
        ):
            raise ValueError("PERSONAL_BENCHMARK_SCOPE_INVALID")
        return self

    @property
    def ram_bytes(self) -> int:
        return self.harness.resource_limits.ram_bytes

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class PersonalRunObservation(Contract):
    evidence: Literal["MEASURED", "SIMULATED"]
    exit_code: int | None
    wall_seconds: float = Field(gt=0)
    cpu_seconds_final: float | None = Field(default=None, ge=0)
    lifetime_peak_rss_bytes: int | None = Field(default=None, ge=0)
    sampled_peak_rss_swap_bytes: int | None = Field(default=None, ge=0)
    timed_out: bool = False
    monitoring_verified: bool
    cleanup_verified: bool
    output_matches: bool
    output_sha256: SHA256 | None = None
    parallel_evidence_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    error_code: (
        Literal[
            "TIMEOUT",
            "MEMORY_EXCEEDED",
            "OBSERVATION_FAILED",
            "CLEANUP_FAILED",
            "EXECUTION_FAILED",
            "OUTPUT_INVALID",
            "RESOURCE_USAGE_UNKNOWN",
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def finite_measurements(self):
        if not math.isfinite(self.wall_seconds) or (
            self.cpu_seconds_final is not None and not math.isfinite(self.cpu_seconds_final)
        ):
            raise ValueError("PERSONAL_BENCHMARK_NONFINITE")
        return self


class PersonalBenchmarkReceipt(Contract):
    run_id: UUID
    approval_id: UUID
    plan_sha256: SHA256
    observation: PersonalRunObservation
    benchmark: BenchmarkResult

    @model_validator(mode="after")
    def evidence_binding(self):
        if (
            self.run_id != self.benchmark.run_id
            or self.observation.evidence != self.benchmark.execution_evidence
        ):
            raise ValueError("PERSONAL_BENCHMARK_RECEIPT_BINDING_CHANGED")
        return self


class PersonalBenchmarkState(Contract):
    payload_kind: Literal["PERSONAL_BENCHMARK_V1"] = "PERSONAL_BENCHMARK_V1"
    plan_sha256: SHA256
    approval_id: UUID
    status: Literal["RUNNING", "COMPLETED", "FAILED"] = "RUNNING"
    receipts: tuple[PersonalBenchmarkReceipt, ...] = Field(default=(), max_length=4)
    reports: SessionAudit = Field(default_factory=SessionAudit)
