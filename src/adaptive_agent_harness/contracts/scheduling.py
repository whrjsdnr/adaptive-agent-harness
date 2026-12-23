"""Single-host FIFO bookkeeping contracts; no execution or security approval."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, model_validator

from .base import SHA256, Contract, Fact
from .profiles import ResourceLimits


class HarnessQueueState(StrEnum):
    QUEUED = "QUEUED"
    RESERVED = "RESERVED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class HostResourceAvailability(Contract):
    """Allocatable managed pool including its reservations, not a raw free-RAM sample."""

    cpu_cores: Fact[Annotated[float, Field(ge=0, strict=True)]] = Field(default_factory=Fact)
    ram_bytes: Fact[Annotated[int, Field(ge=0, strict=True)]] = Field(default_factory=Fact)
    scope: Literal["MANAGED_POOL_INCLUDING_RESERVATIONS"] = "MANAGED_POOL_INCLUDING_RESERVATIONS"


class HarnessQueueRequest(Contract):
    request_id: UUID = Field(default_factory=uuid4)
    harness_id: UUID
    run_id: UUID
    limits: ResourceLimits
    priority: int = Field(default=0, ge=0, le=9, strict=True, exclude_if=lambda v: v == 0)

    @model_validator(mode="after")
    def explicit_limits(self) -> Self:
        if self.limits.cpu_cores is None or self.limits.ram_bytes is None:
            raise ValueError("EXPLICIT_RUN_BUDGET_REQUIRED")
        return self


class HarnessQueueTransition(Contract):
    previous: HarnessQueueState | None
    state: HarnessQueueState

    @model_validator(mode="after")
    def allowed(self) -> Self:
        allowed = {
            None: {HarnessQueueState.QUEUED},
            HarnessQueueState.QUEUED: {HarnessQueueState.RESERVED, HarnessQueueState.CANCELLED},
            HarnessQueueState.RESERVED: {HarnessQueueState.STARTING, HarnessQueueState.CANCELLED},
            HarnessQueueState.STARTING: {
                HarnessQueueState.RUNNING,
                HarnessQueueState.FAILED,
                HarnessQueueState.CANCELLED,
            },
            HarnessQueueState.RUNNING: {
                HarnessQueueState.COMPLETED,
                HarnessQueueState.FAILED,
                HarnessQueueState.CANCELLED,
            },
        }
        if self.state not in allowed.get(self.previous, set()):
            raise ValueError("INVALID_HARNESS_QUEUE_TRANSITION")
        return self


class HarnessQueueSnapshot(Contract):
    request: HarnessQueueRequest
    sequence: int = Field(gt=0, strict=True)
    state: HarnessQueueState
    reservation_held: StrictBool = False
    cancel_requested: StrictBool = False
    termination: Literal["NOT_STARTED", "UNCONFIRMED", "CONFIRMED"] = "NOT_STARTED"
    error_code: (
        Literal[
            "RESOURCE_AVAILABILITY_UNKNOWN",
            "HOST_PROFILE_RESOURCE_UNKNOWN",
            "RESOURCE_WAIT",
            "START_FAILED",
            "STOP_UNCONFIRMED",
        ]
        | None
    ) = None
    exit_code: int | None = Field(default=None, strict=True)
    transitions: tuple[HarnessQueueTransition, ...] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.transitions[0].previous is not None or self.transitions[-1].state != self.state:
            raise ValueError("INVALID_HARNESS_QUEUE_HISTORY")
        if any(
            a.state != b.previous
            for a, b in zip(self.transitions, self.transitions[1:], strict=False)
        ):
            raise ValueError("INVALID_HARNESS_QUEUE_HISTORY")
        held = self.state in (
            HarnessQueueState.RESERVED,
            HarnessQueueState.STARTING,
            HarnessQueueState.RUNNING,
        )
        if self.reservation_held != held:
            raise ValueError("RESERVATION_STATE_MISMATCH")
        if (
            self.state in (HarnessQueueState.QUEUED, HarnessQueueState.RESERVED)
            and self.termination != "NOT_STARTED"
        ):
            raise ValueError("UNSTARTED_HARNESS_TERMINATION_MISMATCH")
        if (
            self.state in (HarnessQueueState.STARTING, HarnessQueueState.RUNNING)
            and self.termination != "UNCONFIRMED"
        ):
            raise ValueError("ACTIVE_HARNESS_TERMINATION_MISMATCH")
        if (
            self.state in (HarnessQueueState.COMPLETED, HarnessQueueState.FAILED)
            and self.termination != "CONFIRMED"
        ):
            raise ValueError("UNCONFIRMED_HARNESS_CANNOT_BE_TERMINAL")
        if self.state == HarnessQueueState.CANCELLED and (
            not self.cancel_requested or self.termination == "UNCONFIRMED"
        ):
            raise ValueError("UNCONFIRMED_CANCELLATION")
        if self.state == HarnessQueueState.COMPLETED and self.exit_code != 0:
            raise ValueError("SUCCESSFUL_EXIT_CODE_REQUIRED")
        if (
            self.state == HarnessQueueState.FAILED
            and self.exit_code in (None, 0)
            and self.error_code != "START_FAILED"
        ):
            raise ValueError("FAILURE_EVIDENCE_REQUIRED")
        return self


class HostReservationSnapshot(Contract):
    configured_capacity: ResourceLimits
    host_profile_sha256: SHA256 | None
    availability: HostResourceAvailability
    reservations: dict[UUID, ResourceLimits]
    reserved_cpu_cores: float = Field(ge=0)
    reserved_ram_bytes: int = Field(ge=0, strict=True)
    remaining_cpu_cores: float | None = Field(default=None, ge=0)
    remaining_ram_bytes: int | None = Field(default=None, ge=0, strict=True)
    max_concurrent: int = Field(ge=1, le=32, strict=True)
    bookkeeping_only: Literal[True] = True

    @model_validator(mode="after")
    def ledger(self) -> Self:
        if (
            self.configured_capacity.cpu_cores is None
            or self.configured_capacity.ram_bytes is None
            or any(
                limits.cpu_cores is None or limits.ram_bytes is None
                for limits in self.reservations.values()
            )
        ):
            raise ValueError("EXPLICIT_RESERVATION_BUDGET_REQUIRED")
        cpu = sum(
            (Decimal(str(limits.cpu_cores)) for limits in self.reservations.values()), Decimal(0)
        )
        ram = sum(limits.ram_bytes for limits in self.reservations.values())
        if float(cpu) != self.reserved_cpu_cores or ram != self.reserved_ram_bytes:
            raise ValueError("RESERVATION_TOTAL_MISMATCH")
        if (
            cpu > Decimal(str(self.configured_capacity.cpu_cores))
            or ram > self.configured_capacity.ram_bytes
            or len(self.reservations) > self.max_concurrent
        ):
            raise ValueError("RESERVATION_BUDGET_EXCEEDED")
        return self
