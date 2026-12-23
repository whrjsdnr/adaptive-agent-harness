"""Task checkpoints over the existing single-writer SQLite/Audit store."""

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.tui import UITask, UITaskState
from adaptive_agent_harness.orchestration.user_incubation import load_project
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class TaskHistory:
    def __init__(self, project_state: Path) -> None:
        self.project_state = project_state.absolute()
        state = load_project(self.project_state)
        self.root = Path(state.workspace_root)
        self.path = self.root / "tui-tasks.sqlite"

    def load(self) -> UITaskState:
        if not self.path.exists():
            return UITaskState(project_state=str(self.project_state))
        with SQLiteHarnessStateStore(self.path, read_only=True) as store:
            state = store.load()
        return self._bound(state)

    def _bound(self, state) -> UITaskState:
        if not isinstance(state, UITaskState) or state.project_state != str(self.project_state):
            raise ValueError("UI_TASK_PROJECT_BINDING")
        return state

    def _change(self, callback, kind):
        with SQLiteHarnessStateStore(self.path) as store:
            state = store.load()
            state = self._bound(state) if state is not None else self.load_empty()
            updated, result = callback(state)
            event = SessionEvent(
                sequence=len(state.reports.audit) + 1,
                kind=kind,
                subject_sha256=content_hash(updated.model_dump(mode="json")),
            )
            updated = UITaskState.model_validate(
                {
                    **updated.model_dump(),
                    "reports": SessionAudit(audit=(*state.reports.audit, event)),
                }
            )
            store.save(updated, operation="CHECKPOINT")
            return result

    def load_empty(self) -> UITaskState:
        return UITaskState(project_state=str(self.project_state))

    def start(self, label: str, *, parent: UUID | None = None, expanding=False) -> UUID:
        task = UITask(
            label=label,
            parent_task_id=parent,
            status="RUNNING",
            started_at=datetime.now(UTC),
            completion_condition="Backend returned successfully and evidence was checkpointed",
            total_units=None if expanding else 1,
            discovery_closed=not expanding,
        )

        def add(state):
            if parent is not None:
                owner = next((t for t in state.tasks if t.task_id == parent), None)
                if owner is None or owner.status != "RUNNING":
                    raise ValueError("UI_TASK_ACTIVE_PARENT_REQUIRED")
            return state.model_copy(update={"tasks": (*state.tasks, task)}), task.task_id

        return self._change(add, "TOOL_INTENT")

    def finish(
        self,
        task_id: UUID,
        result: object = None,
        *,
        error: str | None = None,
        blocked: bool = False,
    ) -> UITask:
        if blocked and not error:
            raise ValueError("UI_TASK_BLOCKED_REASON_REQUIRED")
        artifact = f"tui-result-{task_id}.json"
        payload = {"task_id": str(task_id), "result": result, "error": error}

        def finish(state):
            task = next(t for t in state.tasks if t.task_id == task_id)
            if task.status != "RUNNING":
                raise ValueError("UI_TASK_TERMINAL_NO_REPLAY")
            if error is None and any(
                child.parent_task_id == task_id and child.status != "COMPLETED"
                for child in state.tasks
            ):
                raise ValueError("UI_TASK_CHILDREN_NOT_COMPLETE")
            publish_private_json(self.root / artifact, payload)
            digest = hashlib.sha256((self.root / artifact).read_bytes()).hexdigest()
            row = UITask.model_validate(
                {
                    **task.model_dump(),
                    "status": "BLOCKED" if blocked else "FAILED" if error else "COMPLETED",
                    "ended_at": datetime.now(UTC),
                    "completed_units": 0 if error else 1,
                    "total_units": 1,
                    "discovery_closed": True,
                    "error_code": error,
                    "evidence_path": str(self.root / artifact),
                    "evidence_sha256": digest,
                }
            )
            return state.model_copy(
                update={"tasks": tuple(row if t.task_id == task_id else t for t in state.tasks)}
            ), row

        return self._change(finish, "ERROR" if error else "TOOL_RESULT")


def task_progress(state: UITaskState) -> list[dict]:
    """Recompute from current leaves; an open discovery has no finite denominator."""
    children = {}
    for task in state.tasks:
        children.setdefault(task.parent_task_id, []).append(task)

    def units(task):
        nested = children.get(task.task_id, [])
        if not task.discovery_closed:
            return 0, None
        if nested:
            parts = [units(child) for child in nested]
            return sum(x for x, _ in parts), (
                None if any(n is None for _, n in parts) else sum(n for _, n in parts)
            )
        return task.completed_units, task.total_units

    output = []
    for task in state.tasks:
        done, total = units(task)
        output.append(
            {
                **task.model_dump(mode="json"),
                "current_liveness": "UNKNOWN",
                "recorded_status": task.status,
                "progress": "INDETERMINATE" if total is None else f"{done}/{total}",
                "percent": None if total is None else 100 * done / total,
                "automatic_resume": False,
            }
        )
    return output
