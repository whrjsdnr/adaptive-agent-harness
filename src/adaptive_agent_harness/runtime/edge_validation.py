"""Separate R1 operation counters over the existing append-only DEV_TEST ledger."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from adaptive_agent_harness.benchmark.paired import schedule
from adaptive_agent_harness.contracts.base import SHA256
from adaptive_agent_harness.runtime.simulation_development import SimulationDevelopmentPolicy
from adaptive_agent_harness.runtime.vision_standalone import (
    VisionStandaloneAuthority,
    require_grants,
)

COUNTERS = {"benchmark": 22, "harness": 5, "probe": 5, "scheduler": 5}


class EdgeValidationSessionPolicy(SimulationDevelopmentPolicy):
    authority: Literal["EXPLICIT_USER_PHASE17_R1_VALIDATION"] = (
        "EXPLICIT_USER_PHASE17_R1_VALIDATION"
    )
    image_id: Literal["sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"] = (
        "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"
    )
    max_runs: Literal[37] = 37
    max_seconds: Literal[28800] = 28800
    review_sha256: SHA256
    scope_sha256: SHA256


class EdgeValidationAuthority(VisionStandaloneAuthority):
    """No new execution framework: retain chain, settlement and stopped-session rules.

    Reservation is not a Docker dispatch. The host adapter must enforce the bound
    command, mounts, content approvals, resource/watchdog policy and durable Audit.
    """

    counters = COUNTERS
    requires_probe = True

    def __init__(
        self,
        path: Path,
        policy: EdgeValidationSessionPolicy,
        *,
        scope,
        grants,
        create=False,
        now=None,
    ):
        from adaptive_agent_harness.contracts.base import content_hash

        if content_hash(scope) != policy.scope_sha256:
            raise ValueError("EDGE_SCOPE_CHANGED")
        require_grants(scope, policy.review_sha256, grants, now=now)
        self.scope, self.grants = scope, grants
        super().__init__(path, policy, create=create)

    def reserve_operation(
        self, operation: str, *, revision_sha256: str, rationale: str, now=None
    ) -> str:
        from adaptive_agent_harness.contracts.base import content_hash

        now = now or datetime.now(UTC)
        if content_hash(self.scope) != self.policy.scope_sha256:
            raise ValueError("EDGE_SCOPE_CHANGED")
        require_grants(self.scope, self.policy.review_sha256, self.grants, now=now)
        if (
            operation not in self.counters
            or not re.fullmatch(r"[0-9a-f]{64}", revision_sha256)
            or not rationale.strip()
        ):
            raise ValueError("EDGE_OPERATION_INVALID")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if state["halted"] or state["completed"] or state["pending"]:
                raise ValueError("EDGE_SESSION_STOPPED_OR_PENDING")
            if not self.policy.created_at <= now < self.policy.expires_at:
                raise ValueError("EDGE_SESSION_EXPIRED")
            if (self.policy.expires_at - now).total_seconds() < self.policy.container_seconds:
                raise ValueError("EDGE_TIME_INSUFFICIENT")
            starts = [e for e in state["events"] if e["kind"] == "RESERVE"]
            phase_starts = [e for e in starts if e["phase"] == operation]
            if len(phase_starts) >= self.counters[operation] or len(starts) >= self.policy.max_runs:
                raise ValueError("EDGE_OPERATION_BUDGET_EXHAUSTED")
            if (
                operation != "probe"
                and self.requires_probe
                and not any(
                    e["kind"] == "RESULT"
                    and e.get("phase") == "probe"
                    and e.get("accepted") is True
                    and e.get("revision_sha256") == revision_sha256
                    for e in state["events"]
                )
            ):
                raise ValueError("EDGE_ACCEPTED_SAME_REVISION_ABI_REQUIRED")
            run_id = str(uuid4())
            event = {
                "kind": "RESERVE",
                "phase": operation,
                "run_id": run_id,
                "revision_sha256": revision_sha256,
                "rationale": rationale,
                "at": now.isoformat(),
                "scope_sha256": self.policy.scope_sha256,
            }
            if operation == "benchmark":
                arm, block, warmup = schedule(5)[len(phase_starts)]
                event.update(order=len(phase_starts), arm=arm, block=block, warmup=warmup)
            self._append(event)
            self.db.execute("COMMIT")
            return run_id
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def reserve_phase(self, *args, **kwargs):
        raise ValueError("EDGE_USE_SEPARATE_OPERATION_COUNTERS")

    def reserve_cwd_recovery(self, *args, **kwargs):
        raise ValueError("EDGE_LEGACY_RECOVERY_AUTHORITY_FORBIDDEN")

    def reserve(self, *args, **kwargs):
        raise ValueError("EDGE_LEGACY_RESERVATION_FORBIDDEN")

    def counts(self) -> dict[str, int]:
        starts = [e for e in self.snapshot()["events"] if e["kind"] == "RESERVE"]
        return {phase: sum(e["phase"] == phase for e in starts) for phase in self.counters}

    def complete(self, receipt_sha256):
        counts = self.counts()
        events = self.snapshot()["events"]
        if counts["benchmark"] != 22 or any(
            not counts[p] for p in ("probe", "harness", "scheduler")
        ):
            raise ValueError("EDGE_VALIDATION_GOALS_INCOMPLETE")
        results = [e for e in events if e["kind"] == "RESULT" and e.get("phase") == "benchmark"]
        if len(results) != 22 or any(e.get("accepted") is not True for e in results):
            raise ValueError("EDGE_BENCHMARK_FAILED_RUNS_RETAINED")
        if any(
            not any(
                e["kind"] == "RESULT" and e.get("phase") == phase and e.get("accepted") is True
                for e in events
            )
            for phase in ("probe", "harness", "scheduler")
        ):
            raise ValueError("EDGE_VALIDATION_ACCEPTED_RESULTS_REQUIRED")
        if not any(
            e["kind"] == "R1_AGGREGATE"
            and re.fullmatch(r"[0-9a-f]{64}", e.get("sha256", ""))
            and re.fullmatch(r"[0-9a-f]{64}", e.get("restore_sha256", ""))
            for e in events
        ):
            raise ValueError("EDGE_AGGREGATE_RESTORE_REQUIRED")
        super().complete(receipt_sha256)
