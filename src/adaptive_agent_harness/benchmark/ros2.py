"""Strict topic evidence validation and descriptive metrics, never a runtime."""

import hashlib
import math
import statistics

from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.ros2 import (
    ROS2GuestReport,
    ROS2RuntimeProfile,
    ROS2TopicMetrics,
)

PROBES = frozenset(
    {
        "nonroot",
        "no_capabilities",
        "no_new_privileges",
        "cpu_affinity",
        "cpu_quota",
        "memory_max",
        "swap_max",
        "pids_max",
        "readonly_root",
        "readonly_agent",
        "network_interfaces",
        "network_denied",
        "work_tmpfs",
        "work_size",
        "rmw",
    }
)


def validate_topic_report(
    raw: bytes, profile: ROS2RuntimeProfile, *, evidence: EvidenceKind = EvidenceKind.UNVERIFIED
) -> ROS2TopicMetrics:
    if len(raw) > 131072:
        raise ValueError("ROS2_REPORT_SIZE_LIMIT")
    # Reject duplicate JSON keys, rather than accepting whichever value was last.
    import json

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("ROS2_DUPLICATE_JSON_FIELD")
            result[key] = value
        return result

    report = ROS2GuestReport.model_validate(json.loads(raw, object_pairs_hook=pairs))
    profile_hash = content_hash(profile.model_dump(mode="json"))
    if report.profile_sha256 != profile_hash or report.workload_id != profile.workload_id:
        raise ValueError("ROS2_INPUT_IDENTITY_MISMATCH")
    if (
        not report.observed_udp_local_ports
        or tuple(sorted(set(report.observed_udp_local_ports))) != report.observed_udp_local_ports
        or any(not 0 < port <= 65535 for port in report.observed_udp_local_ports)
    ):
        raise ValueError("ROS2_UDP_SOCKET_EVIDENCE_INVALID")
    if report.publisher_pid == report.subscriber_pid:
        raise ValueError("ROS2_SEPARATE_PROCESSES_REQUIRED")
    if set(report.probe) != PROBES or not all(report.probe.values()):
        raise ValueError("ROS2_GUEST_POLICY_UNVERIFIED")
    if not report.graceful_shutdown or not report.children_reaped:
        raise ValueError("ROS2_CHILD_CLEANUP_UNVERIFIED")
    if report.published != profile.messages or report.invalid_messages:
        raise ValueError("ROS2_PUBLICATION_OR_MESSAGE_SCHEMA_INVALID")
    if (
        report.finished_ns <= report.started_ns
        or abs((report.finished_ns - report.started_ns) / 1e9 - report.elapsed_seconds) > 1e-6
    ):
        raise ValueError("ROS2_RUN_CLOCK_INVALID")
    seen, duplicates, reordered, high = set(), 0, 0, -1
    latencies = []
    first_sent = last_received = None
    timestamp_by_sequence = {}
    for event in report.events:
        seq = event.sequence
        if seq >= profile.messages or event.message_id != f"{profile.workload_id.hex}:{seq}":
            raise ValueError("ROS2_MESSAGE_ID_MISMATCH")
        if not report.started_ns <= event.sent_ns <= event.received_ns <= report.finished_ns:
            raise ValueError("ROS2_CLOCK_ORDER_INVALID")
        if seq in timestamp_by_sequence and timestamp_by_sequence[seq] != event.sent_ns:
            raise ValueError("ROS2_DUPLICATE_PAYLOAD_CHANGED")
        timestamp_by_sequence[seq] = event.sent_ns
        if seq in seen:
            duplicates += 1
        else:
            if seq < high:
                reordered += 1
            high = max(high, seq)
            seen.add(seq)
            latencies.append((event.received_ns - event.sent_ns) / 1e6)
        first_sent = event.sent_ns if first_sent is None else min(first_sent, event.sent_ns)
        last_received = (
            event.received_ns if last_received is None else max(last_received, event.received_ns)
        )
    lost = profile.messages - len(seen)
    sorted_latency = sorted(latencies)
    duration = (last_received - first_sent) / 1e9 if first_sent is not None else None
    return ROS2TopicMetrics(
        evidence=evidence,
        published=report.published,
        unique_received=len(seen),
        lost=lost,
        duplicates=duplicates,
        reordered=reordered,
        loss_ratio=lost / profile.messages,
        throughput_messages_per_second=len(seen) / duration if duration and duration > 0 else None,
        latency_mean_ms=statistics.mean(latencies) if latencies else None,
        latency_p50_ms=statistics.median(latencies) if latencies else None,
        latency_p95_ms=sorted_latency[math.ceil(len(sorted_latency) * 0.95) - 1]
        if latencies
        else None,
        discovery_seconds=report.discovery_seconds,
        startup_seconds=max(report.publisher_startup_seconds, report.subscriber_startup_seconds),
        cpu_seconds=report.cpu_seconds,
        sampled_tree_rss_swap_bytes=report.sampled_tree_rss_swap_bytes,
        kernel_memory_peak_charged_bytes=report.cgroup_memory_peak_charged_bytes,
        topic_pass=not (lost or duplicates or reordered) and report.health_received,
        report_sha256=hashlib.sha256(raw).hexdigest(),
        profile_sha256=profile_hash,
    )
