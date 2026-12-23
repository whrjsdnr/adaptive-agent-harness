"""Explicit, expiring Personal development scope; never a Production grant."""

from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .llm import LLMConfiguration, SessionAudit
from .operating import AgentPreparation


class DevBenchmarkPolicy(Contract):
    operation: Literal["PERSONAL_FIXED_CPU_BENCHMARK"] = "PERSONAL_FIXED_CPU_BENCHMARK"
    source_files: dict[str, SHA256]
    python_executable: str
    python_sha256: SHA256
    time_executable: str
    time_sha256: SHA256
    cpu_affinity: tuple[int]  # Exactly one permitted logical CPU.
    max_ram_bytes: Literal[1073741824] = 1073741824
    baseline_runs: Literal[4] = 4
    adapted_runs: Literal[4] = 4
    timeout_seconds: Literal[30] = 30
    cleanup_seconds: Literal[5] = 5
    carryover_ledger: str
    carryover_sha256: SHA256


class DevBenchmarkReservation(Contract):
    group: Literal["BASELINE", "ADAPTED"]
    plan_id: UUID
    plan_sha256: SHA256
    approval_id: UUID
    runs: int = Field(ge=1, le=4)
    output_root: str


class DevPairedPolicy(Contract):
    operation: Literal["PERSONAL_ABBA_BENCHMARK"] = "PERSONAL_ABBA_BENCHMARK"
    source_files: dict[str, SHA256]
    python_executable: str
    python_sha256: SHA256
    time_executable: str
    time_sha256: SHA256
    cpu_affinity: tuple[int, int, int, int]
    max_ram_bytes: Literal[1073741824] = 1073741824
    blocks: Literal[5] = 5
    max_runs: Literal[44] = 44
    carryover_ledger: str
    carryover_sha256: SHA256


class DevPairedReservation(Contract):
    plan_id: UUID
    plan_sha256: SHA256
    approval_id: UUID
    adapted_workers: Literal[2, 4]
    runs: Literal[22] = 22
    output_root: str


class DevTestScope(Contract):
    mode: Literal["DEV_TEST"] = "DEV_TEST"
    scope_id: UUID = Field(default_factory=uuid4)
    expires_at: AwareDatetime
    approved_by: Literal["EXPLICIT_USER_PERSONAL_DEVELOPMENT_POLICY"]
    test_root: str
    fixture_root: str
    fixture_sha256: SHA256
    preparation: AgentPreparation
    model_root: str
    model_manifest_sha256: SHA256
    environment_root: str
    environment_sha256: SHA256
    lockfile_sha256: SHA256
    configuration: LLMConfiguration
    synthetic_prompts: tuple[str, ...] = Field(min_length=1, max_length=8)
    provider: Literal["openai"] = "openai"
    model: Literal["gpt-5.4-mini"] = "gpt-5.4-mini"
    endpoint: Literal["https://api.openai.com/v1/responses"] = "https://api.openai.com/v1/responses"
    max_requests: int = Field(default=20, ge=1, le=20)
    max_tokens: int = Field(default=8020480, ge=1, le=8020480)
    max_cost_usd: Decimal = Field(default=Decimal("1"), gt=0, le=1)
    max_output_tokens: int = Field(default=1024, ge=1, le=1024)
    request_timeout_seconds: Literal[30] = 30
    # Finite local iterations too. This ceiling adds a limit to the user's scope.
    max_laya_runs: int = Field(default=10, ge=1, le=10)
    max_grants: Literal[256] = 256
    cpu_threads: Literal[1] = 1
    rss_swap_bytes: Literal[3221225472] = 3221225472
    mem_available_bytes: Literal[4294967296] = 4294967296
    memory_poll_seconds: Literal[0.05] = 0.05
    initialization_seconds: Literal[60] = 60
    inference_seconds: Literal[10] = 10
    host_seconds: Literal[90] = 90
    total_seconds: Literal[165] = 165
    cleanup_seconds: Literal[5] = 5
    benchmark_policy: DevBenchmarkPolicy | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    paired_policy: DevPairedPolicy | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def finite_scope(self):
        if not 0 < (self.expires_at - self.created_at).total_seconds() <= 86400:
            raise ValueError("DEV_TEST_SCOPE_EXPIRY_INVALID")
        c = self.configuration
        if self.benchmark_policy is not None and self.paired_policy is not None:
            raise ValueError("DEV_TEST_CONFLICTING_BENCHMARK_POLICIES")
        if (self.benchmark_policy or self.paired_policy) is not None and self.max_requests > 10:
            raise ValueError("DEV_TEST_PHASE11_REQUEST_LIMIT")
        if (
            c.provider != "openai"
            or c.model != self.model
            or c.paid_model_review is None
            or c.paid_model_review.input_usd_per_million != Decimal("0.75")
            or c.paid_model_review.output_usd_per_million != Decimal("4.50")
            or c.max_output_tokens > self.max_output_tokens
            or c.timeout_seconds != 30
        ):
            raise ValueError("DEV_TEST_CONFIGURATION_MISMATCH")
        return self


class DevTestCall(Contract):
    approval_id: UUID
    request_sha256: SHA256
    status: Literal["RESERVED", "SETTLED"] = "RESERVED"
    charged_tokens: int = Field(ge=0)
    charged_usd: Decimal = Field(ge=0)
    input_price: Decimal = Field(ge=Decimal("0.75"))
    output_price: Decimal = Field(ge=Decimal("4.50"))
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class DevTestLedger(Contract):
    payload_kind: Literal["DEV_TEST_LEDGER_V1"] = "DEV_TEST_LEDGER_V1"
    scope_sha256: SHA256
    calls: tuple[DevTestCall, ...] = Field(default=(), max_length=20)
    laya_requests: tuple[UUID, ...] = Field(default=(), max_length=10)
    granted_subjects: tuple[SHA256, ...] = Field(default=(), max_length=256)
    benchmark_reservations: tuple[DevBenchmarkReservation, ...] = Field(
        default=(), max_length=8, exclude_if=lambda v: not v
    )
    paired_reservations: tuple[DevPairedReservation, ...] = Field(
        default=(), max_length=2, exclude_if=lambda v: not v
    )
    reports: SessionAudit = Field(default_factory=SessionAudit)


class DevDockerRecoveryBudget(Contract):
    """Explicit additive recovery authority; historical usage is carried forward."""

    purpose: Literal["PHASE12_TIMEOUT_OOM_ARM64_RECOVERY"]
    max_builds: Literal[6] = 6
    max_containers: Literal[46] = 46
    max_cleanup: Literal[52] = 52
    max_packages: Literal[12] = 12


class DevDockerScope(Contract):
    """Separate finite Docker development authority; no legacy grant migration."""

    mode: Literal["DEV_TEST"] = "DEV_TEST"
    scope_id: UUID = Field(default_factory=uuid4)
    approved_by: Literal["EXPLICIT_USER_PHASE12_DOCKER_POLICY"]
    expires_at: AwareDatetime
    test_root: str
    fixture_root: str
    source_files: dict[str, SHA256]
    implementation_sha256: SHA256
    docker_sha256: SHA256
    parent_ledger: str
    parent_ledger_sha256: SHA256
    operations: dict[SHA256, str] = Field(min_length=1, max_length=256)
    recovery: DevDockerRecoveryBudget | None = Field(default=None, exclude_if=lambda v: v is None)
    max_builds: Literal[3] = 3
    max_containers: Literal[40] = 40
    max_native: Literal[36] = 36
    cpu_affinity: tuple[int, int, int, int]
    ram_bytes: Literal[1073741824] = 1073741824
    pids: Literal[16] = 16
    timeout_seconds: Literal[30] = 30
    cleanup_seconds: Literal[5] = 5
    build_seconds: Literal[60] = 60
    scratch_bytes: Literal[8388608] = 8388608
    downloads: Literal[False] = False

    @model_validator(mode="after")
    def bounded_docker(self):
        from .integration import IntegrationAction

        if not 0 < (self.expires_at - self.created_at).total_seconds() <= 86400:
            raise ValueError("DEV_DOCKER_EXPIRY_INVALID")
        allowed = {
            a.value
            for a in (
                IntegrationAction.BUILD,
                IntegrationAction.EXECUTE,
                IntegrationAction.TERMINATE,
                IntegrationAction.PACKAGE,
            )
        }
        if not set(self.operations.values()) <= allowed:
            raise ValueError("DEV_DOCKER_ACTION_DENIED")
        if tuple(sorted(set(self.cpu_affinity))) != self.cpu_affinity:
            raise ValueError("DEV_DOCKER_AFFINITY_INVALID")
        return self


class DevDockerReservation(Contract):
    subject_sha256: SHA256
    action: str
    kind: Literal["BUILD", "CONTAINER", "NATIVE", "CLEANUP", "PACKAGE"]
    approval_id: UUID


class DevDockerLedger(Contract):
    payload_kind: Literal["DEV_DOCKER_LEDGER_V1"] = "DEV_DOCKER_LEDGER_V1"
    latest_stage: Literal[
        "PLANNED",
        "BUILD",
        "CONTAINER",
        "NATIVE",
        "CLEANUP",
        "PACKAGE",
        "PASS",
        "FAILED",
        "BLOCKED",
        "COMPLETED",
    ] = "PLANNED"
    latest_worker: int | None = Field(default=None, ge=1, le=4)
    latest_metric_worker: int | None = Field(default=None, ge=1, le=4)
    latest_cpu_seconds: float | None = Field(default=None, ge=0)
    latest_rss_swap_bytes: int | None = Field(default=None, ge=0)
    scope_sha256: SHA256
    parent_ledger_sha256: SHA256
    reservations: tuple[DevDockerReservation, ...] = Field(default=(), max_length=256)
    reports: SessionAudit = Field(default_factory=SessionAudit)
