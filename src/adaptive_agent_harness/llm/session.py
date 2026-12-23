"""Existing crash-safe SQLite store, new typed payload; never reuse runtime databases."""

import hashlib
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.llm import (
    InteractiveSessionState,
    LLMRequestLedger,
    SessionAudit,
    SessionEvent,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def policy_hash():
    root = Path(__file__).parent.parent
    paths = (
        sorted((root / "llm").glob("*.py"))
        + sorted((root / "advisor").glob("*.py"))
        + [
            root / "contracts/decision_advisor.py",
            root / "contracts/reasoning_support.py",
            root / "optimizer/advisor.py",
            root / "contracts/llm.py",
            root / "contracts/preparation.py",
            root / "contracts/harness_workflow.py",
            root / "contracts/integration.py",
            root / "interactive_cli.py",
            root / "harness/builder.py",
            root / "orchestration/bootstrap.py",
            root / "orchestration/personal_incubation.py",
            root / "porting/onboarding.py",
            root / "porting/agent_diagnosis.py",
            root / "porting/dependencies.py",
            root / "porting/wheel_policy.py",
            root / "porting/vision_packaging.py",
            root / "porting/vision_results.py",
            root / "orchestration/user_incubation.py",
            root / "contracts/harness.py",
            root / "porting/oci_rootfs.py",
            root / "porting/manager.py",
            root / "contracts/hardware_planning.py",
            root / "harness/generator.py",
        ]
    )
    return content_hash(
        {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    )


class Session:
    def __init__(self, path, tools, config, *, resume=False, _open_grant=None):
        path = Path(path).absolute()
        if path.exists() != resume:
            raise ValueError("INTERACTIVE_SESSION_EXISTS_OR_MISSING")
        from .privacy import redact

        metadata = str(tools.project) + config.model_dump_json()
        if redact(metadata, include_paths=False) != metadata:
            raise ValueError("INTERACTIVE_SENSITIVE_SESSION_METADATA")
        self.store = SQLiteHarnessStateStore(path)
        self.failed = False
        self.ledger = None
        try:
            self.ledger = SQLiteHarnessStateStore(path.parent / "llm-request-budget.sqlite")
            budget = self.ledger.load()
            if budget is None:
                self.ledger.save(LLMRequestLedger(), operation="CHECKPOINT")
            elif not isinstance(budget, LLMRequestLedger):
                raise ValueError("INTERACTIVE_LEDGER_KIND_MISMATCH")
            previous = self.store.load()
            binding = content_hash({"context": tools.context_hash, "policy": policy_hash()})
            if resume:
                if (
                    not isinstance(previous, InteractiveSessionState)
                    or previous.source_sha256 != tools._source
                    or previous.context_sha256 != binding
                    or content_hash(previous.configuration.model_dump(mode="json"))
                    != content_hash(config.model_dump(mode="json"))
                ):
                    raise ValueError("INTERACTIVE_RESUME_CONTEXT_CHANGED")
                self.state = previous
            else:
                self.state = InteractiveSessionState(
                    project_reference=str(tools.project),
                    source_sha256=tools._source,
                    context_sha256=binding,
                    configuration=config,
                )
            self.event(
                "RESUME" if resume else "OPEN",
                binding,
                approval=content_hash(_open_grant.model_dump(mode="json")) if _open_grant else None,
                approval_reference=_open_grant.approval_id if _open_grant else None,
            )
        except BaseException:
            self.store.close()
            if self.ledger:
                self.ledger.close()
            raise

    def commit(self, state):
        if self.failed:
            raise ValueError("INTERACTIVE_SESSION_FAILED_CLOSED")
        try:
            self.store.save(state, operation="CHECKPOINT")
        except BaseException:
            self.failed = True
            raise
        self.state = state

    def event(
        self,
        kind,
        subject,
        *,
        approval=None,
        result=None,
        tool_name=None,
        artifact_reference=None,
        approval_reference=None,
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        **updates,
    ):
        row = SessionEvent(
            sequence=len(self.state.reports.audit) + 1,
            kind=kind,
            subject_sha256=subject,
            approval_sha256=approval,
            result_sha256=result,
            tool_name=tool_name,
            artifact_reference=artifact_reference,
            approval_reference=approval_reference,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
        )
        state = self.state.model_copy(
            update={**updates, "reports": SessionAudit(audit=(*self.state.reports.audit, row))}
        )
        self.commit(InteractiveSessionState.model_validate_json(state.model_dump_json()))

    def record_advice(self, record):
        from adaptive_agent_harness.advisor.service import DecisionAdvisorService
        from adaptive_agent_harness.contracts.decision_advisor import AdvisorRecord

        record = AdvisorRecord.model_validate_json(record.model_dump_json())
        cfg = self.state.configuration.decision_advisor
        if (
            cfg is None
            or cfg.mode == "DISABLED"
            or record.context.source_sha256 != self.state.source_sha256
        ):
            raise ValueError("ADVISOR_SESSION_BINDING_MISMATCH")
        DecisionAdvisorService(cfg).restore(record)
        if any(r.digest == record.digest for r in self.state.advisor_records):
            raise ValueError("ADVISOR_DUPLICATE_RECORD")
        self.event(
            "ADVISOR",
            record.input_sha256,
            result=record.digest,
            advisor_records=(*self.state.advisor_records, record),
        )

    def reserve_request(self, subject, approval, reserved_tokens, *, approval_reference=None):
        c = self.state.configuration
        day = datetime.now(UTC).date().isoformat()
        budget = self.ledger.load()
        count = budget.daily_requests.get(day, 0)
        if (
            self.state.usage_unknown
            or count >= c.max_daily_requests
            or self.state.requests >= c.max_steps
            or self.state.charged_tokens + reserved_tokens > c.max_session_tokens
        ):
            raise ValueError("INTERACTIVE_REQUEST_BUDGET_EXHAUSTED")
        if any(
            e.approval_sha256 == approval
            or (approval_reference is not None and e.approval_reference == approval_reference)
            for e in budget.reports.audit
        ):
            raise ValueError("INTERACTIVE_APPROVAL_REUSED")
        event = SessionEvent(
            sequence=len(budget.reports.audit) + 1,
            kind="REQUEST",
            subject_sha256=subject,
            approval_sha256=approval,
            approval_reference=approval_reference,
        )
        # Conservative two-DB ordering: a failed session commit consumes the request, never refunds it.
        try:
            self.ledger.save(
                budget.model_copy(
                    update={
                        "daily_requests": {**budget.daily_requests, day: count + 1},
                        "reports": SessionAudit(audit=(*budget.reports.audit, event)),
                    }
                ),
                operation="CHECKPOINT",
            )
        except BaseException:
            self.failed = True
            raise
        self.event(
            "REQUEST",
            subject,
            approval=approval,
            approval_reference=approval_reference,
            daily_requests={**self.state.daily_requests, day: count + 1},
            requests=self.state.requests + 1,
            usage_unknown=True,
            charged_tokens=self.state.charged_tokens + reserved_tokens,
        )

    def close(self):
        self.store.close()
        if self.ledger:
            self.ledger.close()
