"""User-facing local initialization gate. Reuses the existing Session and SQLite store."""

import json
import os
import stat
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import LLMConfiguration, SessionOpenScope
from adaptive_agent_harness.storage.baseline import private_output_root

from .session import Session, policy_hash


def session_open_review(
    path: Path,
    tools,
    configuration: LLMConfiguration,
    *,
    resume: bool = False,
    review_tools_only: bool = False,
    tool_scope: list[str] | tuple[str, ...] | None = None,
) -> dict:
    """No SQLite writes. Bind the reviewed directory identity and current local evidence."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("SESSION_OPEN_PATH_INVALID")
    if hasattr(tools, "output") and tools.output != path.parent:
        raise ValueError("SESSION_OPEN_OUTPUT_MISMATCH")
    tools.verify()
    with private_output_root(path.parent) as (directory, verify):
        verify()
        info = os.fstat(directory)
        scope = SessionOpenScope(
            session_path=str(path),
            project_reference=str(tools.project),
            source_sha256=tools._source,
            context_sha256=tools.context_hash,
            policy_sha256=policy_hash(),
            configuration_sha256=content_hash(configuration.model_dump(mode="json")),
            provider=configuration.provider,
            model=configuration.model,
            directory_device=info.st_dev,
            directory_inode=info.st_ino,
            directory_uid=info.st_uid,
            resume=resume,
            review_tools_only=review_tools_only,
            tool_scope=tool_scope,
        )
        # Review hashes must not change just because a fresh observation has a new timestamp.
        return scope.model_dump(mode="json", exclude={"created_at"})


def open_authorized_session(
    path: Path,
    tools,
    configuration: LLMConfiguration,
    approval: IntegrationApproval,
    *,
    resume: bool = False,
    review_tools_only: bool = False,
    tool_scope: list[str] | tuple[str, ...] | None = None,
) -> Session:
    """Fresh SESSION_OPEN only. Reserve approval use before any SQLite creation or resume write."""
    approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
    review = session_open_review(
        path,
        tools,
        configuration,
        resume=resume,
        review_tools_only=review_tools_only,
        tool_scope=tool_scope,
    )
    approval.require(IntegrationAction.SESSION_OPEN, content_hash(review))
    path = Path(path)
    with private_output_root(path.parent) as (directory, verify):
        verify()
        try:
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            if resume:
                raise ValueError("INTERACTIVE_SESSION_EXISTS_OR_MISSING") from None
        else:
            if not resume:
                raise ValueError("INTERACTIVE_SESSION_EXISTS_OR_MISSING")
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
            ):
                raise ValueError("SESSION_OPEN_DATABASE_UNSAFE")
        if resume:
            # A missing ledger must not silently initialize a fresh request budget.
            try:
                budget = os.stat(
                    "llm-request-budget.sqlite", dir_fd=directory, follow_symlinks=False
                )
            except FileNotFoundError:
                raise ValueError("SESSION_OPEN_BUDGET_UNAVAILABLE") from None
            if (
                not stat.S_ISREG(budget.st_mode)
                or budget.st_uid != os.getuid()
                or stat.S_IMODE(budget.st_mode) != 0o600
                or budget.st_nlink != 1
            ):
                raise ValueError("SESSION_OPEN_BUDGET_UNSAFE")
        # An exclusive marker survives partial initialization; it is never an execution marker.
        marker = "session-open-" + str(approval.approval_id) + ".json"
        try:
            fd = os.open(
                marker,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
        except FileExistsError:
            raise ValueError("SESSION_OPEN_APPROVAL_ALREADY_USED") from None
        with os.fdopen(fd, "w") as stream:
            json.dump(
                {
                    "action": IntegrationAction.SESSION_OPEN.value,
                    "subject_sha256": content_hash(review),
                    "approval_id": str(approval.approval_id),
                    "tool_execution_authorized": False,
                    "network_authorized": False,
                },
                stream,
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(directory)
        verify()
        session = Session(path, tools, configuration, resume=resume, _open_grant=approval)
        try:
            verify()
        except BaseException:
            session.close()
            raise
        return session
