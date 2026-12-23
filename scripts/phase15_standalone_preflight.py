"""Preflight evidence serialization only; no grants or runtime dispatch on import."""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildHostSample
from adaptive_agent_harness.storage.baseline import publish_private_json


class PreflightEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["MATCHED"] = "MATCHED"
    stage: Literal["PREFLIGHT_NOT_RUNTIME"] = "PREFLIGHT_NOT_RUNTIME"
    host_sample: BuildHostSample
    details: dict[str, JsonValue]


class PreflightEvidenceError(Exception):
    """Preserve auxiliary evidence failure without claiming a runtime failure."""


def publish_preflight(path: Path, sample: BuildHostSample, details: dict[str, Any]) -> Path:
    try:
        sample = BuildHostSample.model_validate(sample)
        payload = PreflightEvidence(
            host_sample=sample,
            details=TypeAdapter(dict[str, Any]).dump_python(details, mode="json", warnings="error"),
        ).model_dump(mode="json")
        # Revalidate the exact JSON-compatible boundary before atomic publication.
        PreflightEvidence.model_validate(payload)
        return publish_private_json(path, payload)
    except Exception as error:
        raise PreflightEvidenceError("PREFLIGHT_EVIDENCE_FAILED_BEFORE_RUNTIME") from error
