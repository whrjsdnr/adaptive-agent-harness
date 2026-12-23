"""Explicit personal DEV_TEST delegation over single-use simulation approvals.

The immutable policy and append-only SQLite chain survive restarts. A pending
attempt blocks a second dispatch. Managed Runtime authorities are not changed.
"""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from adaptive_agent_harness.contracts.base import Contract, content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.runtime.px4_simulation import simulation_requests


class SimulationDevelopmentPolicy(Contract):
    mode: Literal["PERSONAL_DEV_TEST"] = "PERSONAL_DEV_TEST"
    authority: Literal["EXPLICIT_USER_AUTONOMOUS_SIMULATION"]
    session_id: UUID = Field(default_factory=uuid4)
    project_root: str
    image_id: Literal["sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"] = (
        "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"
    )
    expires_at: AwareDatetime
    max_runs: int = Field(default=10, ge=1, le=10)
    max_seconds: Literal[5400] = 5400
    concurrent_simulations: Literal[1] = 1
    container_seconds: Literal[180] = 180
    cpu_cores: Literal[2] = 2
    ram_bytes: Literal[3221225472] = 3221225472
    pids: Literal[128] = 128
    network: Literal["none"] = "none"
    external_downloads: Literal[False] = False
    hardware_control: Literal[False] = False
    paid_api_cost: Literal[0] = 0

    @model_validator(mode="after")
    def bounded(self):
        if not 0 < (self.expires_at - self.created_at).total_seconds() <= self.max_seconds:
            raise ValueError("DEVELOPMENT_EXPIRY_INVALID")
        if not Path(self.project_root).is_absolute():
            raise ValueError("DEVELOPMENT_ROOT_INVALID")
        return self


class SimulationDevelopmentAuthority:
    """Reserve before dispatch; no grant reuse, implicit restart or budget reset."""

    def __init__(self, path: Path, policy: SimulationDevelopmentPolicy, *, create=False):
        self.path, self.policy = path, policy
        if create:
            with path.open("xb"):
                pass
            path.chmod(0o600)
        elif not path.is_file() or path.is_symlink():
            raise ValueError("DEVELOPMENT_LEDGER_REQUIRED")
        self.db = sqlite3.connect(path, timeout=0.1, isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        if create:
            self.db.execute(
                "CREATE TABLE events(seq INTEGER PRIMARY KEY,payload TEXT,previous TEXT,digest TEXT)"
            )
            self._append({"kind": "OPEN", "policy": policy.model_dump(mode="json")})
        self.snapshot()

    def close(self):
        self.db.close()

    def _append(self, event):
        row = self.db.execute("SELECT seq,digest FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prior = (row[0] + 1, row[1]) if row else (1, "0" * 64)
        raw = json.dumps(event, sort_keys=True, allow_nan=False)
        digest = hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest()
        self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (seq, raw, prior, digest))

    def snapshot(self):
        prior, events = "0" * 64, []
        for seq, raw, previous, digest in self.db.execute("SELECT * FROM events ORDER BY seq"):
            if (
                seq != len(events) + 1
                or previous != prior
                or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
            ):
                raise ValueError("DEVELOPMENT_AUDIT_INTEGRITY_FAILED")
            prior = digest
            events.append(json.loads(raw))
        if not events or events[0] != {
            "kind": "OPEN",
            "policy": self.policy.model_dump(mode="json"),
        }:
            raise ValueError("DEVELOPMENT_POLICY_CHANGED")
        starts = [e for e in events if e["kind"] == "RESERVE"]
        ends = [e for e in events if e["kind"] == "RESULT"]
        return {
            "used": len(starts),
            "pending": len(starts) != len(ends),
            "halted": any(e["kind"] == "HALT" for e in events),
            "completed": any(e["kind"] == "COMPLETE" for e in events),
            "events": events,
            "head": prior,
            "chain_verified": True,
        }

    def reserve(self, scope, *, rationale: str, now=None):
        now = now or datetime.now(UTC)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if (
                state["pending"]
                or state["halted"]
                or state["completed"]
                or state["used"] >= self.policy.max_runs
            ):
                raise ValueError("DEVELOPMENT_STOPPED_OR_EXHAUSTED")
            if now >= self.policy.expires_at or now < self.policy.created_at:
                raise ValueError("DEVELOPMENT_SESSION_EXPIRED")
            if (self.policy.expires_at - now).total_seconds() < scope.total_seconds:
                raise ValueError("DEVELOPMENT_TIME_INSUFFICIENT")
            if not rationale.strip():
                raise ValueError("DEVELOPMENT_CHANGE_RATIONALE_REQUIRED")
            if (
                scope.project_root != self.policy.project_root
                or scope.profile.local_runtime.image_id != self.policy.image_id
                or scope.profile.timeout_seconds > self.policy.container_seconds
                or scope.profile.ram_bytes != self.policy.ram_bytes
                or scope.profile.pids != self.policy.pids
                or scope.resource_policy is None
                or scope.resource_policy.container_cpu_cores != self.policy.cpu_cores
                or scope.external_network
                or scope.hardware_control
            ):
                raise ValueError("DEVELOPMENT_ATTEMPT_OUT_OF_SCOPE")
            review = content_hash(
                {
                    "policy": self.policy.model_dump(mode="json"),
                    "scope": scope.model_dump(mode="json"),
                    "rationale": rationale,
                }
            )
            request, cleanup = simulation_requests(scope)
            grants = {}
            for key, action, subject in (
                ("session_approval", "SESSION_OPEN", scope.model_dump(mode="json")),
                ("execute_approval", "EXECUTE_AGENT", request),
                ("cleanup_approval", "TERMINATE_AGENT", cleanup),
            ):
                grants[key] = IntegrationApproval(
                    action=action,
                    subject_sha256=content_hash(subject),
                    approved_by="EXPLICIT_USER_AUTONOMOUS_SIMULATION:"
                    + str(self.policy.session_id),
                    expires_at=self.policy.expires_at,
                    status="APPROVED",
                    review_sha256=review,
                )
            self._append(
                {
                    "kind": "RESERVE",
                    "run_id": str(scope.run_id),
                    "scope_sha256": content_hash(scope.model_dump(mode="json")),
                    "implementation_sha256": scope.implementation_sha256,
                    "rationale": rationale,
                    "at": now.isoformat(),
                    "grants": {k: v.model_dump(mode="json") for k, v in grants.items()},
                }
            )
            self.db.execute("COMMIT")
            return grants
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def settle(self, run_id, *, receipt_sha256, safety_failure=None):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            last = [e for e in state["events"] if e["kind"] == "RESERVE"][-1]
            if not state["pending"] or last["run_id"] != str(run_id):
                raise ValueError("DEVELOPMENT_RESULT_NOT_PENDING")
            self._append(
                {"kind": "RESULT", "run_id": str(run_id), "receipt_sha256": receipt_sha256}
            )
            if safety_failure:
                self._append({"kind": "HALT", "reason": safety_failure})
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def complete(self, receipt_sha256):
        """Close successfully; unused slots never become new execution authority."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if state["pending"] or state["halted"] or state["completed"]:
                raise ValueError("DEVELOPMENT_CANNOT_COMPLETE")
            results = [e for e in state["events"] if e["kind"] == "RESULT"]
            if not results or results[-1]["receipt_sha256"] != receipt_sha256:
                raise ValueError("DEVELOPMENT_COMPLETION_RECEIPT_MISMATCH")
            self._append({"kind": "COMPLETE", "receipt_sha256": receipt_sha256})
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
