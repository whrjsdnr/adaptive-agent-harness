"""Host pressure protection for one COPY-only build; never daemon cgroup enforcement."""

from typing import Literal

from pydantic import Field

from .base import Contract


class BuildKitWatchdogPolicy(Contract):
    interval_seconds: Literal[0.25] = 0.25
    minimum_available_bytes: Literal[4294967296] = 4 * 1024**3
    maximum_memory_some_avg10: Literal[10.0] = 10.0
    maximum_memory_full_avg10: Literal[5.0] = 5.0
    maximum_cpu_some_avg10: Literal[80.0] = 80.0
    minimum_disk_free_bytes: Literal[8589934592] = 8 * 1024**3
    maximum_swap_growth_bytes: Literal[268435456] = 256 * 1024**2
    observation_failures_allowed: Literal[0] = 0
    maximum_sample_gap_seconds: Literal[1.0] = 1.0
    build_seconds: Literal[300] = 300
    cancel_seconds: Literal[5] = 5
    cleanup_seconds: Literal[5] = 5
    total_seconds: Literal[900] = 900
    hard_daemon_limits_enforced: Literal[False] = False
    audit_queue_capacity: Literal[32] = 32
    audit_record_maximum_bytes: Literal[65536] = 65536
    audit_writer_stall_seconds: Literal[5] = 5


class BuildHostSample(Contract):
    monotonic_seconds: float = Field(ge=0)
    available_bytes: int = Field(ge=0)
    swap_used_bytes: int = Field(ge=0)
    memory_some_avg10: float = Field(ge=0, le=100)
    memory_full_avg10: float = Field(ge=0, le=100)
    cpu_some_avg10: float = Field(ge=0, le=100)
    cpu_full_avg10: float = Field(ge=0, le=100)
    cpu_busy_percent: float | None = Field(default=None, ge=0, le=100)
    disk_free_bytes: dict[str, int]
    # Host block-device cumulative counters: not per-build I/O or daemon RSS.
    disk_io_sectors: dict[str, tuple[int, int]]
    observer_pid: int = Field(gt=0)
    observer_starttime: int = Field(ge=0)
    source_scope: Literal["HOST_GLOBAL_NOT_BUILD_ATTRIBUTED"] = "HOST_GLOBAL_NOT_BUILD_ATTRIBUTED"
    timings_seconds: dict[str, float] = Field(default_factory=dict, max_length=32)
    oom_kill_count: int | None = Field(default=None, ge=0)


class DevTestBuildKitWatchdogPolicy(BuildKitWatchdogPolicy):
    """Explicit opt-in policy for synthetic personal builds, never Managed defaults."""

    execution_mode: Literal["DEV_TEST"] = "DEV_TEST"
    interval_seconds: Literal[0.5] = 0.5
    minimum_available_bytes: Literal[2147483648] = 2 * 1024**3
    critical_available_bytes: Literal[1073741824] = 1024**3
    low_memory_seconds: Literal[3.0] = 3.0
    maximum_memory_some_avg10: Literal[20.0] = 20.0
    maximum_memory_full_avg10: Literal[10.0] = 10.0
    maximum_swap_growth_bytes: Literal[536870912] = 512 * 1024**2
    observation_failures_allowed: Literal[1] = 1
    maximum_sample_gap_seconds: Literal[3.0] = 3.0
    build_seconds: Literal[600] = 600


class ResearchRecoveryWatchdogPolicy(DevTestBuildKitWatchdogPolicy):
    """Same Balanced pressure thresholds, with explicit new-session time bounds."""

    build_seconds: Literal[300] = 300
    cleanup_seconds: Literal[30] = 30
    total_seconds: Literal[3600] = 3600


class BridgeConfigRecoveryWatchdogPolicy(DevTestBuildKitWatchdogPolicy):
    """New reviewed metadata-only repair session; Balanced thresholds stay unchanged."""

    total_seconds: Literal[2700] = 2700


class BridgeGoalWatchdogPolicy(DevTestBuildKitWatchdogPolicy):
    """Explicitly approved personal goal session; same Balanced safety thresholds."""

    total_seconds: Literal[5400] = 5400


class BridgeDirectABIWatchdogPolicy(DevTestBuildKitWatchdogPolicy):
    """One newly approved read-only existing-image probe; no image ingestion."""

    total_seconds: Literal[900] = 900


class DockerLoadMemoryPolicy(Contract):
    """New personal Load-only proposal; absent means unchanged immediate protection."""

    mode: Literal["PERSONAL_DOCKER_LOAD_WINDOW_V1"] = "PERSONAL_DOCKER_LOAD_WINDOW_V1"
    full_warning_percent: Literal[10.0] = 10.0
    full_emergency_percent: Literal[20.0] = 20.0
    sustained_seconds: Literal[3.0] = 3.0
    minimum_samples: Literal[3] = 3
    maximum_gap_seconds: Literal[1.5] = 1.5


class CameraMemoryPolicy(DockerLoadMemoryPolicy):
    """New exact personal Camera approval only; shared duration limits, no Load authority."""

    mode: Literal["PERSONAL_CAMERA_MEMORY_WINDOW_V1"] = "PERSONAL_CAMERA_MEMORY_WINDOW_V1"


class DevTestAuditDurabilityPolicy(Contract):
    """Explicit personal-session policy; never changes Managed watchdog defaults."""

    mode: Literal["PERSONAL_DEV_TEST_DURABILITY_V1"] = "PERSONAL_DEV_TEST_DURABILITY_V1"
    critical_seconds: Literal[5] = 5
    operational_soft_seconds: Literal[5] = 5
    operational_recovery_seconds: Literal[15] = 15
    finalizer_seconds: Literal[30] = 30
    queue_capacity: Literal[32] = 32
    batch_max_events: Literal[8] = 8
    synchronous: Literal["FULL"] = "FULL"

    @staticmethod
    def audit_class(kind: str) -> str:
        # Unknown/new kinds never silently gain the tolerant Operational policy.
        return (
            "OPERATIONAL"
            if kind
            in {"HOST_SAMPLE", "BUILD_PROGRESS", "EXPORT_PROGRESS", "DIAGNOSTIC", "THROUGHPUT"}
            else "CRITICAL"
        )
