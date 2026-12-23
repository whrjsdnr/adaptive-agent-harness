"""A proposed personal Research session is a review input, never execution authority."""

from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from adaptive_agent_harness.contracts.base import SHA256, Contract


class ResearchSessionRequest(Contract):
    status: Literal["REQUESTED"] = "REQUESTED"
    mode: Literal["PERSONAL_DEV_TEST"] = "PERSONAL_DEV_TEST"
    objective: Literal["RESEARCH_NATIVE_CLI_LANGGRAPH_MOCK"] = "RESEARCH_NATIVE_CLI_LANGGRAPH_MOCK"
    session_id: UUID = Field(default_factory=uuid4)
    project_root: str
    source_root: str
    package_sha256: SHA256
    lock_sha256: SHA256
    implementation_sha256: SHA256
    environment_manifest_sha256: SHA256
    expires_at: AwareDatetime
    max_live_runs: int = Field(default=5, ge=1, le=5)
    max_copy_only_builds: Literal[1] = 1
    max_import_probes: Literal[1] = 1
    session_seconds: Literal[2700] = 2700
    container_seconds: Literal[150] = 150
    cleanup_seconds: Literal[30] = 30
    build_seconds: Literal[300] = 300
    concurrent: Literal[1] = 1
    cpu_cores: Literal[2] = 2
    ram_bytes: Literal[3221225472] = 3221225472
    pids: Literal[128] = 128
    network: Literal["none"] = "none"
    watchdog: Literal["DEV_TEST_BALANCED"] = "DEV_TEST_BALANCED"
    external_downloads: Literal[False] = False
    paid_api_cost: Literal[0] = 0
    source_modification: Literal[False] = False
    hardware_control: Literal[False] = False
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def validate_scope(self):
        project, source = Path(self.project_root), Path(self.source_root)
        if not project.is_absolute() or not source.is_absolute() or project == source:
            raise ValueError("RESEARCH_SESSION_ROOT_INVALID")
        if project.is_relative_to(source) or source.is_relative_to(project):
            raise ValueError("RESEARCH_SESSION_SOURCE_OVERLAP")
        if not 0 < (self.expires_at - self.created_at).total_seconds() <= 86400:
            raise ValueError("RESEARCH_REVIEW_EXPIRY_INVALID")
        return self


class ResearchRecoverySessionRequest(ResearchSessionRequest):
    """Independent renewal; the old 1/1 policy and its serialized Ledger stay intact."""

    recovery_contract: Literal["R2_RECOVERY_V1"] = "R2_RECOVERY_V1"
    parent_session_id: UUID
    parent_ledger: str
    parent_ledger_sha256: SHA256
    recovery_evidence_path: str
    recovery_evidence_sha256: SHA256
    agent_source_sha256: SHA256
    max_copy_only_builds: int = Field(default=3, ge=1, le=3)
    max_import_probes: int = Field(default=2, ge=1, le=2)
    session_seconds: Literal[3600] = 3600
    preparation_seconds: Literal[900] = 900
    export_bytes_per_second: Literal[2097152] = 2 * 1024**2
    sync_interval_bytes: Literal[16777216] = 16 * 1024**2
    release_synced_file_cache: Literal[True] = True
    audit_batch_window_seconds: Literal[1.0] = 1.0
    recover_accepted_audit_on_failure: Literal[True] = True

    @model_validator(mode="after")
    def independent_recovery(self):
        if self.parent_session_id == self.session_id:
            raise ValueError("RESEARCH_RECOVERY_MUST_BE_NEW_SESSION")
        for name in (self.parent_ledger, self.recovery_evidence_path):
            path = Path(name)
            if not path.is_absolute() or not path.is_relative_to(
                Path(self.project_root) / "artifacts"
            ):
                raise ValueError("RESEARCH_RECOVERY_EVIDENCE_PATH_INVALID")
        return self
