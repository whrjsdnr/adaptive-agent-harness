"""Explicit local development scope; never an Agent Runtime or security sandbox."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from .base import SHA256, Contract, content_hash
from .decision_advisor import AdvisorModel
from .harness import HostPath
from .laya_worker import ModelFile, WorkerRequest


class PersonalLayaPlan(Contract):
    request_id: UUID = Field(default_factory=uuid4)
    operation: Literal["PERSONAL_LAYA_CPU_REASONING_ONCE"] = "PERSONAL_LAYA_CPU_REASONING_ONCE"
    model: AdvisorModel
    model_root: HostPath
    model_files: tuple[ModelFile, ...] = Field(min_length=5, max_length=5)
    environment_root: HostPath
    python_sha256: SHA256
    environment_sha256: SHA256
    lockfile: HostPath
    lockfile_sha256: SHA256
    implementation_sha256: SHA256
    ram_bytes: Literal[2147483648] = 2147483648
    cpu_threads: Literal[1] = 1
    max_sequence_tokens: int = Field(default=512, ge=128, le=1024, strict=True)
    max_input_bytes: Literal[16384] = 16384
    max_output_bytes: Literal[32768] = 32768
    initialization_timeout_seconds: Literal[20] = 20
    inference_timeout_seconds: Literal[10] = 10
    timeout_seconds: Literal[30] = 30
    reserve_headroom_bytes: Literal[1073741824] = 1073741824
    retries: Literal[0] = 0
    is_security_sandbox: Literal[False] = False
    mode: Literal["PERSONAL_LOCAL", "PERSONAL_ENFORCED"] = "PERSONAL_LOCAL"
    memory_enforcement: Literal["RSS_WATCHDOG", "CGROUP_V2"] = "RSS_WATCHDOG"
    memory_poll_seconds: Literal[0.05] = 0.05
    # Explicit delegated parent, bound by the request digest and fresh TOOL approval.
    # None remains parseable for planning; execution fails closed without delegation.
    cgroup_parent: HostPath | None = None
    network_enforcement: Literal["OFFLINE_LIBRARY_FLAGS_ONLY"] = "OFFLINE_LIBRARY_FLAGS_ONLY"

    @model_validator(mode="after")
    def fixed_local_scope(self):
        from pathlib import Path

        required = {
            "model.safetensors",
            "encoder/config.json",
            "rl_agent_config.json",
            "tokenizer/tokenizer.json",
            "tokenizer/tokenizer_config.json",
        }
        if {v.path for v in self.model_files} != required:
            raise ValueError("PERSONAL_LAYA_MODEL_MANIFEST_INCOMPLETE")
        weights = next(v for v in self.model_files if v.path == "model.safetensors")
        if (
            self.model.weights_sha256 != weights.sha256
            or self.model.model_id != "convaiinnovations/laya-multilingual"
            or self.model.revision != "1c5edc17a7acd8701df6fc341c0d179f1c62c982"
        ):
            raise ValueError("PERSONAL_LAYA_MODEL_IDENTITY_MISMATCH")
        if Path(self.environment_root).name != ".venv-laya":
            raise ValueError("PERSONAL_LAYA_DEDICATED_ENVIRONMENT_REQUIRED")
        if self.mode == "PERSONAL_LOCAL":
            if self.memory_enforcement != "RSS_WATCHDOG" or self.cgroup_parent is not None:
                raise ValueError("PERSONAL_LAYA_LOCAL_MODE_POLICY_MISMATCH")
        elif self.memory_enforcement != "CGROUP_V2":
            raise ValueError("PERSONAL_LAYA_ENFORCED_MODE_POLICY_MISMATCH")
        return self


class PersonalLayaRequest(WorkerRequest):
    # Reuse context validation, input digest, output and ledger contracts.
    plan: PersonalLayaPlan


class PersonalInitializationBudget(Contract):
    policy: Literal["PERSONAL_INITIALIZATION_V2"] = "PERSONAL_INITIALIZATION_V2"
    preflight_seconds: Literal[30] = 30
    model_verification_seconds: Literal[20] = 20
    staging_seconds: Literal[30] = 30
    spawn_seconds: Literal[5] = 5
    child_validation_seconds: Literal[5] = 5
    runtime_revalidation_seconds: Literal[20] = 20
    initialization_seconds: Literal[60] = 60
    host_seconds: Literal[90] = 90
    cleanup_seconds: Literal[5] = 5
    total_seconds: Literal[165] = 165
    cpu_time_seconds: Literal[90] = 90


class PersonalLayaInitializationPlan(PersonalLayaPlan):
    operation: Literal["PERSONAL_LAYA_CPU_INITIALIZE_ONCE"] = "PERSONAL_LAYA_CPU_INITIALIZE_ONCE"
    mode: Literal["PERSONAL_LOCAL"] = "PERSONAL_LOCAL"
    memory_enforcement: Literal["RSS_WATCHDOG"] = "RSS_WATCHDOG"
    cgroup_parent: Literal[None] = None
    inference_timeout_seconds: Literal[0] = 0
    inference_allowed: Literal[False] = False
    ram_bytes: Literal[2147483648, 3221225472] = 2147483648
    memory_policy: Literal["PERSONAL_INITIALIZATION_3G_V1"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    initialization_timeout_seconds: Literal[20, 60] = 20
    timeout_seconds: Literal[30, 90] = 30
    time_budget: PersonalInitializationBudget | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def initialization_budget_binding(self):
        expected = (20, 30) if self.time_budget is None else (60, 90)
        if (self.initialization_timeout_seconds, self.timeout_seconds) != expected:
            raise ValueError("PERSONAL_INITIALIZATION_BUDGET_MISMATCH")
        if self.ram_bytes == 3221225472:
            if self.memory_policy != "PERSONAL_INITIALIZATION_3G_V1" or self.time_budget is None:
                raise ValueError("PERSONAL_INITIALIZATION_MEMORY_POLICY_REQUIRED")
        elif self.memory_policy is not None:
            raise ValueError("PERSONAL_INITIALIZATION_MEMORY_POLICY_MISMATCH")
        return self


class PersonalInitializationContext(Contract):
    purpose: Literal["MODEL_INITIALIZATION_ONLY"] = "MODEL_INITIALIZATION_ONLY"
    model: AdvisorModel
    inference_allowed: Literal[False] = False

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class PersonalLayaInitializationRequest(PersonalLayaRequest):
    plan: PersonalLayaInitializationPlan
    context: PersonalInitializationContext

    @model_validator(mode="after")
    def supported_task(self):
        # Overrides the scoring-only parent validator; no fictional candidates/Agent input.
        if content_hash(self.context.model.model_dump(mode="json")) != content_hash(
            self.plan.model.model_dump(mode="json")
        ):
            raise ValueError("PERSONAL_INITIALIZATION_MODEL_BINDING_CHANGED")
        return self


class PersonalChoiceBudget(PersonalInitializationBudget):
    policy: Literal["PERSONAL_CHOICE_V3"] = "PERSONAL_CHOICE_V3"


class PersonalLayaChoicePlan(PersonalLayaPlan):
    operation: Literal["PERSONAL_LAYA_CPU_CHOICE_ONCE"] = "PERSONAL_LAYA_CPU_CHOICE_ONCE"
    mode: Literal["PERSONAL_LOCAL"] = "PERSONAL_LOCAL"
    memory_enforcement: Literal["RSS_WATCHDOG"] = "RSS_WATCHDOG"
    cgroup_parent: Literal[None] = None
    ram_bytes: Literal[3221225472] = 3221225472
    memory_policy: Literal["PERSONAL_CHOICE_3G_V1"] = "PERSONAL_CHOICE_3G_V1"
    initialization_timeout_seconds: Literal[60] = 60
    inference_timeout_seconds: Literal[10] = 10
    timeout_seconds: Literal[90] = 90
    time_budget: PersonalChoiceBudget


class PersonalLayaChoiceRequest(PersonalLayaRequest):
    plan: PersonalLayaChoicePlan

    @model_validator(mode="after")
    def initial_choice_only(self):
        context = self.context
        if (
            context.scoring is None
            or context.scoring.purpose not in ("INITIAL", "ADAPTATION")
            or context.scoring.model != self.plan.model
            or not 1 <= len(context.candidates) <= 3
            or (
                context.scoring.purpose == "ADAPTATION"
                and (
                    context.scoring.benchmark_evidence != "MEASURED"
                    or context.scoring.benchmark_sha256 is None
                    or context.scoring.baseline_resources is None
                    or not context.scoring.baseline_harness_sha256
                )
            )
            or any(
                c.compatibility != "FIT" or c.resource_policy != "PASS" for c in context.candidates
            )
        ):
            raise ValueError("PERSONAL_CHOICE_THREE_CORE_COMPATIBLE_CANDIDATES_REQUIRED")
        return self
