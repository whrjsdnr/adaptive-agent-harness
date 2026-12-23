"""UI task history; no execution authority or inferred runtime measurements."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .llm import SessionAudit


class UITask(Contract):
    task_id: UUID = Field(default_factory=uuid4)
    parent_task_id: UUID | None = None
    label: str = Field(min_length=1, max_length=200)
    status: Literal["PENDING", "RUNNING", "COMPLETED", "FAILED", "BLOCKED"] = "PENDING"
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    completion_condition: str = Field(min_length=1, max_length=500)
    completed_units: int = Field(default=0, ge=0)
    total_units: int | None = Field(default=None, ge=1)
    discovery_closed: bool = False
    error_code: str | None = Field(default=None, max_length=100)
    evidence_path: str | None = None
    evidence_sha256: SHA256 | None = None

    @model_validator(mode="after")
    def quantities(self):
        if self.total_units is not None and self.completed_units > self.total_units:
            raise ValueError("UI_TASK_PROGRESS_OVERFLOW")
        if self.status == "RUNNING" and self.started_at is None:
            raise ValueError("UI_TASK_START_TIME_REQUIRED")
        if self.status in {"COMPLETED", "FAILED", "BLOCKED"} and self.ended_at is None:
            raise ValueError("UI_TASK_END_TIME_REQUIRED")
        if self.status == "COMPLETED" and (
            self.total_units is None
            or self.completed_units != self.total_units
            or not self.discovery_closed
        ):
            raise ValueError("UI_TASK_COMPLETION_EVIDENCE_REQUIRED")
        return self


class UITaskState(Contract):
    payload_kind: Literal["TUI_TASKS_V1"] = "TUI_TASKS_V1"
    project_state: str
    tasks: tuple[UITask, ...] = Field(default=(), max_length=256)
    reports: SessionAudit = Field(default_factory=SessionAudit)
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def graph(self):
        seen = set()
        for task in self.tasks:
            if task.task_id in seen or (
                task.parent_task_id is not None and task.parent_task_id not in seen
            ):
                raise ValueError("UI_TASK_PARENT_OR_DUPLICATE")
            seen.add(task.task_id)
        return self


class ProjectChatState(Contract):
    payload_kind: Literal["PROJECT_CHAT_V1"] = "PROJECT_CHAT_V1"
    project_state: str
    source_root: str | None = None
    source_sha256: SHA256 | None = None
    turns: tuple[dict, ...] = Field(default=(), max_length=64)
    reports: SessionAudit = Field(default_factory=SessionAudit)
    execution_authority: Literal[False] = False
