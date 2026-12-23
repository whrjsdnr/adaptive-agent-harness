"""Reuse the CLI deadline, shortening its remaining budget without extending or replacing it."""

import signal
import threading
import time
from contextlib import contextmanager


@contextmanager
def bounded(seconds):
    from adaptive_agent_harness.llm.orchestrator import deadline

    if threading.current_thread() is not threading.main_thread() or not hasattr(
        signal, "setitimer"
    ):
        raise ValueError("ADVISOR_DEADLINE_BACKEND_UNAVAILABLE")
    remaining, interval = signal.getitimer(signal.ITIMER_REAL)
    if not remaining:
        with deadline(seconds):
            yield
        return
    handler = signal.getsignal(signal.SIGALRM)
    if (
        interval
        or getattr(handler, "__module__", None) != "adaptive_agent_harness.llm.orchestrator"
    ):
        raise ValueError("ADVISOR_TIMER_CONFLICT")
    started = time.monotonic()
    signal.setitimer(signal.ITIMER_REAL, min(remaining, seconds))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        left = remaining - (time.monotonic() - started)
        if left <= 0:
            raise TimeoutError("ADVISOR_OUTER_DEADLINE_EXPIRED")
        signal.setitimer(signal.ITIMER_REAL, left)


@contextmanager
def observed_budget(seconds, stage, events, origin):
    """Separate journal origin for parent preparation; never mixes child elapsed clocks."""
    from adaptive_agent_harness.contracts.laya_worker import WorkerStageEvent

    def emit(event, source=None):
        events.append(
            WorkerStageEvent(
                stage=stage,
                event=event,
                elapsed_ms=max(0, (time.monotonic() - origin) * 1000),
                timeout_source=source,
            )
        )

    emit("START")
    try:
        with bounded(seconds):
            yield
    except TimeoutError:
        # An inner deadline remains the source; outer scopes must not relabel it.
        if not events or events[-1].event != "TIMEOUT":
            emit("TIMEOUT", f"{stage}_DEADLINE")
        raise
    else:
        emit("END")
