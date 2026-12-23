"""New exact 23-container authority; inherits append-only chain, never old spending."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, field_validator

from adaptive_agent_harness.contracts.base import SHA256, Contract, content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.contracts.simulation_benchmark import SimulationBenchmarkPlan
from adaptive_agent_harness.orchestration.simulation_incubation import read_bound_json
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.px4_simulation import simulation_requests
from adaptive_agent_harness.runtime.simulation_development import SimulationDevelopmentAuthority
from adaptive_agent_harness.storage.baseline import publish_private_json


class BenchmarkSessionPolicy(Contract):
    review_sha256: SHA256
    review_subject_sha256: SHA256
    expires_at: AwareDatetime
    max_runs: Literal[23] = 23
    max_seconds: Literal[1800] = 1800

    @field_validator("expires_at")
    @classmethod
    def utc_expiry(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class SimulationBenchmarkAuthority(SimulationDevelopmentAuthority):
    """Reserve exact reviewed indices; a pending attempt or safety stop blocks replay."""

    def __init__(
        self,
        path: Path,
        review_path: Path,
        approvals: tuple[IntegrationApproval, ...],
        *,
        create=False,
    ):
        digest = hashlib.sha256(review_path.read_bytes()).hexdigest()
        review = read_bound_json(review_path, digest)
        plan = SimulationBenchmarkPlan.model_validate(review["plan"])
        if (
            datetime.now(UTC) >= datetime.fromisoformat(review["expires_at"])
            or review["implementation_sha256"] != implementation_hash()
        ):
            raise ValueError("BENCHMARK_REVIEW_EXPIRED_OR_IMPLEMENTATION_CHANGED")
        if (
            review.get("operation") != "SIMULATION_CAPTURE_FIXED_REPLAY_ABBA"
            or review.get("plan_sha256") != plan.digest
            or len(review["replay_attempts"]) != 22
        ):
            raise ValueError("BENCHMARK_SESSION_SCOPE_INVALID")
        if len(approvals) != 3 or {a.action for a in approvals} != {
            IntegrationAction.SESSION_OPEN,
            IntegrationAction.EXECUTE,
            IntegrationAction.TERMINATE,
        }:
            raise ValueError("BENCHMARK_SESSION_THREE_GRANTS_REQUIRED")
        for approval in approvals:
            approval.require(approval.action, content_hash(review))
            if approval.review_sha256 != digest:
                raise ValueError("BENCHMARK_SESSION_EXACT_REVIEW_REQUIRED")
        policy_path = path.with_suffix(".policy.json")
        if create:
            now = datetime.now(UTC)
            policy = BenchmarkSessionPolicy(
                review_sha256=digest,
                review_subject_sha256=content_hash(review),
                created_at=now,
                expires_at=min(
                    datetime.fromisoformat(review["expires_at"]),
                    now + timedelta(seconds=1800),
                    *(a.expires_at for a in approvals),
                ),
            )
            publish_private_json(policy_path, policy.model_dump(mode="json"))
        else:
            policy = BenchmarkSessionPolicy.model_validate_json(policy_path.read_bytes())
            if policy.review_sha256 != digest or policy.review_subject_sha256 != content_hash(
                review
            ):
                raise ValueError("BENCHMARK_SESSION_REVIEW_CHANGED")
        self.review, self.plan = review, plan
        super().__init__(path, policy, create=create)

    def reserve(self, *args, **kwargs):
        raise ValueError("BENCHMARK_USE_INDEXED_RESERVATION")

    def bind_capture(self, receipt_path: Path, receipt_sha256: str) -> str:
        state = self.snapshot()
        if (
            state["used"] != 1
            or state["pending"]
            or state["halted"]
            or any(e["kind"] == "BIND_INPUT" for e in state["events"])
        ):
            raise ValueError("BENCHMARK_CAPTURE_BINDING_ORDER")
        record = read_bound_json(receipt_path, receipt_sha256, maximum=4 * 1024**2)
        scope = PX4SimulationSession.model_validate_json(
            Path(self.review["capture"]["scope_path"]).read_bytes()
        )
        settled = [e for e in state["events"] if e["kind"] == "RESULT"]
        if (
            settled[-1]["receipt_sha256"] != receipt_sha256
            or receipt_path != Path(scope.execution_root) / "receipt.json"
            or content_hash(scope.model_dump(mode="json")) != self.review["capture"]["scope_sha256"]
            or not scope.benchmark_support
        ):
            raise ValueError("BENCHMARK_CAPTURE_RECEIPT_NOT_SETTLED")
        from adaptive_agent_harness.contracts.simulation_incubation import SimulationLiveReference
        from adaptive_agent_harness.orchestration.simulation_incubation import inspect_simulation
        from adaptive_agent_harness.orchestration.simulation_live import inspect_fixture_live

        scope_path = Path(self.review["capture"]["scope_path"])
        inspect_fixture_live(
            inspect_simulation(Path(self.review["output_root"]) / "state.sqlite"),
            SimulationLiveReference(
                run_id=scope.run_id,
                scope_path=str(scope_path),
                scope_sha256=hashlib.sha256(scope_path.read_bytes()).hexdigest(),
                receipt_path=str(receipt_path),
                receipt_sha256=receipt_sha256,
            ),
        )
        if (
            record.get("status") != "LIVE_VALIDATED"
            or record.get("first_failure")
            or record.get("cleanup_failure")
            or not record.get("host_observation", {}).get("verified")
            or record.get("scope_sha256") != content_hash(scope.model_dump(mode="json"))
        ):
            raise ValueError("BENCHMARK_CAPTURE_UNVERIFIED")
        captured = record["component_evidence"]["benchmark_input"]
        from adaptive_agent_harness.runtime.simulation_benchmark_entry import validate_capture

        validate_capture(captured)
        if (
            captured.get("fixture_sha256") != self.plan.fixture_sha256
            or not 1 <= len(captured["records"]) <= 1024
            or {r["key"] for r in captured["records"]}
            != {"vehicle_status", "vehicle_local_position", "vehicle_attitude", "battery_status"}
        ):
            raise ValueError("BENCHMARK_CAPTURE_INPUT_INVALID")
        raw = json.dumps(captured, allow_nan=False, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != record["component_evidence"]["benchmark_measurement"].get("capture_sha256"):
            raise ValueError("BENCHMARK_CAPTURE_EXPORT_HASH_CHANGED")
        # Export/config derivation are fixed recipe outputs, never edits to old evidence.
        output = Path(self.review["output_root"])
        target = output / "input/input.json"
        with target.open("xb") as stream:
            stream.write(raw)
        target.chmod(0o444)
        for arm in "AB":
            config = {
                **self.review["deferred_input_binding"]["config_recipes"][arm],
                "input_sha256": digest,
            }
            publish_private_json(output / f"replay-{arm}/benchmark-config.json", config)
            (output / f"replay-{arm}/benchmark-config.json").chmod(0o444)
            (output / f"replay-{arm}").chmod(0o555)
        (output / "input").chmod(0o555)
        self._append(
            {"kind": "BIND_INPUT", "input_sha256": digest, "capture_receipt_sha256": receipt_sha256}
        )
        return digest

    def reserve_index(self, index: int):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            now = datetime.now(UTC)
            if (
                type(index) is not int
                or index != state["used"]
                or index >= 23
                or state["pending"]
                or state["halted"]
                or state["completed"]
            ):
                raise ValueError("BENCHMARK_SESSION_STOPPED_OR_PENDING")
            if (
                now >= self.policy.expires_at
                or self.review["implementation_sha256"] != implementation_hash()
            ):
                raise ValueError("BENCHMARK_SESSION_EXPIRED_OR_IMPLEMENTATION_CHANGED")
            if index == 0:
                scope = PX4SimulationSession.model_validate_json(
                    Path(self.review["capture"]["scope_path"]).read_bytes()
                )
                if (
                    content_hash(scope.model_dump(mode="json"))
                    != self.review["capture"]["scope_sha256"]
                    or scope.profile.local_runtime.image_id != self.plan.image_id
                    or scope.project_root != self.review["project_root"]
                    or scope.implementation_sha256 != self.review["implementation_sha256"]
                ):
                    raise ValueError("BENCHMARK_CAPTURE_SCOPE_CHANGED")
                execute, cleanup = simulation_requests(scope)
                subjects = (scope.model_dump(mode="json"), execute, cleanup)
                run_id = str(scope.run_id)
                budget = 215
            else:
                binding = [e for e in state["events"] if e["kind"] == "BIND_INPUT"]
                if len(binding) != 1:
                    raise ValueError("BENCHMARK_INPUT_NOT_BOUND")
                attempt = self.review["replay_attempts"][index - 1]
                execute = {**attempt, "input_sha256": binding[0]["input_sha256"]}
                subjects = (
                    execute,
                    execute,
                    {"run_id": attempt["run_id"], "output": attempt["output"]},
                )
                run_id = attempt["run_id"]
                budget = 40
            if (self.policy.expires_at - now).total_seconds() < budget:
                raise ValueError("BENCHMARK_TIME_INSUFFICIENT")
            grants = {
                key: IntegrationApproval(
                    action=action,
                    subject_sha256=content_hash(subject),
                    approved_by="EXPLICIT_USER_BENCHMARK_SESSION:" + self.policy.review_sha256,
                    status="APPROVED",
                    review_sha256=self.policy.review_sha256,
                    expires_at=self.policy.expires_at,
                )
                for key, action, subject in zip(
                    ("session_approval", "execute_approval", "cleanup_approval"),
                    ("SESSION_OPEN", "EXECUTE_AGENT", "TERMINATE_AGENT"),
                    subjects,
                    strict=True,
                )
            }
            self._append(
                {
                    "kind": "RESERVE",
                    "run_id": run_id,
                    "index": index,
                    "at": now.isoformat(),
                    "grants": {k: v.model_dump(mode="json") for k, v in grants.items()},
                }
            )
            self.db.execute("COMMIT")
            return grants
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
