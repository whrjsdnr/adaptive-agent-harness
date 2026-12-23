"""Research-specific delegation over the existing append-only development Ledger.

No PX4 scope is fabricated. Construction never grants authority from REQUESTED
data: activation requires the exact review and four normal IntegrationApprovals.
This authority does not itself call Docker or attest to an adapter's result.
"""

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, Field

from adaptive_agent_harness.contracts.base import SHA256, Contract, content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.research_session import (
    ResearchRecoverySessionRequest,
    ResearchSessionRequest,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.simulation_development import SimulationDevelopmentAuthority


class ActiveResearchPolicy(Contract):
    scope: ResearchSessionRequest | ResearchRecoverySessionRequest
    review_sha256: SHA256
    activated_at: AwareDatetime
    deadline: AwareDatetime
    approval_ids: tuple[str, ...]
    recovery_invariants_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    audit_durability: DevTestAuditDurabilityPolicy | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    critical_session_receipts: tuple[dict, ...] = Field(default=(), exclude_if=lambda v: not v)
    kind: Literal["RESEARCH_DEV_TEST"] = "RESEARCH_DEV_TEST"


def activate_research_session(
    review_path: Path, review_sha256: str, approvals, ledger: Path, *, critical_audit=None
):
    if ledger.absolute() != review_path.absolute().parent / "authority.sqlite":
        raise ValueError("RESEARCH_LEDGER_OUTPUT_SCOPE_INVALID")
    raw = review_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != review_sha256:
        raise ValueError("RESEARCH_EXACT_REVIEW_REQUIRED")
    review = json.loads(raw)
    request_type = (
        ResearchRecoverySessionRequest
        if review["policy"].get("recovery_contract")
        else ResearchSessionRequest
    )
    scope = request_type.model_validate(review["policy"])
    now = datetime.now(UTC)
    if scope.implementation_sha256 != implementation_hash() or now >= scope.expires_at:
        raise ValueError("RESEARCH_IMPLEMENTATION_CHANGED_OR_EXPIRED")
    actions = {"SESSION_OPEN", "BUILD_IMAGE", "EXECUTE_AGENT", "TERMINATE_AGENT"}
    approvals = tuple(IntegrationApproval.model_validate(a) for a in approvals)
    if len(approvals) != 4 or {a.action.value for a in approvals} != actions:
        raise ValueError("RESEARCH_FOUR_FRESH_APPROVALS_REQUIRED")
    if len({a.approval_id for a in approvals}) != 4:
        raise ValueError("RESEARCH_APPROVAL_IDS_MUST_BE_DISTINCT")
    for approval in approvals:
        approval.require(approval.action, content_hash(review), now=now)
        if approval.review_sha256 != review_sha256:
            raise ValueError("RESEARCH_EXACT_REVIEW_REQUIRED")
    for name, digest in review.get("policy_files_sha256", {}).items():
        file = Path(name)
        if (
            not file.is_absolute()
            or not file.is_relative_to(Path(scope.project_root))
            or file.is_symlink()
            or hashlib.sha256(file.read_bytes()).hexdigest() != digest
        ):
            raise ValueError("RESEARCH_POLICY_FILE_CHANGED")
    if isinstance(scope, ResearchRecoverySessionRequest):
        verify_recovery_parent(scope)
    durability = review.get("audit_durability_policy")
    receipts = []
    if durability is not None:
        if not isinstance(scope, ResearchRecoverySessionRequest):
            raise ValueError("RESEARCH_DURABILITY_REQUIRES_RECOVERY_SCOPE")
        durability = DevTestAuditDurabilityPolicy.model_validate(durability)
        binding = {
            "session_id": str(scope.session_id),
            "review_sha256": review_sha256,
            "policy_sha256": content_hash(scope.model_dump(mode="json")),
            "approval_ids": [str(a.approval_id) for a in approvals],
        }
        for action in ("AUTHORITY_CHANGE", "SESSION_OPEN"):
            receipts.append(_critical_ack(critical_audit, durability, action, binding))
    deadline = min(
        scope.expires_at,
        now + timedelta(seconds=scope.session_seconds),
        *(a.expires_at for a in approvals),
    )
    if datetime.now(UTC) >= deadline:
        raise ValueError("RESEARCH_APPROVAL_EXPIRED_DURING_CRITICAL_AUDIT")
    policy = ActiveResearchPolicy(
        scope=scope,
        review_sha256=review_sha256,
        activated_at=now,
        deadline=deadline,
        approval_ids=tuple(str(a.approval_id) for a in approvals),
        audit_durability=durability,
        critical_session_receipts=tuple(receipts),
        recovery_invariants_sha256=recovery_invariants_hash()
        if isinstance(scope, ResearchRecoverySessionRequest)
        else None,
    )
    return ResearchDevelopmentAuthority(ledger, policy, create=True, critical_audit=critical_audit)


def _critical_ack(callback, policy, action, payload):
    from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit

    writer = getattr(callback, "__self__", None)
    if (
        not isinstance(writer, QueuedBuildAudit)
        or getattr(callback, "__name__", None) != "critical"
        or writer.durability_policy is None
        or writer.durability_policy.model_dump(exclude={"created_at", "schema_version"})
        != policy.model_dump(exclude={"created_at", "schema_version"})
    ):
        raise ValueError("RESEARCH_CRITICAL_AUDIT_WRITER_REQUIRED")
    ack = callback(action, payload)
    if (
        ack.get("action") != action
        or ack.get("durable") is not True
        or ack.get("deadline_met") is not True
        or ack["committed_monotonic"] >= ack["deadline_monotonic"]
    ):
        raise ValueError("RESEARCH_CRITICAL_ACK_INVALID")
    return ack


def recovery_invariants_hash() -> str:
    """Only Research CLI wrapper/schema helpers may change under this delegation.

    Authority, Audit, Managed, resource, Docker and packaging checks stay pinned.
    Changed Harness materials additionally require new per-attempt fingerprints.
    """
    root = Path(__file__).parents[1]
    mutable = {"runtime/research_entrypoint.py", "porting/research_runtime.py"}
    return hashlib.sha256(
        b"".join(
            str(p.relative_to(root)).encode() + b"\0" + p.read_bytes()
            for p in sorted(root.rglob("*.py"))
            if str(p.relative_to(root)) not in mutable
        )
    ).hexdigest()


def verify_recovery_parent(scope: ResearchRecoverySessionRequest) -> dict:
    """Verify the halted parent and separate recovery evidence with read-only I/O."""
    path = Path(scope.parent_ledger)
    for file, digest in (
        (path, scope.parent_ledger_sha256),
        (Path(scope.recovery_evidence_path), scope.recovery_evidence_sha256),
    ):
        if file.is_symlink() or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            raise ValueError("RESEARCH_RECOVERY_PARENT_OR_EVIDENCE_CHANGED")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)
    try:
        previous, events = "0" * 64, []
        for seq, raw, prior, digest in db.execute("SELECT * FROM events ORDER BY seq"):
            if (
                seq != len(events) + 1
                or prior != previous
                or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
            ):
                raise ValueError("RESEARCH_RECOVERY_PARENT_CHAIN_INVALID")
            events.append(json.loads(raw))
            previous = digest
        if (
            not events
            or events[0]["policy"]["scope"]["session_id"] != str(scope.parent_session_id)
            or not any(e["kind"] == "HALT" for e in events)
        ):
            raise ValueError("RESEARCH_RECOVERY_PARENT_NOT_HALTED")
        return {"events": len(events), "tail": previous, "halted": True, "read_only": True}
    finally:
        db.close()


class ResearchDevelopmentAuthority(SimulationDevelopmentAuthority):
    """Reuse durable chain/restart/complete mechanics; override simulation dispatch."""

    def __init__(self, path, policy, *, create=False, critical_audit=None):
        self.critical_audit = critical_audit
        super().__init__(path, policy, create=create)

    def complete(self, receipt_sha256):
        if self.policy.audit_durability is not None:
            raise ValueError("RESEARCH_FINAL_DURABILITY_BARRIER_REQUIRED")
        return super().complete(receipt_sha256)

    def complete_with_durability(self, audit_path: Path, writer: dict, receipt_path: Path):
        """No accepted completion until the physical Ledger/Receipt restoration passes."""
        from adaptive_agent_harness.porting.runtime_build_session import verify_durability_barrier

        if self.policy.audit_durability is None:
            raise ValueError("RESEARCH_DURABILITY_SCOPE_REQUIRED")
        root = Path(self.policy.scope.project_root) / "artifacts"
        for file in (audit_path, receipt_path):
            if not file.is_absolute() or not file.is_relative_to(root) or file.resolve() != file:
                raise ValueError("RESEARCH_DURABILITY_OUTPUT_SCOPE_INVALID")
        digest = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
        super().complete(digest)
        try:
            return verify_durability_barrier(audit_path, writer, receipt_path, self.path)
        except BaseException:
            # Preserve COMPLETE/RESULT history; append failure, never rewrite it.
            self._append({"kind": "HALT", "reason": "FINAL_DURABILITY_BARRIER_FAILED"})
            raise

    def reserve(
        self, phase: str, *, rationale: str, image_id=None, now=None, execution_revision=None
    ):
        now = now or datetime.now(UTC)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if state["pending"] or state["halted"] or state["completed"]:
                raise ValueError("RESEARCH_SESSION_STOPPED_OR_PENDING")
            scope = self.policy.scope
            if now < self.policy.activated_at or now >= self.policy.deadline:
                raise ValueError("RESEARCH_SESSION_EXPIRED")
            current_implementation = implementation_hash()
            if isinstance(scope, ResearchRecoverySessionRequest):
                if self.policy.recovery_invariants_sha256 != recovery_invariants_hash():
                    raise ValueError("RESEARCH_RECOVERY_SAFETY_IMPLEMENTATION_CHANGED")
                if (
                    current_implementation != scope.implementation_sha256
                    or execution_revision is not None
                ):
                    fields = {
                        "implementation_sha256",
                        "package_sha256",
                        "environment_manifest_sha256",
                        "context_inventory_sha256",
                        "commands_sha256",
                        "regression_evidence_sha256",
                        "agent_source_sha256",
                        "lock_sha256",
                    }
                    if (
                        not isinstance(execution_revision, dict)
                        or set(execution_revision) != fields
                        or any(
                            not isinstance(v, str) or re.fullmatch(r"[a-f0-9]{64}", v) is None
                            for v in execution_revision.values()
                        )
                        or execution_revision["implementation_sha256"] != current_implementation
                        or execution_revision["agent_source_sha256"] != scope.agent_source_sha256
                        or execution_revision["lock_sha256"] != scope.lock_sha256
                    ):
                        raise ValueError("RESEARCH_REVIEWED_REVISION_EVIDENCE_REQUIRED")
            elif scope.implementation_sha256 != current_implementation:
                raise ValueError("RESEARCH_IMPLEMENTATION_CHANGED")
            if phase not in {"BUILD", "PROBE", "AGENT"} or not rationale.strip():
                raise ValueError("RESEARCH_PHASE_OR_RATIONALE_INVALID")
            budget = {
                "BUILD": scope.max_copy_only_builds,
                "PROBE": scope.max_import_probes,
                "AGENT": scope.max_live_runs,
            }[phase]
            starts = [e for e in state["events"] if e["kind"] == "RESERVE"]
            results = [e for e in state["events"] if e["kind"] == "RESULT"]
            if sum(e["phase"] == phase for e in starts) >= budget:
                raise ValueError("RESEARCH_PHASE_BUDGET_EXHAUSTED")
            prior_attempts = [e for e in starts if e["phase"] == phase]
            if (
                isinstance(scope, ResearchRecoverySessionRequest)
                and prior_attempts
                and rationale == prior_attempts[-1]["rationale"]
            ):
                raise ValueError("RESEARCH_NEW_FAILURE_ANALYSIS_REQUIRED")
            seconds = scope.build_seconds if phase == "BUILD" else scope.container_seconds
            if phase == "BUILD" and isinstance(scope, ResearchRecoverySessionRequest):
                seconds += scope.preparation_seconds
            if (self.policy.deadline - now).total_seconds() < seconds + scope.cleanup_seconds:
                raise ValueError("RESEARCH_SESSION_TIME_INSUFFICIENT")
            if phase == "BUILD":
                recovery = isinstance(scope, ResearchRecoverySessionRequest)
                if (starts and not recovery) or image_id is not None:
                    raise ValueError("RESEARCH_BUILD_ORDER_INVALID")
                if recovery and starts and rationale == starts[-1]["rationale"]:
                    raise ValueError("RESEARCH_NEW_FAILURE_ANALYSIS_REQUIRED")
            else:
                predecessor = "BUILD" if phase == "PROBE" else "PROBE"
                qualified = [e for e in results if e.get("phase") == predecessor]
                if (
                    not image_id
                    or not qualified
                    or not qualified[-1].get("verified")
                    or qualified[-1].get("image_id") != image_id
                ):
                    raise ValueError("RESEARCH_IMAGE_NOT_QUALIFIED")
                if phase == "AGENT":
                    builds = [e for e in results if e.get("phase") == "BUILD"]
                    if (
                        not builds
                        or not builds[-1].get("verified")
                        or builds[-1].get("image_id") != image_id
                        or results.index(builds[-1]) > results.index(qualified[-1])
                    ):
                        raise ValueError("RESEARCH_PROBE_PREDATES_CURRENT_BUILD")
            run_id = str(uuid4())
            subject = {
                "run_id": run_id,
                "phase": phase,
                "image_id": image_id,
                "policy": self.policy.model_dump(mode="json"),
                "rationale": rationale,
                **(
                    {
                        "implementation_sha256": current_implementation,
                        "execution_revision": execution_revision,
                    }
                    if isinstance(scope, ResearchRecoverySessionRequest)
                    else {}
                ),
            }
            action = "BUILD_IMAGE" if phase == "BUILD" else "EXECUTE_AGENT"
            if self.policy.audit_durability is not None:
                # Cleanup intent is durable BEFORE launch, so emergency cleanup
                # never has to wait for a stalled writer during resource pressure.
                binding = {
                    "run_id": run_id,
                    "phase": phase,
                    "intent": True,
                    "subject_sha256": content_hash(subject),
                    "cleanup_seconds": scope.cleanup_seconds,
                }
                receipts = [
                    _critical_ack(
                        self.critical_audit,
                        self.policy.audit_durability,
                        "TERMINATE_AGENT",
                        binding,
                    )
                ]
                if execution_revision:
                    receipts.append(
                        _critical_ack(
                            self.critical_audit,
                            self.policy.audit_durability,
                            "POLICY_CHANGE",
                            binding,
                        )
                    )
                receipts.append(
                    _critical_ack(
                        self.critical_audit, self.policy.audit_durability, action, binding
                    )
                )
                subject["critical_receipts"] = receipts
            grants = tuple(
                IntegrationApproval(
                    action=value,
                    subject_sha256=content_hash(subject),
                    approved_by="EXPLICIT_RESEARCH_DEV_TEST:" + str(scope.session_id),
                    expires_at=self.policy.deadline,
                    status="APPROVED",
                    review_sha256=self.policy.review_sha256,
                )
                for value in (action, "TERMINATE_AGENT")
            )
            self._append(
                {
                    "kind": "RESERVE",
                    **subject,
                    "grants": [a.model_dump(mode="json") for a in grants],
                    "at": now.isoformat(),
                }
            )
            self.db.execute("COMMIT")
            return run_id, grants
        except BaseException as error:
            self.db.execute("ROLLBACK")
            if "AUDIT_CRITICAL" in str(error) or "RESEARCH_CRITICAL" in str(error):
                self._append({"kind": "HALT", "reason": "CRITICAL_AUDIT_GATE_FAILED"})
            raise

    def settle(
        self,
        run_id,
        *,
        receipt_sha256,
        verified=False,
        image_id=None,
        safety_failure=None,
        retry_evidence=None,
    ):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            starts = [e for e in state["events"] if e["kind"] == "RESERVE"]
            if not starts or not state["pending"] or starts[-1]["run_id"] != str(run_id):
                raise ValueError("RESEARCH_RESULT_NOT_PENDING")
            last = starts[-1]
            if not re.fullmatch(r"[a-f0-9]{64}", receipt_sha256):
                raise ValueError("RESEARCH_RECEIPT_HASH_INVALID")
            if verified and (not image_id or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)):
                raise ValueError("RESEARCH_VERIFIED_IMAGE_REQUIRED")
            if last["phase"] != "BUILD" and image_id != last["image_id"]:
                raise ValueError("RESEARCH_RESULT_IMAGE_CHANGED")
            retry_allowed = bool(
                isinstance(self.policy.scope, ResearchRecoverySessionRequest)
                and not safety_failure
                and not verified
                and isinstance(retry_evidence, dict)
                and retry_evidence.get("reason")
                in {"PYTHON_IMPORT", "CLI", "SCHEMA", "LOCAL_EXPORT_IO"}
                and all(
                    retry_evidence.get(k) is True
                    for k in ("cleanup_verified", "audit_complete", "integrity_verified")
                )
                and re.fullmatch(r"[a-f0-9]{64}", retry_evidence.get("evidence_sha256", ""))
            )
            self._append(
                {
                    "kind": "RESULT",
                    "phase": last["phase"],
                    "run_id": str(run_id),
                    "receipt_sha256": receipt_sha256,
                    "verified": bool(verified),
                    "image_id": image_id,
                    **({"retry_evidence": retry_evidence} if retry_allowed else {}),
                }
            )
            if safety_failure or (
                last["phase"] in {"BUILD", "PROBE"} and not verified and not retry_allowed
            ):
                self._append(
                    {"kind": "HALT", "reason": safety_failure or "RESEARCH_QUALIFICATION_FAILED"}
                )
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
