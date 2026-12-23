"""Collect local Agent processing metrics without inventing source latency/loss."""

import json
import statistics
from uuid import UUID

from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.incubation import Metric
from adaptive_agent_harness.contracts.runtime import BaselineResult
from adaptive_agent_harness.contracts.simulation_incubation import (
    AgentCollection,
    AgentProcessingEvent,
    SimulationAgentContract,
)
from adaptive_agent_harness.data.local import validate_record


def collect_agent_processing(
    contract: SimulationAgentContract,
    run_id: UUID,
    input_ids: tuple[int, ...],
    events: tuple[AgentProcessingEvent, ...],
    *,
    execution: BaselineResult | None = None,
    complete_local_input_capture: bool = False,
) -> AgentCollection:
    """Only an existing complete measured Runner result can label this MEASURED.

    Queue loss is local captured-input to output loss, not PX4/DDS publisher loss.
    Same-process event intervals are processing latency, not absolute ROS latency.
    """
    contract = SimulationAgentContract.model_validate_json(contract.model_dump_json())
    if len(input_ids) > 10000 or len(events) > 10000 or len(set(input_ids)) != len(input_ids):
        raise ValueError("AGENT_CAPTURE_LIMIT_OR_DUPLICATE_INPUT")
    if any(type(i) is not int or i <= 0 for i in input_ids):
        raise ValueError("AGENT_INPUT_ID_INVALID")
    ids = set(input_ids)
    processed = set()
    normalized = []
    durations = []
    output_bytes = 0
    for raw in events:
        event = AgentProcessingEvent.model_validate_json(raw.model_dump_json())
        if event.receive_id not in ids or event.receive_id in processed:
            raise ValueError("AGENT_RESULT_ID_UNKNOWN_OR_DUPLICATED")
        if event.topic not in contract.input_topics:
            raise ValueError("AGENT_RESULT_TOPIC_NOT_BOUND")
        output = validate_record(event.output, contract.output_schema, csv_input=False)
        record_bytes = len(json.dumps(output, allow_nan=False).encode())
        output_bytes += record_bytes
        if record_bytes > 65536 or output_bytes > 1024**2:
            raise ValueError("AGENT_OUTPUT_CAPTURE_LIMIT")
        processed.add(event.receive_id)
        normalized.append({"receive_id": event.receive_id, "output": output})
        durations.append((event.finished_monotonic_ns - event.started_monotonic_ns) / 1e6)
    evidence = EvidenceKind.SIMULATED
    outcome = "NOT_EXECUTED"
    runtime_metrics = {}
    if execution is not None:
        execution = BaselineResult.model_validate_json(execution.model_dump_json())
        if (
            execution.runtime.run_id != run_id
            or execution.benchmark.execution_evidence != EvidenceKind.MEASURED
            or not execution.runtime.execution_started
            or execution.runtime.exit_code.evidence != EvidenceKind.MEASURED
            or execution.runtime.exit_code.value is None
            or execution.runtime.oom_killed.value is not False
            or not execution.runtime.cleanup_verified
            or execution.runtime.cleanup_errors
            or not execution.runtime.logs_collected
            or execution.runtime.logs_truncated
            or execution.runtime.limits_verified.value is not True
            or execution.runtime.limits_verified.evidence != EvidenceKind.MEASURED
            or execution.benchmark.conditions.simulation_fingerprints.get("agent_contract")
            != content_hash(contract.model_dump(mode="json"))
        ):
            raise ValueError("AGENT_MEASURED_EXECUTION_UNVERIFIED")
        evidence = EvidenceKind.MEASURED
        outcome = (
            "TIMED_OUT"
            if execution.runtime.timed_out
            else "FAILED"
            if execution.runtime.exit_code.value != 0
            or execution.benchmark.functional_validation.status == "FAIL"
            else "SUCCEEDED"
            if execution.benchmark.functional_validation.status == "PASS"
            else "QUALITY_UNKNOWN"
        )
        runtime_metrics = {m.name: m for m in execution.benchmark.metrics}
    elapsed = (
        (max(e.finished_monotonic_ns for e in events) - min(e.started_monotonic_ns for e in events))
        / 1e9
        if events
        else 0
    )
    values = (
        ("processing_latency", statistics.median(durations) if durations else None, "ms"),
        ("throughput", len(events) / elapsed if elapsed > 0 else None, "records/s"),
        ("success_rate", len(processed) / len(ids) if ids else None, "fraction"),
        (
            "queue_loss",
            float(len(ids) - len(processed)) if complete_local_input_capture else None,
            "records",
        ),
        ("absolute_latency", None, "ms"),
        ("publisher_loss_rate", None, "fraction"),
        (
            "timeout_count",
            float(execution.runtime.timed_out) if execution is not None else None,
            "count",
        ),
    )
    metrics = [
        Metric(
            name=name,
            value=value,
            unit=unit,
            run_id=run_id,
            evidence=evidence if value is not None else EvidenceKind.UNVERIFIED,
            source="Agent captured processing trace v1",
        )
        for name, value, unit in values
    ]
    for name, unit in (("cpu_seconds", "s"), ("memory_peak", "bytes")):
        existing = runtime_metrics.get(name)
        metrics.append(
            existing
            if existing is not None
            else Metric(
                name=name,
                value=None,
                unit=unit,
                evidence=EvidenceKind.UNVERIFIED,
                source="Final execution resource evidence unavailable",
                run_id=run_id,
            )
        )
    return AgentCollection(
        run_id=run_id,
        input_ids=input_ids,
        processed_ids=tuple(e.receive_id for e in events),
        output_sha256=content_hash(normalized),
        metrics=tuple(metrics),
        evidence=evidence.value,
        runtime_outcome=outcome,
    )
