"""Read-only central projection of validated real-platform checkpoints.

No Docker query, recovery, dispatch, migration, ACK, provider poll or DB write.
Recorded state and present process liveness are deliberately separate.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from uuid import UUID

from adaptive_agent_harness.contracts.integration import IntegratedPlatformState
from adaptive_agent_harness.contracts.reporting import ReportAuditEvent
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.reporting import CentralReportCollector
from adaptive_agent_harness.orchestration.state_codec import restore_host, restore_reports


class IntegratedManagementView:
    def __init__(self, state: IntegratedPlatformState) -> None:
        self.state = IntegratedPlatformState.model_validate_json(state.model_dump_json())
        self.host = HostHarnessManager(state.configuration.capacity)
        restore_host(self.host, state.host, recovered=True)

        class ObservationClock:
            def now(self):
                return max(datetime.now(UTC), state.clock, state.reports.last_clock or state.clock)

        self.collector = CentralReportCollector(self.host, clock=ObservationClock())
        restore_reports(self.collector, state.reports, recovered=True)

    def list_harnesses(self) -> tuple[dict, ...]:
        return tuple(self.harness_status(r.context.harness_id) for r in self.state.registrations)

    def agent_registry(self) -> tuple[dict, ...]:
        agents = {}
        for record in self.state.registrations:
            identity = str(record.context.agent_id)
            agents.setdefault(
                identity, {"agent_id": identity, "source_versions": [], "harness_ids": []}
            )
            item = agents[identity]
            if record.context.source_sha256 not in item["source_versions"]:
                item["source_versions"].append(record.context.source_sha256)
            item["harness_ids"].append(str(record.context.harness_id))
        return tuple(agents.values())

    def harness_status(self, harness_id: UUID) -> dict:
        registration = next(
            (r for r in self.state.registrations if r.context.harness_id == harness_id), None
        )
        if registration is None:
            raise ValueError("HARNESS_NOT_REGISTERED")
        rows = [r for r in self.state.runs if r.execution.context.harness_id == harness_id]
        row = rows[-1] if rows else None
        queue = self.host.status(row.queue_request.request_id) if row else None
        runtime = next(
            (r for r in self.host.list() if row and r.run_id == row.execution.context.run_id), None
        )
        recorded = queue.state if queue else "UNKNOWN"
        current = "UNKNOWN" if runtime and runtime.state == "UNKNOWN" else recorded
        reports = [
            self.collector.snapshot(s.identity.source_id, record_changes=False)
            for s in self.state.reports.sources
            if s.identity.binding.harness_id == harness_id
            and row
            and s.identity.binding.run_id == row.execution.context.run_id
        ]
        latest = reports[-1] if reports else None
        return {
            "harness_id": str(harness_id),
            "agent_id": str(registration.context.agent_id),
            "host_id": str(self.state.management.host_id),
            "recorded_execution_state": recorded,
            "execution_state": str(current),
            "liveness": "UNKNOWN",
            "source_sha256": registration.context.source_sha256,
            "package_sha256": registration.context.package_sha256,
            "environment_readiness": registration.environment.readiness,
            "blockers": registration.blockers,
            "unknown_count": len(registration.specification.unknowns),
            "verification_level": "STATIC_VERIFIED",
            "run_id": str(row.execution.context.run_id) if row else None,
            "reserved_cpu_cores": queue.request.limits.cpu_cores
            if queue and queue.reservation_held
            else 0,
            "reserved_ram_bytes": queue.request.limits.ram_bytes
            if queue and queue.reservation_held
            else 0,
            "approval_consumed": row.approval_consumed if row else False,
            "receipt_sha256": row.receipt_sha256 if row else None,
            "benchmark_id": str(row.benchmark.benchmark_id) if row and row.benchmark else None,
            "benchmark_evidence": row.benchmark.execution_evidence
            if row and row.benchmark
            else "UNKNOWN",
            "recorded_freshness": latest.freshness if latest else "UNKNOWN",
            "reported_risk": latest.reported_risk if latest else "UNKNOWN",
            "reported_health": latest.reported_health if latest else "UNKNOWN",
            "current_risk": "UNKNOWN",
            "current_health": "UNKNOWN",
            "last_report_id": str(latest.latest_report_id)
            if latest and latest.latest_report_id
            else None,
            "last_report_at": latest.last_success_at.isoformat()
            if latest and latest.last_success_at
            else None,
            "execution_evidence": "RECEIPT_RECORDED" if row and row.receipt_sha256 else "STATIC",
        }

    def host_status(self) -> dict:
        rows = self.list_harnesses()
        resources = self.host.resource_snapshot()
        return {
            "host_id": str(self.state.management.host_id),
            "harness_count": len(rows),
            "recorded_state_counts": dict(Counter(r["recorded_execution_state"] for r in rows)),
            "current_state_counts": dict(Counter(r["execution_state"] for r in rows)),
            "reserved_cpu_cores": resources.reserved_cpu_cores,
            "reserved_ram_bytes": resources.reserved_ram_bytes,
            "pending_deliveries": sum(s.pending is not None for s in self.state.schedules),
            "resource_availability": "REVALIDATION_REQUIRED",
        }

    def recent_audit(
        self, *, limit: int = 100, harness_id: UUID | None = None
    ) -> tuple[ReportAuditEvent, ...]:
        if not 1 <= limit <= 512:
            raise ValueError("INVALID_AUDIT_QUERY_LIMIT")
        return tuple(
            e for e in self.state.reports.audit if harness_id is None or e.harness_id == harness_id
        )[-limit:]

    def runtime_status(self, run_id: UUID | None = None) -> list[dict]:
        rows = [
            r for r in self.state.runs if run_id is None or r.execution.context.run_id == run_id
        ]
        if run_id is not None and not rows:
            raise ValueError("RUNTIME_NOT_REGISTERED")
        return [
            {
                "run_id": str(r.execution.context.run_id),
                "harness_id": str(r.execution.context.harness_id),
                "agent_id": str(r.execution.context.agent_id),
                "host_id": str(self.state.management.host_id),
                "container_id": r.container_id,
                "image_id": r.image_id,
                "identity_sha256": r.recovery.identity.digest if r.recovery else None,
                "recorded_observation": r.recovery.observation.model_dump(mode="json")
                if r.recovery and r.recovery.observation
                else None,
                "journal": [e.model_dump(mode="json") for e in r.recovery.journal]
                if r.recovery
                else [],
                "reservation_held": self.host.status(r.queue_request.request_id).reservation_held,
                "current_liveness": "UNKNOWN",
                "automatic_restart": False,
            }
            for r in rows
        ]

    def recovery_status(self) -> dict:
        rows = self.runtime_status()
        return {
            "pending_run_ids": [r["run_id"] for r in rows if r["reservation_held"]],
            "current_runtime_observation": "NOT_QUERIED",
            "orphan_suspected_count": len(self.state.orphans),
            "new_execution": "RECONCILIATION_REQUIRED"
            if any(r["reservation_held"] for r in rows)
            else "SEPARATE_EXECUTION_APPROVAL_REQUIRED",
        }
