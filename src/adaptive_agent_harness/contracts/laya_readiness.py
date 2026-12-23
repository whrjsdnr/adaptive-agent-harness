"""Readiness evidence only; no download, installation or execution approvals."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .base import SHA256, Contract
from .harness import ArtifactPath

GitOID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$", strict=True)]


class ModelAcquisitionFile(Contract):
    path: ArtifactPath
    size_bytes: int = Field(gt=0, strict=True)
    git_blob_oid: GitOID
    publisher_sha256: SHA256 | None = None
    locally_verified: Literal[False] = False


class ModelAcquisitionManifest(Contract):
    repository: Literal["convaiinnovations/laya"] = "convaiinnovations/laya"
    revision: GitOID
    subfolder: Literal["multilingual"] = "multilingual"
    files: tuple[ModelAcquisitionFile, ...] = Field(min_length=5, max_length=256)
    source_commit: GitOID
    license: Literal["Apache-2.0"] = "Apache-2.0"
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def exact_inventory(self):
        required = {
            "model.safetensors",
            "encoder/config.json",
            "rl_agent_config.json",
            "tokenizer/tokenizer.json",
            "tokenizer/tokenizer_config.json",
        }
        if {f.path for f in self.files} != required or len(self.files) != 5:
            raise ValueError("LAYA_MODEL_INVENTORY_MISMATCH")
        return self

    @property
    def total_bytes(self):
        return sum(f.size_bytes for f in self.files)

    @property
    def sha256_complete(self):
        return all(f.publisher_sha256 is not None for f in self.files)

    def download_url(self, file: ModelAcquisitionFile):
        if file not in self.files:
            raise ValueError("LAYA_MODEL_MEMBER_NOT_IN_MANIFEST")
        return f"https://huggingface.co/{self.repository}/resolve/{self.revision}/{self.subfolder}/{file.path}"


class InferenceReadinessEvidence(Contract):
    model_manifest: ModelAcquisitionManifest
    local_model_verified: bool = False
    complete_local_wheel_closure_verified: bool = False
    runtime_image_verified: bool = False
    separate_user_namespace_verified: bool = False
    cgroup_and_network_verified: bool = False
    remote_code_disabled_verified: bool = False
    memory_available_bytes: int | None = Field(default=None, ge=0)
    memory_psi_avg10: float | None = Field(default=None, ge=0, le=100)
    memory_budget_bytes: Literal[2147483648] = 2147483648
    headroom_bytes: Literal[1073741824] = 1073741824
    measured_torch_initialization_peak_rss_bytes: int | None = Field(default=None, ge=1)
    measured_worker_loading_peak_rss_bytes: int | None = Field(default=None, ge=1)
    measured_worker_inference_peak_rss_bytes: int | None = Field(default=None, ge=1)
    memory_measurement_environment_matches: bool = False
    fresh_execution_approval_verified: bool = False


class InferenceReadinessReport(Contract):
    status: Literal["BLOCKED_NOT_EXECUTABLE", "PRECONDITIONS_OBSERVED_REQUIRES_EXECUTION_GATE"]
    blockers: tuple[str, ...]
    # Even complete readiness evidence is not an IntegrationApproval.
    execution_authority: Literal[False] = False
