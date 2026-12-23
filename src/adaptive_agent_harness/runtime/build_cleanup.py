"""Bounded cleanup for an explicitly owned build container; no runtime dispatch."""

import time
from collections.abc import Callable
from typing import Any


def cleanup_owned_build(
    *,
    container_name: str,
    run_id: str,
    inspect: Callable[[str, float], dict[str, Any]],
    stop: Callable[[str, float], None],
    kill: Callable[[str, float], None],
    remove: Callable[[str, float], None],
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Never enumerate/delete foreign resources; preserve failures for the caller."""
    container_id: str | None = None

    def remaining() -> float:
        left = deadline - clock()
        if left <= 0:
            raise TimeoutError("BUILD_CLEANUP_DEADLINE")
        return left

    def checked_state() -> dict[str, Any]:
        nonlocal container_id
        row = inspect(container_name, remaining())
        if (
            row.get("Name") != "/" + container_name
            or row.get("Config", {}).get("Labels", {}).get("org.adaptive-harness.phase13-build")
            != run_id
            or not row.get("Id")
            or (container_id is not None and row["Id"] != container_id)
        ):
            raise ValueError("BUILD_CLEANUP_OWNERSHIP_UNVERIFIED")
        container_id = row["Id"]
        return row["State"]

    state = checked_state()
    if state["Running"]:
        try:
            stop(container_name, min(2.5, remaining()))
        except Exception:
            # Recheck ownership before escalation; no blind signals or foreign removal.
            state = checked_state()
            if state["Running"]:
                kill(container_name, min(1.0, remaining()))
        state = checked_state()
    if state["Running"] or state.get("Pid") != 0:
        raise ValueError("BUILD_CLEANUP_EXIT_UNCONFIRMED")
    remove(container_name, remaining())
    return {"status": "OWNED_CONTAINER_EXIT_CONFIRMED_REMOVED", "container_id": container_id}
