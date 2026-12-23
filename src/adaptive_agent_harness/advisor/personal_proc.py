"""Bounded same-UID Linux thread-group sampling. No model imports or execution."""

import os
from pathlib import Path

PF_EXITING = 0x00000004  # Linux6.18 include/linux/sched.h; do_exit cannot return to userspace.


def task_stat(path: Path) -> tuple[str, int]:
    state, start, _ = task_identity(path)
    return state, start


def group_memory(
    pid: int, start: int, status: dict[str, str], observation: dict | None = None
) -> tuple[dict[str, str], dict[str, int | str | bool]]:
    """Use one verified live TID's shared mm, never sum threads in one TGID.

    A zombie leader is not proof that the thread group exited. Missing task
    files may race exit; the caller must independently prove group exit.
    """
    base = Path(f"/proc/{pid}")
    leader = task_stat(base / "stat")
    if leader[1] != start or int(status["Tgid"]) != pid:
        raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
    tasks = sorted((base / "task").iterdir(), key=lambda p: int(p.name))
    if not 1 <= len(tasks) <= 4096:
        raise ValueError("PERSONAL_TASK_COUNT_INVALID")
    terminal = {}
    evidence = []
    observation = {} if observation is None else observation
    observation["tasks"] = evidence
    observation["failure_rule"] = "UNVERIFIED_TASK"
    for task in tasks:
        try:
            observation["fault_tid"] = int(task.name)
            before = task_identity(task / "stat")
            values = dict(line.split(":", 1) for line in (task / "status").read_text().splitlines())
            after = task_identity(task / "stat")
            if before[1] != after[1] or int(values["Tgid"]) != pid:
                raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
            has_memory = "VmRSS" in values and "VmSwap" in values
            item = {
                "tid": int(task.name),
                "starttime": after[1],
                "state_before": before[0],
                "state_after": after[0],
                "flags_before": before[2],
                "flags_after": after[2],
                "rss_present": "VmRSS" in values,
                "swap_present": "VmSwap" in values,
            }
            if len(evidence) >= 64:
                raise ValueError("PERSONAL_TASK_COUNT_INVALID")
            evidence.append(item)
            exiting = after[0] in ("Z", "X") or bool(after[2] & PF_EXITING)
            if not has_memory and not exiting:
                observation["failure_rule"] = "LIVE_MISSING_MM"
                raise ValueError("PERSONAL_LIVE_MEMORY_FIELDS_MISSING")
            if has_memory and after[0] not in ("Z", "X"):
                if task_stat(base / "stat")[1] != start:
                    raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
                return values, {
                    "pid": pid,
                    "tgid": pid,
                    "starttime": start,
                    "leader_state": leader[0],
                    "threads": int(values["Threads"]),
                    "memory_tid": int(task.name),
                    "memory_tid_starttime": after[1],
                    "rss_present": True,
                    "swap_present": True,
                }
            terminal[int(task.name)] = after[1]
        except (FileNotFoundError, ProcessLookupError):
            continue
    # Two enumerations plus a final identity/flag check: no unverified new/live
    # TID may hide behind a dying leader. Access errors are never exit evidence.
    observation["failure_rule"] = "TASK_SET_CHANGED"
    remaining = list((base / "task").iterdir())
    if not remaining or len(remaining) > 4096:
        raise ValueError("PERSONAL_LIVE_MEMORY_UNREADABLE")
    for task in remaining:
        observation["fault_tid"] = int(task.name)
        state, identity, flags = task_identity(task / "stat")
        if terminal.get(int(task.name)) != identity or not (
            state in ("Z", "X") or flags & PF_EXITING
        ):
            raise ValueError("PERSONAL_LIVE_MEMORY_FIELDS_MISSING")
    if task_stat(base / "stat")[1] != start:
        raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
    observation["failure_rule"] = None
    return {}, {
        "pid": pid,
        "tgid": pid,
        "starttime": start,
        "leader_state": leader[0],
        "threads": len(remaining),
        "rss_present": False,
        "swap_present": False,
        "all_tasks_exiting": True,
        "tasks": evidence,
    }


def task_identity(path: Path) -> tuple[str, int, int]:
    """Linux proc stat state, starttime and flags (PF_EXITING=4 in Linux6.18)."""
    if path.parent.stat().st_uid != os.getuid():
        raise PermissionError("PERSONAL_TASK_OWNER")
    fields = path.read_text().rsplit(") ", 1)[1].split()
    return fields[0], int(fields[19]), int(fields[6])
