"""Clock-honest read-only telemetry validation, with no runtime or simulator calls."""

import hashlib
import json
import math
import statistics

from adaptive_agent_harness.benchmark.ros2 import PROBES
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.px4 import (
    PX4TelemetryProfile,
    TelemetryReport,
    TelemetryResult,
    TelemetryRuntimeEvidence,
    TelemetryTopicMetrics,
)


def validate_telemetry(
    raw: bytes, profile: PX4TelemetryProfile, *, runtime: TelemetryRuntimeEvidence | None = None
) -> TelemetryResult:
    if len(raw) > 1024**2:
        raise ValueError("PX4_TELEMETRY_REPORT_TOO_LARGE")

    def pairs(rows):
        out = {}
        for k, v in rows:
            if k in out:
                raise ValueError("PX4_DUPLICATE_JSON_FIELD")
            out[k] = v
        return out

    report = TelemetryReport.model_validate(json.loads(raw, object_pairs_hook=pairs))
    digest = content_hash(profile.model_dump(mode="json"))
    if report.profile_sha256 != digest or report.workload_id != profile.workload_id:
        raise ValueError("PX4_TELEMETRY_BINDING_CHANGED")
    if report.finish_ns <= report.start_ns or len(report.events) > profile.max_events:
        raise ValueError("PX4_TELEMETRY_WINDOW_OR_LIMIT_INVALID")
    bindings = {t.topic: t for t in profile.topics}
    ids, by_topic = set(), {t: [] for t in bindings}
    for event in report.events:
        if event.publisher_sequence is not None:
            raise ValueError("PX4_SOURCE_SEQUENCE_NOT_DEFINED")
        if event.topic not in bindings or event.ros_type != bindings[event.topic].ros_type:
            raise ValueError("PX4_TOPIC_OR_TYPE_NOT_ALLOWED")
        if event.receive_id in ids:
            raise ValueError("PX4_RECEIVE_ID_REUSED")
        ids.add(event.receive_id)
        if not report.start_ns <= event.received_monotonic_ns <= report.finish_ns:
            raise ValueError("PX4_RECEIVE_CLOCK_OUTSIDE_WINDOW")
        rows = by_topic[event.topic]
        if rows and event.received_monotonic_ns < rows[-1].received_monotonic_ns:
            raise ValueError("PX4_RECEIVE_CLOCK_REGRESSED")
        rows.append(event)
    metrics = []
    for topic, rows in by_topic.items():
        seen, duplicate, regression, changes = set(), 0, 0, 0
        previous = None
        source_missing = None  # These four PX4 messages expose no publisher sequence.
        for event in rows:
            identity = (event.timestamp_us, event.payload_sha256)
            duplicate += int(identity in seen)
            seen.add(identity)
            if previous:
                regression += int(event.timestamp_us < previous.timestamp_us)
                changes += int(event.state_sha256 != previous.state_sha256)
            previous = event
        gaps = [
            (b.received_monotonic_ns - a.received_monotonic_ns) / 1e6
            for a, b in zip(rows, rows[1:], strict=False)
        ]
        valid = sum(e.valid for e in rows)
        metrics.append(
            TelemetryTopicMetrics(
                topic=topic,
                received=len(rows),
                valid=valid,
                invalid=len(rows) - valid,
                duplicates=duplicate,
                timestamp_regressions=regression,
                source_sequence_missing=source_missing,
                state_changes=changes,
                throughput_hz=len(rows) / ((report.finish_ns - report.start_ns) / 1e9),
                interarrival_p50_ms=statistics.median(gaps) if gaps else None,
                interarrival_p95_ms=sorted(gaps)[math.ceil(len(gaps) * 0.95) - 1] if gaps else None,
            )
        )
    error = report.failure
    if not error and any(m.received == 0 for m in metrics):
        error = "TOPIC_TIMEOUT"
    if not error and any(m.invalid or m.duplicates or m.timestamp_regressions for m in metrics):
        error = "TELEMETRY_INVALID_OR_REGRESSED"
    if not error and report.dropped_after_capture_limit:
        error = "CAPTURE_LIMIT_REACHED"
    # No message payload may attest its own runtime safety or grant a Live verdict.
    if report.evidence != EvidenceKind.SIMULATED:
        if set(report.resource_probes) != PROBES or not all(report.resource_probes.values()):
            error = error or "PX4_GUEST_POLICY_UNVERIFIED"
        error = error or "APPROVED_RUNTIME_ATTESTATION_REQUIRED"
        if report.evidence == EvidenceKind.MEASURED and runtime is not None:
            from adaptive_agent_harness.runtime.managed import implementation_hash

            runtime.approval.require(IntegrationAction.EXECUTE, content_hash(runtime.request))
            runtime.cleanup_approval.require(
                IntegrationAction.TERMINATE, content_hash(runtime.cleanup_request)
            )
            if (
                runtime.approval.review_sha256 is None
                or runtime.approval.review_sha256 != runtime.cleanup_approval.review_sha256
            ):
                raise ValueError("PX4_EXACT_LIVE_REVIEW_REQUIRED")
            request = runtime.request
            if (
                request.get("profile_sha256") != digest
                or request.get("image_reference") != profile.image_reference
                or request.get("implementation_sha256") != implementation_hash()
                or not request.get("source_sha256")
                or not request.get("run_id")
                or request.get("run_id") != runtime.cleanup_request.get("run_id")
                or request.get("output") != runtime.cleanup_request.get("output")
            ):
                raise ValueError("PX4_RUNTIME_REQUEST_BINDING_CHANGED")
            safe = (
                runtime.exit_code == 0
                and not runtime.timeout
                and not runtime.oom
                and runtime.policy_verified
                and runtime.children_reaped
                and runtime.container_removed
                and runtime.image_definitions_verified
                and profile.message_evidence == "IMAGE_DEFINITIONS_VERIFIED"
            )
            if not safe:
                error = "PX4_RUNTIME_SAFETY_UNVERIFIED"
            elif error == "APPROVED_RUNTIME_ATTESTATION_REQUIRED":
                error = None
    return TelemetryResult(
        evidence=report.evidence,
        report_sha256=hashlib.sha256(raw).hexdigest(),
        profile_sha256=digest,
        topics=tuple(metrics),
        discovery_seconds=report.discovery_seconds,
        kernel_memory_peak_charged_bytes=report.kernel_memory_peak_charged_bytes,
        status="BLOCKED"
        if error
        else ("MOCK_VALIDATED" if report.evidence == EvidenceKind.SIMULATED else "LIVE_VALIDATED"),
        error_code=error,
    )
