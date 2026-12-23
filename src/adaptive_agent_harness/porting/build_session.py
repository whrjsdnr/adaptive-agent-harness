"""Scoped, durable Personal build retries over existing approvals and SQLite."""

import hashlib
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.build_session import (
    DevBuildAttempt,
    DevBuildCompletion,
    DevBuildSessionLedger,
    DevBuildSessionScope,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.px4_runtime_image import (
    LOCAL_BASE_REFERENCE,
    runtime_context_inventory,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

REPAIRABLE = frozenset(
    {
        "CMAKE_CONFIGURE_ERROR",
        "BUILD_SCRIPT_ERROR",
        "BUILDKIT_SESSION_UNAVAILABLE",
        "LOCAL_BASE_RESOLUTION",
        "LOCAL_PATH_ERROR",
        "TEST_FAILED",
    }
)


class BuildSessionAuthority:
    """One private SQLite owner; a fresh approved SESSION_OPEN activates a scope."""

    def __init__(
        self,
        scope: DevBuildSessionScope,
        approval: IntegrationApproval,
        *,
        mode="PRODUCTION",
        clock=time.monotonic,
        now=None,
    ):
        if mode != "DEV_TEST":
            raise ValueError("DEV_BUILD_SESSION_EXPLICIT_ACTIVATION_REQUIRED")
        self.scope = DevBuildSessionScope.model_validate(scope)
        self.approval, self.clock = approval, clock
        self.now = now or (lambda: datetime.now(UTC))
        self.digest = content_hash(self.scope.model_dump(mode="json"))
        self.boot = UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip())
        self._active()
        root = self._path(Path(self.scope.test_root))
        if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
            raise ValueError("DEV_BUILD_SESSION_PRIVATE_ROOT_REQUIRED")
        self.store = SQLiteHarnessStateStore(root / "build-session.sqlite")
        try:
            state = self.store.load()
            if state is None:
                state = DevBuildSessionLedger(
                    scope_sha256=self.digest,
                    session_approval_id=approval.approval_id,
                    opened_at=self.now(),
                    opened_monotonic=clock(),
                    boot_id=self.boot,
                )
                self._save(state, "OPEN", self.digest)
            elif (
                not isinstance(state, DevBuildSessionLedger)
                or state.scope_sha256 != self.digest
                or state.session_approval_id != approval.approval_id
            ):
                raise ValueError("DEV_BUILD_SESSION_LEDGER_MISMATCH")
        except BaseException:
            self.store.close()
            raise

    def _active(self):
        self.approval.require(IntegrationAction.SESSION_OPEN, self.digest, now=self.now())
        s = self.scope
        if self.now() >= s.expires_at:
            raise ValueError("DEV_BUILD_SESSION_EXPIRED")
        project, root, context = map(Path, (s.project_root, s.test_root, s.context_root))
        for path in (project, root, context):
            no_symlink_ancestors(path)
            if not path.is_absolute() or ".." in path.parts or not path.is_dir():
                raise ValueError("DEV_BUILD_SESSION_PATH_INVALID")
        if root.parent != project / "artifacts" or not context.is_relative_to(
            project / "artifacts"
        ):
            raise ValueError("DEV_BUILD_SESSION_PROJECT_ESCAPE")
        raw, _ = read_regular(Path("/usr/bin"), "docker", 32 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != s.docker_sha256:
            raise ValueError("DEV_BUILD_SESSION_DOCKER_CHANGED")

    def _path(self, path):
        root = Path(self.scope.test_root)
        no_symlink_ancestors(path)
        if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
            raise ValueError("DEV_BUILD_SESSION_OUTPUT_ESCAPE")
        return path

    def _save(self, state, kind, subject):
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1, kind=kind, subject_sha256=subject
        )
        state = state.model_copy(
            update={"reports": SessionAudit(audit=(*state.reports.audit, event))}
        )
        self.store.save(state, operation="CHECKPOINT")
        return state

    def _remaining(self, state):
        if self.boot != state.boot_id or self.clock() < state.opened_monotonic:
            raise ValueError("DEV_BUILD_SESSION_CLOCK_CHANGED")
        return min(
            self.scope.session_seconds - (self.clock() - state.opened_monotonic),
            (min(self.scope.expires_at, self.approval.expires_at) - self.now()).total_seconds(),
            self.scope.session_seconds - (self.now() - state.opened_at).total_seconds(),
        )

    def reserve(self, plan: dict) -> IntegrationApproval:
        """Validate invariant inputs; bind changed implementation/recipe to this attempt only."""
        self._active()
        if self.scope.buildx_path is not None and (
            plan.get("buildx_sha256") != self.scope.buildx_sha256
            or plan.get("base_oci_root") != self.scope.base_oci_root
        ):
            raise ValueError("DEV_BUILD_SESSION_CLIENT_SCOPE_MISMATCH")
        state = self.store.load()
        if state.halted or any(a.completion is None for a in state.attempts):
            raise ValueError("DEV_BUILD_SESSION_HALTED_OR_UNSETTLED")
        for previous in state.attempts:
            raw, _ = read_regular(
                Path(previous.output_root), "receipt.json", 2**20, reject_hardlinks=True
            )
            if hashlib.sha256(raw).hexdigest() != previous.completion.receipt_sha256:
                self._save(
                    state.model_copy(update={"halted": "PRIOR_RECEIPT_CHANGED"}),
                    "ERROR",
                    previous.completion.receipt_sha256,
                )
                raise ValueError("DEV_BUILD_SESSION_PRIOR_RECEIPT_CHANGED")
        if len(state.attempts) >= self.scope.max_builds:
            raise ValueError("DEV_BUILD_SESSION_BUDGET_EXHAUSTED")
        if self._remaining(state) < self.scope.watchdog.build_seconds + 10:
            raise ValueError("DEV_BUILD_SESSION_INSUFFICIENT_TIME")
        run = UUID(plan["run_id"])
        output = self._path(Path(plan["output_root"]))
        if output != Path(self.scope.test_root) / str(run) or output.exists():
            raise ValueError("DEV_BUILD_SESSION_OUTPUT_EXISTS_OR_INVALID")
        if any(a.run_id == run for a in state.attempts):
            raise ValueError("DEV_BUILD_SESSION_DUPLICATE_RUN")
        if (
            plan.get("kind") != "PX4_RUNTIME_COPY_ONLY"
            or plan.get("execution_mode") != "DEV_TEST"
            or plan.get("network") != "none"
            or plan.get("downloads") is not False
            or plan.get("max_containers") != 0
            or plan.get("max_builds") != 1
            or plan.get("context_root") != self.scope.context_root
            or plan.get("base_image_id") != "sha256:" + self.scope.base_image_id
            or re.fullmatch(LOCAL_BASE_REFERENCE, plan.get("base_reference", "")) is None
            or plan["base_reference"].split("@", 1)[1] != "sha256:" + self.scope.base_image_id
            or plan.get("image_labels", {}).get("org.adaptive-harness.px4.assembly_run") != str(run)
            or plan.get("build_seconds") != self.scope.watchdog.build_seconds
            or not 0
            < plan.get("total_seconds", 0)
            <= min(self.scope.watchdog.total_seconds, self._remaining(state))
            or plan.get("image_labels", {}).get("org.adaptive-harness.px4.bundle")
            != self.scope.bundle_manifest_sha256
            or plan.get("watchdog_policy_sha256")
            != content_hash(self.scope.watchdog.model_dump(mode="json"))
        ):
            raise ValueError("DEV_BUILD_SESSION_SCOPE_EXCEEDED")
        context = Path(self.scope.context_root)
        inventory = runtime_context_inventory(context)
        if (
            content_hash({k: v for k, v in inventory.items() if k != "Dockerfile.runtime"})
            != self.scope.payload_sha256
        ):
            raise ValueError("DEV_BUILD_SESSION_PAYLOAD_CHANGED")
        recipe, _ = read_regular(context, "Dockerfile.runtime", 65536, reject_hardlinks=True)
        lines = recipe.decode().splitlines()
        expected_from = "FROM " + plan["base_reference"]
        if (
            not lines
            or lines[0] != expected_from
            or any(
                not line.strip()
                or "\\" in line
                or line.split()[0]
                not in {"FROM", "COPY", "ENV", "USER", "WORKDIR", "ENTRYPOINT", "CMD"}
                for line in lines
            )
            or sum(line.split()[0] == "FROM" for line in lines) != 1
        ):
            raise ValueError("DEV_BUILD_SESSION_COPY_ONLY_REQUIRED")
        for line in lines:
            if line.split()[0] in {"ENTRYPOINT", "CMD"} and line.split(maxsplit=1)[-1] != "[]":
                raise ValueError("DEV_BUILD_SESSION_ENTRYPOINT_DENIED")
            if line.split()[0] == "COPY":
                parts = line.split()[1:]
                if parts and parts[0] == "--chown=0:0":
                    parts = parts[1:]
                if (
                    len(parts) != 2
                    or parts[0].startswith(("-", "/"))
                    or "://" in parts[0]
                    or ".." in Path(parts[0]).parts
                ):
                    raise ValueError("DEV_BUILD_SESSION_COPY_SOURCE_DENIED")
        if (
            plan.get("context_sha256") != content_hash(inventory)
            or plan.get("recipe_sha256") != hashlib.sha256(recipe).hexdigest()
        ):
            raise ValueError("DEV_BUILD_SESSION_INPUT_HASH_MISMATCH")
        subject = content_hash(plan)
        approval = IntegrationApproval(
            action=IntegrationAction.BUILD,
            subject_sha256=subject,
            status="APPROVED",
            approved_by="DEV_TEST_BUILD_SESSION_" + str(self.scope.session_id),
            review_sha256=self.digest,
            expires_at=min(
                self.scope.expires_at,
                self.approval.expires_at,
                self.now() + timedelta(seconds=self._remaining(state)),
            ),
        )
        attempt = DevBuildAttempt(
            run_id=run,
            subject_sha256=subject,
            implementation_sha256=implementation_hash(),
            input_sha256=content_hash(inventory),
            output_root=str(output),
            deadline_monotonic=self.clock() + min(plan["total_seconds"], self._remaining(state)),
            approval_id=approval.approval_id,
        )
        self._save(
            state.model_copy(update={"attempts": (*state.attempts, attempt)}), "REQUEST", subject
        )
        return approval

    def settle(
        self, run_id: UUID, completion: DevBuildCompletion, receipt: Path
    ) -> DevBuildSessionLedger:
        """Settlement remains allowed after expiry, but never issues more execution authority."""
        completion = DevBuildCompletion.model_validate(completion)
        state = self.store.load()
        attempt = next((a for a in state.attempts if a.run_id == run_id), None)
        if attempt is None or attempt.completion is not None:
            raise ValueError("DEV_BUILD_SESSION_SETTLEMENT_INVALID")
        receipt = self._path(Path(receipt))
        if receipt != Path(attempt.output_root) / "receipt.json":
            raise ValueError("DEV_BUILD_SESSION_RECEIPT_SCOPE_INVALID")
        raw, _ = read_regular(receipt.parent, receipt.name, 2**20, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != completion.receipt_sha256:
            raise ValueError("DEV_BUILD_SESSION_RECEIPT_CHANGED")
        safe = (
            all(
                (
                    completion.terminated,
                    completion.cleanup_verified,
                    completion.evidence_preserved,
                    completion.safety_verified,
                    completion.integrity_verified,
                    completion.ownership_verified,
                )
            )
            and not completion.external_work
        )
        repeated = completion.error_fingerprint is not None and any(
            a.completion and a.completion.error_fingerprint == completion.error_fingerprint
            for a in state.attempts
        )
        halt = None
        try:
            within_deadline = (
                self._remaining(state) > 0 and self.clock() <= attempt.deadline_monotonic
            )
        except ValueError:
            within_deadline = False
        if not within_deadline:
            halt = "SESSION_OR_OPERATION_DEADLINE"
        elif not safe:
            halt = "SAFETY_OR_CLEANUP_OR_EVIDENCE_FAILED"
        elif completion.status == "SUCCESS":
            halt = "COMPLETED"
        elif repeated:
            halt = "REPEATED_ERROR"
        elif completion.failure_code not in REPAIRABLE:
            halt = "NON_REPAIRABLE_FAILURE"
        updated = tuple(
            a.model_copy(update={"completion": completion}) if a.run_id == run_id else a
            for a in state.attempts
        )
        return self._save(
            state.model_copy(update={"attempts": updated, "halted": halt}),
            "RESPONSE",
            completion.receipt_sha256,
        )

    def close(self) -> None:
        self.store.close()


def run_build_session(
    authority: BuildSessionAuthority,
    prepare: Callable[[], dict],
    execute: Callable[[dict, IntegrationApproval, float], tuple[DevBuildCompletion, Path]],
    repair: Callable[[str], None],
    *,
    preflight: Callable[[], None],
) -> DevBuildSessionLedger:
    """Injected existing Runner port; no shell, downloads or implicit transport fallback."""
    while True:
        # A missing local-only session-capable backend must block before reserving a build.
        preflight()
        plan = prepare()
        approval = authority.reserve(plan)
        deadline = authority.store.load().attempts[-1].deadline_monotonic
        try:
            completion, receipt = execute(plan, approval, deadline)
        except BaseException:
            # The durable pending reservation blocks all further execution, including resume.
            raise
        state = authority.settle(UUID(plan["run_id"]), completion, receipt)
        if state.halted:
            return state
        repair(completion.failure_code)


def require_local_session_backend(
    *, session_active: bool, local_base_verified: bool, registry_deny_enforced: bool
) -> None:
    """Admission gate, not a session implementation or evidence of successful resolution.

    The current raw Engine upload has no session provider and cannot pass this gate.
    A future adapter must supply observed readiness and deny registry fallback.
    """
    if not (session_active and local_base_verified and registry_deny_enforced):
        raise ValueError("LOCAL_ONLY_BUILDKIT_SESSION_BACKEND_NOT_READY")


class BridgeGoalAuthority:
    """Bridge goal delegation over the existing append-only SQLite authority chain.

    Exact master approval authorizes bounded changed attempts, not arbitrary commands.
    This class never calls Docker. An unsettled/protection-stopped attempt cannot resume.
    """

    def __init__(self, review_path, review_sha256, approvals, *, create=False):
        import json

        from adaptive_agent_harness.contracts.build_session import BridgeGoalSessionScope
        from adaptive_agent_harness.runtime.simulation_development import (
            SimulationDevelopmentAuthority,
        )

        raw = read_regular(
            review_path.parent, review_path.name, 4 * 1024**2, reject_hardlinks=True
        )[0]
        if hashlib.sha256(raw).hexdigest() != review_sha256:
            raise ValueError("BRIDGE_GOAL_EXACT_REVIEW_REQUIRED")
        data = json.loads(raw)
        self.scope = BridgeGoalSessionScope.model_validate(data["scope"])
        self.review_sha256 = review_sha256
        grants = [IntegrationApproval.model_validate(x) for x in approvals]
        actions = {"SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"}
        if (
            len(grants) != 4
            or {x.action.value for x in grants} != actions
            or len({x.approval_id for x in grants}) != 4
        ):
            raise ValueError("BRIDGE_GOAL_FOUR_GRANTS_REQUIRED")
        now = datetime.now(UTC)
        for grant in grants:
            grant.require(grant.action, content_hash(data["scope"]), now=now)
            if grant.review_sha256 != review_sha256 or grant.expires_at > self.scope.expires_at:
                raise ValueError("BRIDGE_GOAL_GRANT_REVIEW_MISMATCH")
        self.deadline = min(self.scope.expires_at, *(x.expires_at for x in grants))
        if now >= self.deadline:
            raise ValueError("BRIDGE_GOAL_EXPIRED")
        self.check_inputs()
        root = Path(self.scope.output_root)
        no_symlink_ancestors(root)
        if (
            root != review_path.absolute().parent
            or root.stat().st_uid != os.getuid()
            or root.stat().st_mode & 0o077
        ):
            raise ValueError("BRIDGE_GOAL_PRIVATE_OUTPUT_REQUIRED")
        marker = root / "session-activation.json"
        if create:
            # A lost/deleted SQLite file cannot reset an already consumed delegation.
            with marker.open("x") as stream:
                json.dump(
                    {"review_sha256": review_sha256, "session_id": str(self.scope.session_id)},
                    stream,
                )
                stream.flush()
                os.fsync(stream.fileno())
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        elif (
            not marker.is_file()
            or json.loads(marker.read_bytes()).get("review_sha256") != review_sha256
        ):
            raise ValueError("BRIDGE_GOAL_ACTIVATION_MARKER_CHANGED")
        # OPEN freezes the scope and master grants. Reopening must match all original bytes.
        from types import SimpleNamespace

        policy = {
            "scope": data["scope"],
            "review_sha256": review_sha256,
            "approvals": [g.model_dump(mode="json") for g in grants],
        }

        class Policy(SimpleNamespace):
            def model_dump(self, **_):
                return policy

        self.chain = SimulationDevelopmentAuthority(
            root / "authority.sqlite", Policy(), create=create
        )
        self.db = self.chain.db
        if create:
            self.chain._append(
                {
                    "kind": "CLOCK",
                    "opened_at": now.isoformat(),
                    "boot_id": str(Path("/proc/sys/kernel/random/boot_id").read_text().strip()),
                    "monotonic": time.monotonic(),
                }
            )

    def close(self):
        self.chain.close()

    def check_inputs(self):
        for name, digest in {**self.scope.immutable_files, **self.scope.parent_records}.items():
            path = Path(name)
            no_symlink_ancestors(path)
            raw, _ = read_regular(path.parent, path.name, 64 * 1024**2, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("BRIDGE_GOAL_PROTECTED_INPUT_CHANGED:" + name)
        source = Path(self.scope.project_root) / "src/adaptive_agent_harness"
        if source.exists():
            expected = {
                p
                for p in (*self.scope.immutable_files, *self.scope.mutable_files)
                if Path(p).is_relative_to(source)
            }
            if {str(p) for p in source.rglob("*.py")} != expected:
                raise ValueError("BRIDGE_GOAL_UNREVIEWED_SOURCE_FILESET")

    def snapshot(self):
        return self.chain.snapshot()

    def reserve_attempt(self, review_path, review_sha256, *, rationale, regression_path):
        import json

        from scripts.prepare_bridge_runtime_review import validate_review

        try:
            self.check_inputs()
        except BaseException:
            self.chain._append(
                {"kind": "HALT", "reason": "PROTECTED_INPUT_OR_SOURCE_FILESET_CHANGED"}
            )
            raise
        review = validate_review(review_path, review_sha256)
        s = review["scope"]
        regression = Path(regression_path)
        no_symlink_ancestors(regression)
        check = json.loads(
            read_regular(regression.parent, regression.name, 1024**2, reject_hardlinks=True)[0]
        )
        revision = content_hash(
            {
                p: hashlib.sha256(
                    read_regular(Path(p).parent, Path(p).name, 4 * 1024**2, reject_hardlinks=True)[
                        0
                    ]
                ).hexdigest()
                for p in self.scope.mutable_files
            }
        )
        if (
            check.get("revision_sha256") != revision
            or check.get("passed", 0) < 1
            or not all(
                check.get(k) is True for k in ["ruff", "format", "diff", "offline_preflight"]
            )
        ):
            raise ValueError("BRIDGE_GOAL_CURRENT_REGRESSION_REQUIRED")
        if not rationale.strip():
            raise ValueError("BRIDGE_GOAL_ANALYSIS_REQUIRED")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            for event in state["events"]:
                if event["kind"] == "RECEIPT_PIN":
                    path = Path(event["path"])
                    if (
                        hashlib.sha256(
                            read_regular(
                                path.parent, path.name, 4 * 1024**2, reject_hardlinks=True
                            )[0]
                        ).hexdigest()
                        != event["sha256"]
                    ):
                        raise ValueError("BRIDGE_GOAL_PRIOR_RECEIPT_CHANGED")
            now = datetime.now(UTC)
            clock = next(x for x in state["events"] if x["kind"] == "CLOCK")
            if (
                str(Path("/proc/sys/kernel/random/boot_id").read_text().strip()) != clock["boot_id"]
                or time.monotonic() < clock["monotonic"]
            ):
                raise ValueError("BRIDGE_GOAL_CLOCK_CHANGED")
            remaining = min(
                (self.deadline - now).total_seconds(),
                self.scope.session_seconds - (time.monotonic() - clock["monotonic"]),
                self.scope.session_seconds
                - (now - datetime.fromisoformat(clock["opened_at"])).total_seconds(),
            )
            if state["pending"] or state["halted"] or state["completed"] or remaining <= 0:
                raise ValueError("BRIDGE_GOAL_STOPPED_PENDING_OR_EXPIRED")
            starts = [x for x in state["events"] if x["kind"] == "RESERVE"]
            if (
                len(starts) >= self.scope.max_image_attempts
                or len(starts) >= self.scope.max_ABI_probes
            ):
                raise ValueError("BRIDGE_GOAL_BUDGET_EXHAUSTED")
            export = not bool(s.get("existing_source_layout") or s.get("verified_archive"))
            if export and sum(x["export_reserved"] for x in starts) >= self.scope.max_exports:
                raise ValueError("BRIDGE_GOAL_EXPORT_BUDGET_EXHAUSTED")
            archive = s.get("verified_archive")
            if self.scope.input_archive_proof is not None:
                if (
                    not archive
                    or archive.get("proof_path") != self.scope.input_archive_proof
                    or archive.get("proof_sha256")
                    != self.scope.immutable_files[self.scope.input_archive_proof]
                ):
                    raise ValueError("BRIDGE_GOAL_ATTEMPT_OUTSIDE_SCOPE")
            elif archive:
                raise ValueError("BRIDGE_GOAL_ATTEMPT_OUTSIDE_SCOPE")
            load_artifact = s.get("verified_load_artifact")
            if self.scope.input_load_artifact_proof is not None:
                expected = {
                    "proof_path": self.scope.input_load_artifact_proof,
                    "proof_sha256": self.scope.immutable_files[
                        self.scope.input_load_artifact_proof
                    ],
                }
                if load_artifact != expected or s.get(
                    "load_memory_policy"
                ) != self.scope.load_memory_policy.model_dump(mode="json"):
                    raise ValueError("BRIDGE_GOAL_ATTEMPT_OUTSIDE_SCOPE")
                proof = json.loads(Path(expected["proof_path"]).read_bytes())
                docker = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
                if (
                    s["commands"]["load_repaired"]
                    != docker + ["image", "load", "--input", proof["archive"]]
                    or s["commands"]["derived_inspect"]
                    != docker + ["image", "inspect", proof["artifact_tag"]]
                    or s["image_tag"] != proof["artifact_tag"]
                ):
                    raise ValueError("BRIDGE_GOAL_ATTEMPT_OUTSIDE_SCOPE")
            elif load_artifact or s.get("load_memory_policy"):
                raise ValueError("BRIDGE_GOAL_ATTEMPT_OUTSIDE_SCOPE")
            if starts and (
                starts[-1]["revision_sha256"] == revision or starts[-1]["rationale"] == rationale
            ):
                raise ValueError("BRIDGE_GOAL_NEW_ANALYSIS_AND_CODE_REQUIRED")
            if (
                s["operation"] != "BRIDGE_EXISTING_LAYER_CONFIG_RECOVERY_ABI"
                or s["base_image_id"] != self.scope.base_image_id
                or s["source_image_id"] != self.scope.source_image_id
                or s["lock_sha256"] != self.scope.lock_sha256
                or s["acquisition"]["requests_maximum"] != 0
                or s["maximum_install_containers"] != 0
                or s["maximum_session_seconds"] > remaining
                or not Path(s["execution_root"]).is_relative_to(Path(self.scope.output_root))
                or s.get("goal_session_id") != str(self.scope.session_id)
                or s.get("goal_review_sha256") != self.review_sha256
                or not s.get("audit_durability_policy")
                or s["resource_policy"].get("total_seconds") != 5400
            ):
                raise ValueError("BRIDGE_GOAL_ATTEMPT_OUTSIDE_SCOPE")
            grants = [
                IntegrationApproval(
                    action=a,
                    subject_sha256=review["scope_sha256"],
                    approved_by="EXPLICIT_BRIDGE_GOAL:" + str(self.scope.session_id),
                    expires_at=min(self.deadline, datetime.fromisoformat(s["expires_at"])),
                    status="APPROVED",
                    review_sha256=review_sha256,
                ).model_dump(mode="json")
                for a in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
            ]
            self.chain._append(
                {
                    "kind": "RESERVE",
                    "run_id": s["run_id"],
                    "review_sha256": review_sha256,
                    "revision_sha256": revision,
                    "rationale": rationale,
                    "export_reserved": export,
                    "regression_sha256": hashlib.sha256(regression.read_bytes()).hexdigest(),
                    "grants": grants,
                    "at": now.isoformat(),
                }
            )
            self.db.execute("COMMIT")
            return grants
        except BaseException as error:
            self.db.execute("ROLLBACK")
            if any(
                code in str(error)
                for code in ["PRIOR_RECEIPT_CHANGED", "OUTSIDE_SCOPE", "CLOCK_CHANGED"]
            ):
                self.chain._append({"kind": "HALT", "reason": str(error)})
            raise

    def settle_attempt(self, execution_root):
        import json

        root = Path(execution_root)
        no_symlink_ancestors(root)
        if not root.is_absolute() or not root.is_relative_to(Path(self.scope.output_root)):
            raise ValueError("BRIDGE_GOAL_EXECUTION_OUTPUT_ESCAPE")
        report = json.loads(
            read_regular(root, "final-report.json", 4 * 1024**2, reject_hardlinks=True)[0]
        )
        receipt = json.loads(
            read_regular(root, "receipt.json", 4 * 1024**2, reject_hardlinks=True)[0]
        )
        digest = hashlib.sha256((root / "receipt.json").read_bytes()).hexdigest()
        state = self.snapshot()
        last = [e for e in state["events"] if e["kind"] == "RESERVE"][-1]
        if receipt["run_id"] != last["run_id"] or receipt["review_sha256"] != last["review_sha256"]:
            raise ValueError("BRIDGE_GOAL_RECEIPT_SCOPE")
        protected = bool(
            report.get("secondary_errors")
            or not receipt["audit"].get("drained")
            or not (report.get("separate_process_restore") or {}).get("verified")
            or report.get("cleanup", {}).get("owned_remaining") != 0
        )
        reason = (report.get("first_failure") or {}).get("reason", "")
        repairable = (
            "BRIDGE_GUEST_EXIT",
            "BRIDGE_DERIVED_RUNTIME_CONFIGURATION_CHANGED",
            "BRIDGE_UNREVIEWED_IMAGE_CONFIGURATION_CHANGE",
            "BRIDGE_CONFIG_",
            "OCI_PACK_",
            "BRIDGE_ABI_RESULT_",
        )
        if report["status"] != "COMPLETED" and not any(code in reason for code in repairable):
            protected = True
        if any(
            code in reason
            for code in [
                "AUDIT",
                "OOM",
                "PRESSURE",
                "OWNERSHIP",
                "HASH",
                "INTEGRITY",
                "SHA_",
                "SOURCE_IDENTITY",
                "LINEAGE",
                "FOREIGN",
                "DRAIN",
            ]
        ):
            protected = True
        self.chain.settle(
            last["run_id"],
            receipt_sha256=digest,
            safety_failure="PROTECTION_OR_UNKNOWN_FAILURE" if protected else None,
        )
        self.chain._append(
            {"kind": "RECEIPT_PIN", "path": str(root / "receipt.json"), "sha256": digest}
        )
        if report["status"] == "COMPLETED" and not protected:
            self.chain.complete(digest)
        return {"protected_stop": protected, "status": report["status"], "receipt_sha256": digest}


def restore_bridge_goal_ledger(path: Path, review_sha256: str) -> dict:
    """Read-only completion proof; never constructs/resumes any runtime authority."""
    import json
    import sqlite3

    no_symlink_ancestors(path)
    previous = "0" * 64
    events = []
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        for seq, raw, prior, digest in db.execute(
            "SELECT seq,payload,previous,digest FROM events ORDER BY seq"
        ):
            if (
                seq != len(events) + 1
                or previous != prior
                or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
            ):
                raise ValueError("BRIDGE_GOAL_RESTORE_CHAIN_FAILED")
            events.append(json.loads(raw))
            previous = digest
    finally:
        db.close()
    if not events or events[0]["policy"]["review_sha256"] != review_sha256:
        raise ValueError("BRIDGE_GOAL_RESTORE_SCOPE_FAILED")
    if any(x["kind"] == "HALT" for x in events) or events[-1]["kind"] != "COMPLETE":
        raise ValueError("BRIDGE_GOAL_RESTORE_NOT_COMPLETE")
    starts = [x for x in events if x["kind"] == "RESERVE"]
    results = [x for x in events if x["kind"] == "RESULT"]
    pins = [x for x in events if x["kind"] == "RECEIPT_PIN"]
    if not starts or len(starts) != len(results) or len(pins) != len(results):
        raise ValueError("BRIDGE_GOAL_RESTORE_UNSETTLED")
    for pin in pins:
        receipt = Path(pin["path"])
        if (
            hashlib.sha256(
                read_regular(receipt.parent, receipt.name, 4 * 1024**2, reject_hardlinks=True)[0]
            ).hexdigest()
            != pin["sha256"]
        ):
            raise ValueError("BRIDGE_GOAL_RESTORE_RECEIPT_CHANGED")
    return {
        "verified": True,
        "read_only": True,
        "events": len(events),
        "attempts": len(starts),
        "head": previous,
        "review_sha256": review_sha256,
    }
