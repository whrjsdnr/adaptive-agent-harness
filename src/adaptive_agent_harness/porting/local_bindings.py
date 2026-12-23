"""Bounded real local delivery, separate from Mock connectors and Agent execution.

Existing LocalFilePipeline remains the approved file source/transform/replay
adapter. This channel adds in-process backpressure and an atomic local sink.
No external connector, Shell/Tool invocation, authentication service or policy engine.
"""

import hashlib
import json
import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Condition
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.connections import ConnectionContract
from adaptive_agent_harness.contracts.data import DataDeliveryMetrics, DataSchema, PipelineLimits
from adaptive_agent_harness.contracts.harness import reject_credentials, relative_source_path
from adaptive_agent_harness.contracts.incubation import Metric
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.data.local import (
    DataFailure,
    directory_fd,
    strict_json,
    validate_record,
)


@dataclass(frozen=True)
class DeliveredRecord:
    value: dict
    source_id: UUID
    sequence: int
    payload_sha256: str
    supply_latency_seconds: float


class LocalMemoryChannel:
    """A bounded CPU-only queue of validated serialized records, never Agent code.

    Grants bind the exact connection/schema/limits; closing wakes waiters, stops
    new writes and permits draining accepted records. No implicit retry or drop.
    """

    def __init__(
        self,
        connection: ConnectionContract,
        schema: DataSchema,
        limits: PipelineLimits,
        *,
        write_approval: IntegrationApproval,
        read_approval: IntegrationApproval,
    ) -> None:
        if not connection.specified or connection.verification_status != "PLANNED":
            raise ValueError("CONNECTION_REQUIREMENTS_UNKNOWN")
        if connection.connection_type not in ("DATA_SOURCE", "DATA_SINK"):
            raise ValueError("LOCAL_DATA_CONNECTION_REQUIRED")
        if connection.authentication_requirement.required.value is not False:
            raise ValueError("LOCAL_AUTHENTICATION_UNSUPPORTED")
        if connection.data_schema_reference.value != content_hash(schema.model_dump(mode="json")):
            raise ValueError("DATA_SCHEMA_FINGERPRINT_MISMATCH")
        self.subject_sha256 = content_hash(
            {
                "connection": connection.model_dump(mode="json"),
                "schema": schema.model_dump(mode="json"),
                "limits": limits.model_dump(mode="json"),
            }
        )
        write_approval.require(IntegrationAction.WRITE_DATA, self.subject_sha256)
        read_approval.require(IntegrationAction.READ_DATA, self.subject_sha256)
        self._write, self._read = write_approval, read_approval
        self.schema, self.limits = schema, limits
        self.source_id, self.run_id = connection.connection_id, uuid4()
        self._condition, self._queue = Condition(), deque()
        self._closed, self._bytes = False, 0
        self._sequence, self._delivered, self._delivered_bytes = 0, 0, 0
        self._accepted_bytes = 0
        self._peak_records, self._peak_bytes, self._latency = 0, 0, 0.0
        self._started = time.monotonic()

    @staticmethod
    def _deadline(timeout):
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 0 <= timeout <= 60
        ):
            raise ValueError("BOUNDED_CONNECTION_TIMEOUT_REQUIRED")
        return time.monotonic() + timeout

    def put(self, record: dict, *, timeout_seconds: float = 0) -> str:
        self._write.require(IntegrationAction.WRITE_DATA, self.subject_sha256)
        deadline = self._deadline(timeout_seconds)
        record = validate_record(record, self.schema, csv_input=False)
        raw = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
        reject_credentials(raw.decode())
        if len(raw) > self.limits.max_record_bytes:
            raise DataFailure("RECORD_SIZE_LIMIT")
        with self._condition:
            while (
                len(self._queue) >= self.limits.buffer_records
                or self._bytes + len(raw) > self.limits.buffer_bytes
            ):
                if self._closed:
                    raise DataFailure("PIPELINE_CLOSED")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DataFailure("BACKPRESSURE_TIMEOUT")
                self._condition.wait(remaining)
            if self._closed:
                raise DataFailure("PIPELINE_CLOSED")
            self._write.require(IntegrationAction.WRITE_DATA, self.subject_sha256)
            if self._sequence >= self.limits.max_records:
                raise DataFailure("RECORD_COUNT_LIMIT")
            if self._accepted_bytes + len(raw) > min(
                self.limits.max_source_bytes, self.limits.max_output_bytes
            ):
                raise DataFailure("DELIVERY_BYTE_BUDGET")
            self._sequence += 1
            self._accepted_bytes += len(raw)
            self._queue.append((raw, self._sequence, time.monotonic()))
            self._bytes += len(raw)
            self._peak_records = max(self._peak_records, len(self._queue))
            self._peak_bytes = max(self._peak_bytes, self._bytes)
            self._condition.notify_all()
        return hashlib.sha256(raw).hexdigest()

    def get(self, *, timeout_seconds: float = 0) -> DeliveredRecord | None:
        self._read.require(IntegrationAction.READ_DATA, self.subject_sha256)
        deadline = self._deadline(timeout_seconds)
        with self._condition:
            while not self._queue:
                if self._closed:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DataFailure("DELIVERY_TIMEOUT")
                self._condition.wait(remaining)
            self._read.require(IntegrationAction.READ_DATA, self.subject_sha256)
            raw, sequence, offered = self._queue.popleft()
            latency = time.monotonic() - offered
            self._bytes -= len(raw)
            self._delivered += 1
            self._delivered_bytes += len(raw)
            self._latency += latency
            self._condition.notify_all()
            return DeliveredRecord(
                strict_json(raw.decode()),
                self.source_id,
                sequence,
                hashlib.sha256(raw).hexdigest(),
                latency,
            )

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def health(self) -> dict:
        with self._condition:
            state = (
                "DRAINING"
                if self._closed and self._queue
                else "CLOSED"
                if self._closed
                else "BACKPRESSURED"
                if len(self._queue) >= self.limits.buffer_records
                else "ACTIVE"
            )
            return {
                "source_id": str(self.source_id),
                "state": state,
                "buffer_records": len(self._queue),
                "buffer_bytes": self._bytes,
                "consumer_health": "UNKNOWN",
                "external_connection": False,
            }

    def metrics(self) -> DataDeliveryMetrics:
        with self._condition:
            elapsed = time.monotonic() - self._started
            metrics = [
                Metric(
                    name="throughput",
                    value=self._delivered / elapsed,
                    unit="records/s",
                    evidence="MEASURED",
                    source="local-memory delivery clock",
                    run_id=self.run_id,
                )
            ]
            if self._delivered:
                metrics.append(
                    Metric(
                        name="supply_latency",
                        value=self._latency / self._delivered,
                        unit="s",
                        evidence="MEASURED",
                        source="local-memory enqueue/dequeue clock",
                        run_id=self.run_id,
                    )
                )
            return DataDeliveryMetrics(
                run_id=self.run_id,
                records=self._delivered,
                bytes_delivered=self._delivered_bytes,
                buffer_peak_records=self._peak_records,
                buffer_peak_bytes=self._peak_bytes,
                metrics=tuple(metrics),
            )


def save_local_records(
    channel: LocalMemoryChannel,
    output_root: Path,
    name: str,
    *,
    approval: IntegrationApproval,
    max_bytes: int,
) -> tuple[int, str]:
    """Atomic exclusive JSONL sink in an explicitly approved dedicated directory.

    A source directory is never selected implicitly. The operator binds this exact
    absolute root, filename, byte budget and channel in the separate write grant.
    """
    relative_source_path(name)
    if "/" in name or not 1 <= max_bytes <= 512 * 1024**2:
        raise ValueError("LOCAL_SINK_PATH_OR_BUDGET_INVALID")
    subject = content_hash(
        {
            "channel": channel.subject_sha256,
            "root": str(output_root.absolute()),
            "name": name,
            "max_bytes": max_bytes,
        }
    )
    approval.require(IntegrationAction.WRITE_DATA, subject)
    with directory_fd(output_root) as directory:
        temporary = ".delivery-" + str(uuid4())
        fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        digest, count, size = hashlib.sha256(), 0, 0
        try:
            with os.fdopen(fd, "wb") as stream:
                while (record := channel.get()) is not None:
                    raw = (
                        json.dumps(record.value, sort_keys=True, ensure_ascii=False) + "\n"
                    ).encode()
                    size += len(raw)
                    if size > max_bytes:
                        raise DataFailure("SINK_SIZE_LIMIT")
                    stream.write(raw)
                    digest.update(raw)
                    count += 1
                stream.flush()
                os.fsync(stream.fileno())
            approval.require(IntegrationAction.WRITE_DATA, subject)
            os.link(
                temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False
            )
            os.fsync(directory)
        finally:
            os.unlink(temporary, dir_fd=directory)
    return count, digest.hexdigest()
