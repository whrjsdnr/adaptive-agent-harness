"""Active Stop adapter using the existing HostHarnessManager reservation lifecycle."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HostResourceAvailability,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.state_codec import capture_host


class ScheduledStopTrial:
    def __init__(self, harness_id: str, run_id: str, *, start, stop, confirm):
        limits = ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3)
        self.host = HostHarnessManager(
            limits,
            max_concurrent=1,
            allow_priority=True,
            availability=HostResourceAvailability(
                cpu_cores=known(2, "Approved diagnostic pool"),
                ram_bytes=known(3 * 1024**3, "Approved diagnostic pool"),
            ),
        )
        self.run_id = UUID(run_id)
        self.proof = None
        self.before_stop = None
        self.before_start = None
        self._before_start = lambda _snapshot: None
        trial = self

        class Handle:
            def start(self):
                trial.before_start = capture_host(trial.host, datetime.now(UTC)).model_dump(
                    mode="json"
                )
                trial._before_start(trial.before_start)
                start()

            def stop(self):
                stop()
                trial.proof = confirm()
                return bool(trial.proof and trial.proof.get("active_sigterm_verified") is True)

        self.active = HarnessQueueRequest(
            harness_id=UUID(harness_id), run_id=self.run_id, limits=limits, priority=1
        )
        self.queued = HarnessQueueRequest(
            harness_id=UUID(harness_id), run_id=uuid4(), limits=limits, priority=0
        )
        self.host.submit(self.queued, Handle())
        self.host.submit(self.active, Handle())

    def start(self, before_start=lambda _snapshot: None):
        self._before_start = before_start
        selected = self.host.dispatch_next()
        if selected.request != self.active or selected.state.value != "RUNNING":
            raise ValueError("LIFECYCLE_SCHEDULER_NOT_RUNNING")

    def stop(self, before_stop=lambda _snapshot: None):
        self.before_stop = capture_host(self.host, datetime.now(UTC)).model_dump(mode="json")
        before_stop(self.before_stop)
        stopped = self.host.stop(self.run_id)
        if stopped.state != "STOPPED" or self.proof is None:
            raise RuntimeError("CLEANUP_LIFECYCLE_STOP_UNCONFIRMED_RESERVATION_HELD")
        self.host.cancel(self.queued.request_id)
        after = capture_host(self.host, datetime.now(UTC)).model_dump(mode="json")
        if after["reservations"] or after["fifo"]:
            raise RuntimeError("CLEANUP_LIFECYCLE_RESERVATIONS_OR_QUEUE_REMAIN")
        return {
            "before_start": self.before_start,
            "before_stop": self.before_stop,
            "after_stop": after,
            "stop": self.proof,
        }


def restore_stop_checkpoints(proof: dict) -> dict:
    from adaptive_agent_harness.contracts.persistence import HostCheckpoint
    from adaptive_agent_harness.orchestration.state_codec import restore_host

    observations = []
    for key in ("before_stop", "after_stop"):
        checkpoint = HostCheckpoint.model_validate(proof[key])
        host = HostHarnessManager(
            ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3), max_concurrent=1
        )
        restore_host(host, checkpoint, recovered=True)
        observations.append(capture_host(host, datetime.now(UTC)))
    if not proof["before_stop"]["reservations"] or observations[1].reservations:
        raise ValueError("LIFECYCLE_CHECKPOINT_RESERVATION_MISMATCH")
    if not any(v["state"] == "RUNNING" for v in proof["before_stop"]["runtimes"]):
        raise ValueError("LIFECYCLE_CHECKPOINT_WAS_NOT_RUNNING")
    return {
        "before_stop_recovered_reservations": len(observations[0].reservations),
        "after_stop_recovered_reservations": 0,
        "restarted": False,
    }
