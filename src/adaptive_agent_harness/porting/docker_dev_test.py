"""Explicit Phase12 DEV_TEST grants over existing approvals and SQLite audit."""

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.dev_test import (
    DevDockerLedger,
    DevDockerReservation,
    DevDockerScope,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class DockerDevTestAuthority:
    def __init__(self, scope_file: Path, sha256: str, *, mode="PRODUCTION"):
        if mode != "DEV_TEST":
            raise ValueError("DEV_DOCKER_EXPLICIT_ACTIVATION_REQUIRED")
        raw, _ = read_regular(scope_file.parent, scope_file.name, 131072, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError("DEV_DOCKER_SCOPE_CHANGED")
        self.scope = DevDockerScope.model_validate_json(raw)
        self.sha256 = sha256
        self.active()
        root = self.path(Path(self.scope.test_root))
        if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
            raise ValueError("DEV_DOCKER_PRIVATE_ROOT_REQUIRED")
        self.store = SQLiteHarnessStateStore(root / "docker-dev-test.sqlite")
        state = self.store.load()
        if state is None:
            initial = DevDockerLedger(
                scope_sha256=sha256, parent_ledger_sha256=self.scope.parent_ledger_sha256
            )
            if self.scope.recovery is not None:
                with SQLiteHarnessStateStore(
                    Path(self.scope.parent_ledger), read_only=True
                ) as parent:
                    historical = parent.load()
                if not isinstance(historical, DevDockerLedger):
                    self.store.close()
                    raise ValueError("DEV_DOCKER_RECOVERY_PARENT_INVALID")
                if any(
                    self.scope.operations.get(v.subject_sha256) != v.action
                    for v in historical.reservations
                ):
                    self.store.close()
                    raise ValueError("DEV_DOCKER_RECOVERY_HISTORY_MISSING")
                event = SessionEvent(
                    sequence=len(historical.reports.audit) + 1,
                    kind="OPEN",
                    subject_sha256=sha256,
                )
                initial = initial.model_copy(
                    update={
                        "reservations": historical.reservations,
                        "reports": SessionAudit(audit=(*historical.reports.audit, event)),
                    }
                )
            self.store.save(initial, operation="CHECKPOINT")
        elif not isinstance(state, DevDockerLedger) or state.scope_sha256 != sha256:
            self.store.close()
            raise ValueError("DEV_DOCKER_LEDGER_SCOPE_CHANGED")

    def path(self, path):
        root = Path(self.scope.test_root)
        if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
            raise ValueError("DEV_DOCKER_PATH_ESCAPE")
        no_symlink_ancestors(path)
        return path

    def active(self):
        s = self.scope
        project = Path(__file__).absolute().parents[3]
        root = Path(s.test_root)
        if (
            not root.is_absolute()
            or root.parent != project / "artifacts"
            or not root.name.startswith("phase12-docker-live-")
            or Path(s.fixture_root) != project / "tests/fixtures/parallel_cpu_agent"
            or set(s.source_files) != {"app.py", "workload.json"}
        ):
            raise ValueError("DEV_DOCKER_PATH_SCOPE_INVALID")
        if datetime.now(UTC) >= s.expires_at:
            raise ValueError("DEV_DOCKER_SCOPE_EXPIRED")
        if implementation_hash() != s.implementation_sha256:
            raise ValueError("DEV_DOCKER_IMPLEMENTATION_CHANGED")
        parent = project / "artifacts/phase11-parallel-dev-test-20261020/dev-test-budget.sqlite"
        if s.recovery is not None:
            parent = project / "artifacts/phase12-docker-live-20261021/docker-dev-test.sqlite"
            if root == parent.parent:
                raise ValueError("DEV_DOCKER_RECOVERY_REQUIRES_NEW_ROOT")
        if Path(s.parent_ledger) != parent:
            raise ValueError("DEV_DOCKER_PARENT_LEDGER_INVALID")
        for path, expected in [
            (parent, s.parent_ledger_sha256),
            (Path("/usr/bin/docker"), s.docker_sha256),
        ]:
            raw, _ = read_regular(path.parent, path.name, 32 * 1024**2, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError("DEV_DOCKER_PIN_CHANGED")
        for name, expected in s.source_files.items():
            raw, _ = read_regular(Path(s.fixture_root), name, 65536, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError("DEV_DOCKER_FIXTURE_CHANGED")

    def grant(self, review: dict, action: IntegrationAction) -> IntegrationApproval:
        self.active()
        subject = content_hash(review)
        if self.scope.operations.get(subject) != action.value:
            raise ValueError("DEV_DOCKER_ACTION_SCOPE_MISMATCH")
        self.path(Path(review["output"]))
        kind = review["kind"]
        expected = {
            "BUILD": IntegrationAction.BUILD,
            "CONTAINER": IntegrationAction.EXECUTE,
            "NATIVE": IntegrationAction.EXECUTE,
            "CLEANUP": IntegrationAction.TERMINATE,
            "PACKAGE": IntegrationAction.PACKAGE,
        }
        if kind not in expected or expected[kind] != action:
            raise ValueError("DEV_DOCKER_KIND_INVALID")
        state = self.store.load()
        if subject in {v.subject_sha256 for v in state.reservations}:
            raise ValueError("DEV_DOCKER_DUPLICATE_EXECUTION")
        count = sum(v.kind == kind for v in state.reservations)
        cap = {
            "BUILD": self.scope.max_builds,
            "CONTAINER": self.scope.max_containers,
            "NATIVE": self.scope.max_native,
            "CLEANUP": 43,
            "PACKAGE": 10,
        }[kind]
        if self.scope.recovery is not None:
            cap = {
                "BUILD": self.scope.recovery.max_builds,
                "CONTAINER": self.scope.recovery.max_containers,
                "CLEANUP": self.scope.recovery.max_cleanup,
                "PACKAGE": self.scope.recovery.max_packages,
                # Recovery grants no further native benchmark authority.
                "NATIVE": count,
            }[kind]
        if count >= cap:
            raise ValueError("DEV_DOCKER_BUDGET_EXHAUSTED")
        approval = IntegrationApproval(
            action=action,
            subject_sha256=subject,
            approved_by="DEV_TEST_SCOPE_" + self.sha256,
            expires_at=self.scope.expires_at,
            status="APPROVED",
            review_sha256=self.sha256,
        )
        reservation = DevDockerReservation(
            subject_sha256=subject, action=action.value, kind=kind, approval_id=approval.approval_id
        )
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind="REQUEST",
            subject_sha256=subject,
            approval_reference=approval.approval_id,
            approval_sha256=content_hash(approval.model_dump(mode="json")),
        )
        updated = state.model_copy(
            update={
                "reservations": (*state.reservations, reservation),
                "latest_stage": kind,
                "latest_worker": review.get("workers", state.latest_worker),
                "reports": SessionAudit(audit=(*state.reports.audit, event)),
            }
        )
        self.store.save(updated, operation="CHECKPOINT")
        return approval

    def record(self, approval: IntegrationApproval, receipt: dict) -> None:
        """Append a result hash after an existing durable reservation, once only."""
        state = self.store.load()
        if not any(
            v.approval_id == approval.approval_id and v.subject_sha256 == approval.subject_sha256
            for v in state.reservations
        ):
            raise ValueError("DEV_DOCKER_RECEIPT_UNRESERVED")
        if any(
            e.kind == "RESPONSE" and e.approval_reference == approval.approval_id
            for e in state.reports.audit
        ):
            raise ValueError("DEV_DOCKER_RECEIPT_DUPLICATE")
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind="RESPONSE",
            subject_sha256=approval.subject_sha256,
            approval_reference=approval.approval_id,
            result_sha256=content_hash(receipt),
        )
        self.store.save(
            state.model_copy(
                update={
                    "reports": SessionAudit(audit=(*state.reports.audit, event)),
                    "latest_stage": receipt.get("status", "COMPLETED"),
                    "latest_metric_worker": receipt.get("workers")
                    if receipt.get("guest")
                    else state.latest_metric_worker,
                    "latest_cpu_seconds": (receipt.get("guest") or {}).get(
                        "cpu_seconds", state.latest_cpu_seconds
                    ),
                    "latest_rss_swap_bytes": (receipt.get("guest") or {}).get(
                        "sampled_tree_peak_rss_swap_bytes", state.latest_rss_swap_bytes
                    ),
                }
            ),
            operation="CHECKPOINT",
        )

    @classmethod
    def revise(cls, old_file: Path, old_sha: str, new_file: Path, new_sha: str) -> None:
        """Rebind authorized code/plan fixes without resetting quotas, expiry or history.

        A trusted operator may replace unconsumed operations under the user's existing finite
        development policy. Production actions, resource ceilings and source scope
        cannot be expanded. Old files and their reservations are never rewritten.
        """

        def load(path, digest):
            raw, _ = read_regular(path.parent, path.name, 131072, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("DEV_DOCKER_REVISION_HASH_MISMATCH")
            return DevDockerScope.model_validate_json(raw)

        old, new = load(old_file, old_sha), load(new_file, new_sha)
        excluded = {"implementation_sha256", "operations"}
        if old.model_dump(exclude=excluded) != new.model_dump(exclude=excluded):
            raise ValueError("DEV_DOCKER_REVISION_CANNOT_EXPAND_POLICY")
        candidate = cls.__new__(cls)
        candidate.scope = new
        candidate.active()
        with SQLiteHarnessStateStore(Path(old.test_root) / "docker-dev-test.sqlite") as store:
            state = store.load()
            if not isinstance(state, DevDockerLedger) or state.scope_sha256 != old_sha:
                raise ValueError("DEV_DOCKER_REVISION_LEDGER_MISMATCH")
            if any(new.operations.get(v.subject_sha256) != v.action for v in state.reservations):
                raise ValueError("DEV_DOCKER_REVISION_CANNOT_REMOVE_RESERVATION")
            event = SessionEvent(
                sequence=len(state.reports.audit) + 1, kind="OPEN", subject_sha256=new_sha
            )
            store.save(
                state.model_copy(
                    update={
                        "scope_sha256": new_sha,
                        "reports": SessionAudit(audit=(*state.reports.audit, event)),
                    }
                ),
                operation="CHECKPOINT",
            )
