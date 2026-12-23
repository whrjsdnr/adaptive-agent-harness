"""Exact one-shot CPU inference envelope. No model code is imported here."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, model_validator

from .base import SHA256, Contract, content_hash
from .decision_advisor import AdvisorInput, AdvisorModel, LayaChoiceSignal
from .harness import ArtifactPath, HostPath, relative_artifact_path
from .profiles import ResourceLimits
from .secure_build import BuildSandbox


class ModelFile(Contract):
    path: ArtifactPath
    size_bytes: int = Field(gt=0, le=2 * 1024**3, strict=True)
    sha256: SHA256

    @model_validator(mode="after")
    def safe_path(self):
        relative_artifact_path(self.path)
        if not self.path.endswith((".json", ".safetensors", ".txt", ".model")):
            raise ValueError("WORKER_MODEL_FILE_TYPE_DENIED")
        return self


class WorkerPlan(Contract):
    request_id: UUID = Field(default_factory=uuid4)
    operation: Literal["LAYA_CPU_REASONING_ONCE"] = "LAYA_CPU_REASONING_ONCE"
    model: AdvisorModel
    model_root: HostPath
    model_files: tuple[ModelFile, ...] = Field(min_length=2, max_length=256)
    sandbox: BuildSandbox
    implementation_sha256: SHA256
    max_input_bytes: int = Field(default=16384, ge=1024, le=65536, strict=True)
    max_output_bytes: int = Field(default=32768, ge=1024, le=65536, strict=True)
    max_sequence_tokens: int = Field(default=512, ge=128, le=1024, strict=True)
    cpu_threads: Literal[1] = 1
    timeout_seconds: int = Field(default=60, ge=1, le=180, strict=True)
    initialization_timeout_seconds: int | None = Field(
        default=None, ge=1, le=180, strict=True, exclude_if=lambda v: v is None
    )
    inference_timeout_seconds: int | None = Field(
        default=None, ge=1, le=180, strict=True, exclude_if=lambda v: v is None
    )
    reserve_headroom_bytes: int = Field(default=1024**3, ge=512 * 1024**2, strict=True)
    require_separate_user_namespace: Literal[True] = True
    network: Literal["none"] = "none"
    retries: Literal[0] = 0

    @model_validator(mode="after")
    def fixed_scope(self):
        phases = (self.initialization_timeout_seconds, self.inference_timeout_seconds)
        if (phases[0] is None) != (phases[1] is None) or (
            phases[0] is not None and sum(phases) > self.timeout_seconds
        ):
            raise ValueError("WORKER_PHASE_TIMEOUT_BUDGET_INVALID")
        paths = [f.path for f in self.model_files]
        if sum(f.size_bytes for f in self.model_files) > 2 * 1024**3:
            raise ValueError("WORKER_MODEL_TOTAL_LIMIT")
        if len(set(paths)) != len(paths) or not {
            "model.safetensors",
            "rl_agent_config.json",
            "tokenizer/tokenizer.json",
            "tokenizer/tokenizer_config.json",
            "encoder/config.json",
        } <= set(paths):
            raise ValueError("WORKER_MODEL_MANIFEST_INCOMPLETE")
        weight = next(f for f in self.model_files if f.path == "model.safetensors")
        if weight.sha256 != self.model.weights_sha256 or self.model.model_id == "mock/laya-fixture":
            raise ValueError("WORKER_MODEL_IDENTITY_MISMATCH")
        if (
            self.sandbox.cpu_cores != 1
            or self.sandbox.pids != 16
            or self.sandbox.ram_bytes > 3 * 1024**3
            or self.sandbox.timeout_seconds != self.timeout_seconds
        ):
            raise ValueError("WORKER_RESOURCE_POLICY_MISMATCH")
        return self


class WorkerRequest(Contract):
    plan: WorkerPlan
    context: AdvisorInput
    output_root: HostPath
    ledger_path: HostPath

    @model_validator(mode="after")
    def supported_task(self):
        if any(m.evidence == "SIMULATED" for m in self.context.benchmark) or (
            self.context.scoring is not None
            and self.context.scoring.benchmark_evidence == "SIMULATED"
        ):
            raise ValueError("WORKER_SYNTHETIC_BENCHMARK_FORBIDDEN")
        if self.context.task == "FAILURE_CAUSE":
            raise ValueError("WORKER_CANDIDATE_SCORING_ONLY")
        if len(self.context.candidates) > 4:
            raise ValueError("WORKER_SMALL_CANDIDATE_SET_REQUIRED")
        return self

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


WorkerStatus = Literal[
    "SUCCESS",
    "BLOCKED",
    "TIMEOUT",
    "OOM",
    "MEMORY_LIMIT_EXCEEDED",
    "MODEL_MISSING",
    "HASH_MISMATCH",
    "INPUT_INVALID",
    "OUTPUT_INVALID",
    "PROCESS_FAILED",
    "CLEANUP_UNKNOWN",
]


class WorkerScore(Contract):
    candidate_id: UUID
    raw_score: float = Field(ge=0, le=1, strict=True)
    score_type: Literal["BINARY_SIGNAL", "CHOICE_RELATIVE_PROBABILITY"] = "BINARY_SIGNAL"
    calibration_status: Literal["UNCALIBRATED"] = "UNCALIBRATED"
    uncertainty_status: Literal["UNKNOWN"] = "UNKNOWN"


class VerifiedModelFile(Contract):
    path: ArtifactPath
    sha256: SHA256
    size_bytes: int = Field(gt=0, strict=True)
    device: int = Field(ge=0, strict=True)
    inode: int = Field(gt=0, strict=True)
    mtime_ns: int = Field(ge=0, strict=True)
    ctime_ns: int = Field(ge=0, strict=True)
    mode: int = Field(ge=0, strict=True)
    uid: int = Field(ge=0, strict=True)
    nlink: Literal[1] = 1


class ModelVerificationBinding(Contract):
    root_device: int = Field(ge=0, strict=True)
    root_inode: int = Field(gt=0, strict=True)
    files: tuple[VerifiedModelFile, ...] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def unique_files(self):
        if len({f.path for f in self.files}) != 5:
            raise ValueError("MODEL_BINDING_DUPLICATE_FILE")
        return self


class WorkerOutput(Contract):
    model_binding: ModelVerificationBinding | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    choice_signal: LayaChoiceSignal | None = Field(default=None, exclude_if=lambda v: v is None)
    input_sha256: SHA256
    model_sha256: SHA256
    scores: tuple[WorkerScore, ...] = Field(min_length=1, max_length=16)
    initialization_ms: float = Field(ge=0)
    inference_ms: float = Field(ge=0)
    peak_rss_bytes: int = Field(ge=0, strict=True)
    cpu_seconds: float = Field(ge=0)

    @model_validator(mode="after")
    def choice_evidence(self):
        if self.choice_signal is not None:
            signal = self.choice_signal
            expected = {p.candidate_id: p.probability for p in signal.probabilities}
            if (
                signal.input_sha256 != self.input_sha256
                or signal.model.weights_sha256 != self.model_sha256
                or len(self.scores) != len(expected)
                or {s.candidate_id for s in self.scores} != set(expected)
                or any(
                    s.raw_score != expected[s.candidate_id]
                    or s.score_type != "CHOICE_RELATIVE_PROBABILITY"
                    for s in self.scores
                )
            ):
                raise ValueError("WORKER_CHOICE_EVIDENCE_CHANGED")
        elif any(s.score_type == "CHOICE_RELATIVE_PROBABILITY" for s in self.scores):
            raise ValueError("WORKER_CHOICE_SIGNAL_REQUIRED")
        return self


class WorkerMemorySample(Contract):
    current_bytes: int = Field(ge=0, strict=True)
    peak_bytes: int = Field(ge=0, strict=True)
    events: dict[str, int]

    @model_validator(mode="after")
    def safe_counts(self):
        if "oom_kill" not in self.events or any(
            type(v) is not int or v < 0 for v in self.events.values()
        ):
            raise ValueError("WORKER_MEMORY_EVENTS_INVALID")
        return self


class WorkerMemoryObservation(Contract):
    enforced: StrictBool
    limit_bytes: Literal[2147483648]
    before: WorkerMemorySample | None = None
    after: WorkerMemorySample | None = None
    error: (
        Literal[
            "CGROUP_SETUP_OR_VERIFICATION_FAILED",
            "CGROUP_CLEANUP_FAILED",
            "CGROUP_OBSERVATION_FAILED",
        ]
        | None
    ) = None


class TaskExitEvidence(Contract):
    tid: int
    starttime: int
    state_before: str = Field(max_length=1)
    state_after: str = Field(max_length=1)
    flags_before: int
    flags_after: int
    rss_present: StrictBool
    swap_present: StrictBool


class ProcessObservation(Contract):
    elapsed_ms: float = Field(default=0, ge=0)
    state: Literal[
        "RUNNING_OBSERVED",
        "LEADER_ZOMBIE_THREADS_ALIVE",
        "EXIT_CONFIRMED",
        "OBSERVATION_FAILED_WHILE_RUNNING",
        "PID_IDENTITY_CHANGED",
        "MEMORY_LIMIT_EXCEEDED",
        "TIMEOUT_TERMINATED",
        "CLEANUP_FAILED",
        "EXIT_TRANSITION_PENDING",
    ]
    pid: int | None = None
    tgid: int | None = None
    starttime: int | None = None
    leader_state: str | None = Field(default=None, max_length=1)
    threads: int | None = Field(default=None, ge=0, le=4096)
    memory_tid: int | None = None
    memory_tid_starttime: int | None = None
    rss_present: StrictBool | None = None
    swap_present: StrictBool | None = None
    pidfd_exited: StrictBool | None = None
    popen_exit_code: int | None = None
    window_started_ms: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    window_ended_ms: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    status_state: str | None = Field(default=None, max_length=1, exclude_if=lambda v: v is None)
    stat_state_after: str | None = Field(default=None, max_length=1, exclude_if=lambda v: v is None)
    pidfd_before: StrictBool | None = Field(default=None, exclude_if=lambda v: v is None)
    pidfd_after: StrictBool | None = Field(default=None, exclude_if=lambda v: v is None)
    popen_before: int | None = Field(default=None, exclude_if=lambda v: v is None)
    popen_after: int | None = Field(default=None, exclude_if=lambda v: v is None)
    all_tasks_exiting: StrictBool | None = Field(default=None, exclude_if=lambda v: v is None)
    fault_tid: int | None = Field(default=None, exclude_if=lambda v: v is None)
    failure_rule: Literal["UNVERIFIED_TASK", "LIVE_MISSING_MM", "TASK_SET_CHANGED"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    tasks: tuple[TaskExitEvidence, ...] | None = Field(
        default=None, max_length=64, exclude_if=lambda v: v is None
    )
    result_state: Literal["UNKNOWN", "PRODUCED", "CHILD_VALIDATED"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    parent_result_validated: Literal[False] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    termination_signals_before: int | None = Field(
        default=None, ge=0, exclude_if=lambda v: v is None
    )


class PersonalCleanupObservation(Contract):
    status: Literal["RUNNING", "COMPLETED", "FAILED"]
    term_signals: int = Field(default=0, ge=0, strict=True)
    kill_signals: int = Field(default=0, ge=0, strict=True)
    wait_called: StrictBool = False
    owned_child_reaped: StrictBool = False
    remaining_descendants: int | None = Field(default=None, ge=0)
    grace_seconds: Literal[1.0] = 1.0
    elapsed_ms: float = Field(default=0, ge=0)
    failure_code: (
        Literal[
            "WAIT_FAILED",
            "CLEANUP_DEADLINE",
            "IDENTITY_CHANGED",
            "DESCENDANTS_REMAIN",
            "CLEANUP_UNVERIFIED",
        ]
        | None
    ) = None


class LocalMemoryObservation(Contract):
    cleanup: PersonalCleanupObservation | None = Field(default=None, exclude_if=lambda v: v is None)
    process_events: tuple[ProcessObservation, ...] | None = Field(
        default=None, max_length=64, exclude_if=lambda v: v is None
    )
    mechanism: Literal["RSS_WATCHDOG"] = "RSS_WATCHDOG"
    kernel_enforced: Literal[False] = False
    monitoring_verified: StrictBool = False
    runner_state: (
        Literal[
            "CREATED",
            "RUNNING",
            "COMPLETED",
            "FAILED",
            "TIMEOUT",
            "MEMORY_EXCEEDED",
            "OBSERVATION_FAILED",
        ]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)
    lifecycle_status: (
        Literal[
            "RUNNING_OBSERVED",
            "EXITED_CLEANLY",
            "EXITED_WITH_ERROR",
            "EXITED_AFTER_TIMEOUT",
            "OBSERVATION_FAILED_WHILE_RUNNING",
            "PID_IDENTITY_CHANGED",
            "MEMORY_LIMIT_EXCEEDED",
        ]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)
    exit_race_confirmed: StrictBool | None = Field(default=None, exclude_if=lambda v: v is None)
    observation_error: (
        Literal[
            "MEMORY_FIELDS_MISSING",
            "PROCESS_IDENTITY_CHANGED",
            "PROC_ACCESS_DENIED",
            "INVALID_SAMPLE",
            "UNKNOWN",
        ]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)
    monitoring_status: (
        Literal[
            "MONITORING_ACTIVE",
            "PROCESS_EXITED",
            "TIMEOUT_TERMINATED",
            "OBSERVATION_FAILED",
            "PID_IDENTITY_CHANGED",
            "CLEANUP_FAILED",
        ]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)
    limit_bytes: Literal[2147483648, 3221225472] = 2147483648
    poll_seconds: Literal[0.05] = 0.05
    peak_tree_rss_bytes: int | None = Field(default=None, ge=0, strict=True)
    peak_tree_swap_bytes: int | None = Field(default=None, ge=0, strict=True)
    peak_tree_rss_plus_swap_bytes: int | None = Field(
        default=None, ge=0, strict=True, exclude_if=lambda v: v is None
    )
    samples: int = Field(default=0, ge=0, strict=True)
    mem_available_before_bytes: int | None = Field(default=None, ge=0, strict=True)
    mem_available_last_bytes: int | None = Field(default=None, ge=0, strict=True)
    host_swap_used_before_bytes: int | None = Field(default=None, ge=0, strict=True)
    host_swap_used_after_bytes: int | None = Field(default=None, ge=0, strict=True)
    host_swap_delta_bytes: int | None = Field(default=None, strict=True)
    termination_reason: (
        Literal["RSS_THRESHOLD_EXCEEDED", "HOST_MEMORY_PRESSURE", "OBSERVATION_FAILED", "TIMEOUT"]
        | None
    ) = None
    oom_status: Literal["UNKNOWN", "MEMORY_ERROR_REPORTED"] = "UNKNOWN"
    process_exit_code: int | None = None


DiagnosticStage = Literal[
    "PREFLIGHT",
    "MODEL_VERIFICATION",
    "STAGING",
    "RUNTIME_VALIDATION",
    "SUBPROCESS_CREATE",
    "CHILD_VALIDATION",
    "CHILD_RUNTIME_VERIFICATION",
    "MODEL_FILE_VERIFICATION",
    "MODEL_WEIGHTS_HASH",
    "MODEL_TOKENIZER_HASH",
    "MODEL_CONFIG_HASH",
    "TORCH_IMPORT",
    "LAYA_IMPORT",
    "MODEL_INITIALIZATION",
    "TOKENIZER_INITIALIZATION",
    "MODEL_CONFIGURATION",
    "SAFETENSORS_LOADING",
    "MODEL_READY",
    "INFERENCE",
    "RESULT_VALIDATION",
    "RESULT_RETURN",
    "CLEANUP",
]
TimeoutSource = Literal[
    "CHILD_VALIDATION_DEADLINE",
    "PREFLIGHT_DEADLINE",
    "MODEL_VERIFICATION_DEADLINE",
    "STAGING_DEADLINE",
    "HOST_DEADLINE",
    "WORKER_WATCHDOG",
    "INITIALIZATION_DEADLINE",
    "INFERENCE_DEADLINE",
    "CHILD_TIMEOUT_UNKNOWN",
    "UNKNOWN",
]


class WorkerStageEvent(Contract):
    validation_code: (
        Literal[
            "WORKER_INPUT_COVERAGE_UNKNOWN",
            "LAYA_CHOICE_QUESTION_MISMATCH",
            "LAYA_CHOICE_ANSWER_SCHEMA_INVALID",
            "LAYA_CHOICE_CANDIDATE_IDS_CHANGED",
            "LAYA_CHOICE_EVIDENCE_CHANGED",
            "LAYA_CHOICE_WIRE_INPUT_CHANGED",
            "RESULT_SCHEMA_INVALID",
        ]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)
    stage: DiagnosticStage
    event: Literal["START", "END", "TIMEOUT", "ERROR"]
    elapsed_ms: float = Field(ge=0)
    timeout_source: TimeoutSource | None = None


class PersonalWorkerDiagnostics(Contract):
    # Events are observations, not proof of model correctness or execution authority.
    status: Literal["VALID", "TRUNCATED", "INVALID", "UNAVAILABLE"] = "UNAVAILABLE"
    events: tuple[WorkerStageEvent, ...] = Field(default=(), max_length=128)
    timeout_source: TimeoutSource = "UNKNOWN"
    last_stage: DiagnosticStage | None = None
    worker_pid: int | None = Field(default=None, gt=0)
    worker_start_ticks: int | None = Field(default=None, ge=0)
    exit_code: int | None = None
    cleanup_confirmed: StrictBool = False
    peak_rss_plus_swap_bytes: int | None = Field(default=None, ge=0)


class InitializationOutput(Contract):
    operation: Literal["MODEL_INITIALIZATION_ONLY"]
    input_sha256: SHA256
    model_sha256: SHA256
    model_ready: Literal[True]
    initialization_ms: float = Field(ge=0)
    peak_rss_bytes: int = Field(ge=0, strict=True)
    cpu_seconds: float = Field(ge=0)
    inference_calls: Literal[0]


class PreservedChoiceResult(Contract):
    path: Literal["choice-result-summary.json"] = "choice-result-summary.json"
    sha256: SHA256
    states: tuple[
        Literal[
            "RESULT_PRODUCED",
            "RESULT_VALIDATED",
            "SAFETY_VERIFIED",
            "RESULT_ACCEPTED",
            "RESULT_QUARANTINED",
        ],
        ...,
    ]
    execution_authority: Literal[False] = False


class WorkerReceipt(Contract):
    preserved_result: PreservedChoiceResult | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    request_id: UUID
    request_sha256: SHA256
    input_sha256: SHA256
    model: AdvisorModel
    approval_id: UUID
    status: WorkerStatus
    worker_status: WorkerStatus
    output: WorkerOutput | InitializationOutput | None = None
    elapsed_ms: float = Field(ge=0)
    process_attempted: StrictBool = False
    process_started: StrictBool | None = None
    cleanup_confirmed: StrictBool = False
    reservation_held: StrictBool = False
    exit_code: int | None = None
    execution_authority: Literal[False] = False
    evidence_kind: Literal["MOCK_VERIFIED", "UNVERIFIED"] = "UNVERIFIED"
    execution_scope: Literal["PERSONAL_CPU_PROCESS"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    memory_observation: WorkerMemoryObservation | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    local_memory_observation: LocalMemoryObservation | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    diagnostics: PersonalWorkerDiagnostics | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    preparation_events: tuple[WorkerStageEvent, ...] | None = Field(
        default=None, max_length=16, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def no_false_success(self):
        if self.preserved_result and self.status == "SUCCESS":
            if "RESULT_QUARANTINED" in self.preserved_result.states:
                raise ValueError("WORKER_QUARANTINED_RESULT_NOT_ACCEPTABLE")
        if self.preserved_result and "RESULT_ACCEPTED" in self.preserved_result.states:
            if self.status != "SUCCESS" or "SAFETY_VERIFIED" not in self.preserved_result.states:
                raise ValueError("WORKER_QUARANTINED_RESULT_NOT_ACCEPTABLE")
        if self.status == "SUCCESS" and (
            not self.output or not self.cleanup_confirmed or self.reservation_held
        ):
            raise ValueError("WORKER_SUCCESS_REQUIRES_OUTPUT_AND_CLEANUP")
        if self.output and (
            self.output.input_sha256 != self.input_sha256
            or self.output.model_sha256 != self.model.weights_sha256
        ):
            raise ValueError("WORKER_RECEIPT_EVIDENCE_CHANGED")
        return self


class WorkerEvent(Contract):
    sequence: int = Field(ge=1)
    kind: Literal["RESERVED", "RESULT"]
    subject_sha256: SHA256
    result_sha256: SHA256 | None = None


class WorkerAudit(Contract):
    audit: tuple[WorkerEvent, ...] = ()


class WorkerState(Contract):
    payload_kind: Literal["LAYA_WORKER_V1"] = "LAYA_WORKER_V1"
    used_requests: tuple[UUID, ...] = Field(default=(), max_length=128)
    used_approvals: tuple[UUID, ...] = Field(default=(), max_length=128)
    held_request: UUID | None = None
    held_limits: ResourceLimits | None = None
    receipts: tuple[WorkerReceipt, ...] = Field(default=(), max_length=128)
    reports: WorkerAudit = Field(default_factory=WorkerAudit)
