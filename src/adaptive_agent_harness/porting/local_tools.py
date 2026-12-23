"""Two concrete read-only local operations; no Shell, SDK, network or Agent code.

Resources are explicitly registered trusted host descriptors. Callers provide an
opaque reference, never an arbitrary file path or Python callback. Receipt-only
audit excludes file contents and credentials. Missing capabilities remain UNKNOWN.
"""

import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.bindings import (
    LocalToolCall,
    LocalToolReceipt,
    require_tool_approval,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.data.local import regular_file, validate_record


@dataclass(frozen=True)
class ArtifactResource:
    approved_root: Path
    relative_path: str
    sha256: str
    max_bytes: int


class LocalReadOnlyTools:
    def __init__(
        self,
        *,
        artifacts: dict[str, ArtifactResource] | None = None,
        service_status: dict[str, bool | None] | None = None,
        max_calls: int = 256,
    ) -> None:
        if not 1 <= max_calls <= 4096:
            raise ValueError("TOOL_AUDIT_BUDGET_INVALID")
        self.artifacts, self.services = dict(artifacts or {}), dict(service_status or {})
        if len(self.artifacts) + len(self.services) > 256:
            raise ValueError("TOOL_RESOURCE_BUDGET_EXCEEDED")
        self._receipts: dict[UUID, LocalToolReceipt] = {}
        self._max_calls = max_calls
        self._lock = Lock()

    def invoke(self, call: LocalToolCall, approval: IntegrationApproval) -> LocalToolReceipt:
        with self._lock:
            return self._invoke(call, approval)

    def _invoke(self, call: LocalToolCall, approval: IntegrationApproval) -> LocalToolReceipt:
        call = LocalToolCall.model_validate_json(call.model_dump_json())
        require_tool_approval(call, approval)
        previous = self._receipts.get(call.call_id)
        if previous:
            if previous.call_sha256 != call.digest:
                raise ValueError("TOOL_CALL_ID_REUSED")
            return previous
        if len(self._receipts) >= self._max_calls:
            raise ValueError("TOOL_AUDIT_CAPACITY")
        fields = dict(
            call_id=call.call_id,
            call_sha256=call.digest,
            operation=call.operation,
            approval_id=approval.approval_id,
            approval_sha256=content_hash(approval.model_dump(mode="json")),
        )
        deadline = time.monotonic() + call.timeout_seconds
        try:
            if call.operation == "SERVICE_HEALTH":
                value = self.services.get(call.resource_reference)
                receipt = LocalToolReceipt(
                    **fields,
                    status="UNKNOWN",
                    health="UNKNOWN",
                    declared_available=value,
                )
            else:
                resource = self.artifacts.get(call.resource_reference)
                if resource is None or call.connection.artifact_sha256.value != resource.sha256:
                    raise ValueError("ARTIFACT_RESOURCE_UNKNOWN")
                if not 1 <= resource.max_bytes <= 512 * 1024**2:
                    raise ValueError("ARTIFACT_BUDGET_INVALID")
                digest, size = hashlib.sha256(), 0
                with regular_file(resource.approved_root, resource.relative_path) as stream:
                    if os.fstat(stream.fileno()).st_nlink != 1:
                        raise ValueError("ARTIFACT_HARDLINK_REJECTED")
                    while chunk := stream.read(min(65536, resource.max_bytes - size + 1)):
                        size += len(chunk)
                        if size > resource.max_bytes:
                            raise ValueError("ARTIFACT_SIZE_LIMIT")
                        if time.monotonic() >= deadline:
                            raise TimeoutError
                        digest.update(chunk)
                if digest.hexdigest() != resource.sha256:
                    raise ValueError("ARTIFACT_HASH_CHANGED")
                receipt = LocalToolReceipt(
                    **fields, status="OK", artifact_sha256=digest.hexdigest(), artifact_bytes=size
                )
        except TimeoutError:
            receipt = LocalToolReceipt(**fields, status="TIMEOUT", error_code="TOOL_TIMEOUT")
        except (OSError, ValueError):
            receipt = LocalToolReceipt(
                **fields, status="ERROR", error_code="LOCAL_TOOL_READ_REJECTED"
            )
        if receipt.status == "OK":
            payload = (
                {
                    "artifact_sha256": receipt.artifact_sha256,
                    "artifact_bytes": receipt.artifact_bytes,
                }
                if call.operation == "ARTIFACT_METADATA"
                else {"health": receipt.health}
            )
            try:
                validate_record(payload, call.output_schema, csv_input=False)
            except ValueError:
                receipt = LocalToolReceipt(
                    **fields, status="ERROR", error_code="TOOL_SCHEMA_MISMATCH"
                )
        self._receipts[call.call_id] = receipt
        return receipt

    def audit(self) -> tuple[LocalToolReceipt, ...]:
        return tuple(self._receipts.values())
