"""Exact generated-package execution through existing simulation/resource adapters."""

import copy
import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from adaptive_agent_harness.contracts.base import SHA256, content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval, OnboardedAgent
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.simulation_incubation import (
    checkpoint_simulation,
    inspect_simulation,
    prepare_simulation_incubation,
    read_bound_json,
)
from adaptive_agent_harness.orchestration.simulation_live import attach_fixture_live
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.px4_simulation import (
    PX4SimulationDockerCLI,
    run_simulation,
    verify_support,
)
from adaptive_agent_harness.runtime.simulation_development import (
    SimulationDevelopmentAuthority,
    SimulationDevelopmentPolicy,
)
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class StandaloneSessionPolicy(SimulationDevelopmentPolicy):
    max_runs: Literal[1] = 1
    max_seconds: Literal[900] = 900
    container_seconds: Literal[150] = 150
    review_sha256: SHA256
    review_subject_sha256: SHA256


class StandaloneDockerCLI(PX4SimulationDockerCLI):
    def __init__(self, scope, review):
        super().__init__(scope)
        self.review = review
        self.record = OnboardedAgent.model_validate(
            read_bound_json(Path(review["registration_path"]), review["registration_sha256"])
        )
        package = Path(self.record.package_directory)
        if (
            not scope.standalone_support
            or scope.benchmark_support
            or scope.specification != self.record.specification
            or scope.support_root != str(package / "harness")
            or content_hash(scope.model_dump(mode="json")) != review["scope_sha256"]
        ):
            raise ValueError("STANDALONE_SCOPE_PACKAGE_MISMATCH")
        self.mounts = {
            "/opt/agent": str(package / "agent"),
            "/opt/harness-package": str(package),
            "/opt/aah-tools": review["tools_root"],
        }
        self.additional_labels.update(
            {
                "org.adaptive-harness.generated-harness": str(self.record.context.harness_id),
                "org.adaptive-harness.generated-package": self.record.context.package_sha256,
            }
        )
        self.verify_inputs()

    def verify_inputs(self):
        verify_support(self.scope)
        verify_onboarding(PortingManager(), self.record)
        package = Path(self.record.package_directory)
        from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder

        manifest = ContainerHarnessBuilder().verify(package)
        for entry in manifest.files:
            read_regular(package, entry.path, 16 * 1024**2, reject_hardlinks=True)
        tools = Path(self.review["tools_root"])
        no_symlink_ancestors(tools)
        if set(p.name for p in tools.iterdir()) != {"gz"}:
            raise ValueError("STANDALONE_TOOLS_SET_CHANGED")
        raw, mode = read_regular(tools, "gz", 65536, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != self.review["tool_sha256"] or mode != 0o555:
            raise ValueError("STANDALONE_TOOL_CHANGED")

    def create_arguments(self, name, image, spec, environment):
        self.verify_inputs()
        args = super().create_arguments(name, image, spec, environment)
        extra = []
        for destination, source in self.mounts.items():
            extra.extend(["--mount", f"type=bind,src={source},dst={destination},readonly"])
        pos = args.index(image)
        args[pos:pos] = extra
        if (
            self.review.get("exact_create_argv") is not None
            and args != self.review["exact_create_argv"]
        ):
            raise ValueError("STANDALONE_EXACT_COMMAND_CHANGED")
        return args

    def owned(self):
        data = super().owned()
        labels = data["Config"]["Labels"]
        if any(labels.get(key) != value for key, value in self.additional_labels.items()):
            raise ValueError("STANDALONE_HARNESS_LABEL_CHANGED")
        return data

    def verify_policy(self, name, spec):
        self.verify_inputs()
        data = self.owned()
        binds = [m for m in data.get("Mounts", []) if m.get("Type") == "bind"]
        expected = {**self.mounts, "/opt/harness": self.scope.support_root}
        if (
            len(binds) != 4
            or {m.get("Destination"): m.get("Source") for m in binds} != expected
            or any(m.get("RW") is not False for m in binds)
        ):
            raise ValueError("STANDALONE_READONLY_MOUNTS_CHANGED")
        view = copy.deepcopy(data)
        view["Mounts"] = [m for m in view["Mounts"] if m.get("Destination") not in self.mounts]
        self.verify_policy_snapshot(name, spec, view)


def validate_standalone(receipt, runtime):
    record = runtime.record
    runtime.verify_inputs()
    evidence = receipt["component_evidence"]["standalone"]
    child = evidence["agent"]
    package = Path(record.package_directory)
    binding = json.loads((package / "harness/agent-binding.json").read_bytes())
    kernel = child["kernel_limits"]
    cpu = kernel["cpu.max"].split()
    actual = receipt["container_state"]["Config"]
    if (
        receipt["status"] != "LIVE_VALIDATED"
        or receipt.get("audit_failure")
        or evidence["harness_id"] != str(record.context.harness_id)
        or evidence["container_argv"] != list(record.specification.argv)
        or [*actual["Entrypoint"], *(actual.get("Cmd") or [])] != list(record.specification.argv)
        or evidence["package_manifest_sha256"] != record.context.package_sha256
        or evidence["specification_file_sha256"]
        != hashlib.sha256((package / "harness.yaml").read_bytes()).hexdigest()
        or evidence["binding_sha256"]
        != hashlib.sha256((package / "harness/agent-binding.json").read_bytes()).hexdigest()
        or child["argv"] != binding["argv"]
        or child["source_files"] != record.agent.source.file_hashes
        or child["exit_code"] != 0
        or child["timeout"]
        or not child["child_reaped"]
        or child["final_cpu_seconds"] < 0
        or child["lifetime_rss_swap_bytes"] is None
        or len(cpu) != 2
        or cpu[0] == "max"
        or int(cpu[0]) / int(cpu[1]) != 2
        or kernel["memory.max"] != str(3 * 1024**3)
        or kernel["memory.swap.max"] != "0"
        or kernel["pids.max"] != "128"
    ):
        raise ValueError("STANDALONE_RUNTIME_EVIDENCE_INVALID")
    return {
        "harness_id": str(record.context.harness_id),
        "same_generated_specification": True,
        "package_sha256": record.context.package_sha256,
        "agent": child,
        "resource_scope": "Shared complete Harness cgroup; Agent child measured separately",
        "health": "Four valid typed topics and successful Agent/Adapter/cleanup required",
        "queue_loss_scope": "Fixture capture-limit counter only; DDS publisher loss UNKNOWN",
    }


def run_standalone(review_path, review_sha256, approvals: tuple[IntegrationApproval, ...]):
    review_path = Path(review_path).absolute()
    review = read_bound_json(review_path, review_sha256)
    now = datetime.now(UTC)
    if (
        review.get("operation") != "STANDALONE_GENERATED_HARNESS_LIVE"
        or review["status"] != "REQUESTED"
        or review["implementation_sha256"] != implementation_hash()
        or now >= datetime.fromisoformat(review["expires_at"])
        or not review.get("exact_create_argv")
        or review["budget"]
        != {
            "max_runs": 1,
            "max_session_seconds": 900,
            "max_concurrent": 1,
            "container_seconds": 150,
            "cpu_cores": 2,
            "ram_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
            "cleanup_seconds": 5,
        }
    ):
        raise ValueError("STANDALONE_REVIEW_INVALID_OR_EXPIRED")
    approvals = tuple(
        IntegrationApproval.model_validate_json(a.model_dump_json()) for a in approvals
    )
    if len(approvals) != 3 or {a.action.value for a in approvals} != set(
        review["required_actions"]
    ):
        raise ValueError("STANDALONE_THREE_FRESH_GRANTS_REQUIRED")
    for approval in approvals:
        approval.require(approval.action, content_hash(review))
        if approval.review_sha256 != review_sha256:
            raise ValueError("STANDALONE_EXACT_REVIEW_APPROVAL_REQUIRED")
    scope = PX4SimulationSession.model_validate_json(Path(review["scope_path"]).read_bytes())
    scope.require_current(now)
    runtime = StandaloneDockerCLI(scope, review)
    simulation = inspect_simulation(Path(review["simulation_state"]))
    fresh = prepare_simulation_incubation(simulation.plan.request)
    if content_hash(fresh.plan.model_dump(mode="json")) != content_hash(
        simulation.plan.model_dump(mode="json")
    ):
        raise ValueError("STANDALONE_PLAN_CHANGED")
    if simulation.live_runs or simulation.stage != "PREPARED":
        raise ValueError("STANDALONE_ALREADY_USED")
    root = review_path.parent
    if (root / "authority.sqlite").exists() or (root / "policy.json").exists():
        raise ValueError("STANDALONE_SESSION_ALREADY_ACTIVATED_NO_RESET")
    policy = StandaloneSessionPolicy(
        authority="EXPLICIT_USER_AUTONOMOUS_SIMULATION",
        project_root=scope.project_root,
        review_sha256=review_sha256,
        review_subject_sha256=content_hash(review),
        created_at=now,
        expires_at=min(
            now + timedelta(seconds=900),
            scope.expires_at,
            datetime.fromisoformat(review["expires_at"]),
            *(a.expires_at for a in approvals),
        ),
    )
    if (policy.expires_at - now).total_seconds() < scope.total_seconds:
        raise ValueError("STANDALONE_TIME_INSUFFICIENT")
    publish_private_json(root / "policy.json", policy.model_dump(mode="json"))
    publish_private_json(
        root / "outer-approvals.json", [a.model_dump(mode="json") for a in approvals]
    )
    authority = SimulationDevelopmentAuthority(root / "authority.sqlite", policy, create=True)
    receipt_path = Path(scope.execution_root) / "receipt.json"
    try:
        grants = authority.reserve(
            scope,
            rationale="Exact newly approved generated Standalone Harness; no prior session reuse",
        )
        try:
            with SQLiteHarnessStateStore(root / "session.sqlite") as store:
                receipt = run_simulation(scope, store=store, runtime=runtime, **grants)
            digest = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
            if receipt["status"] != "LIVE_VALIDATED":
                authority.settle(
                    scope.run_id, receipt_sha256=digest, safety_failure="STANDALONE_RUNTIME_FAILED"
                )
                raise RuntimeError("STANDALONE_RUNTIME_FAILED")
            accepted = validate_standalone(receipt, runtime)
            accepted["resource_audit"] = verify_attempt_audit(
                Path(scope.execution_root) / "resource-audit.sqlite3",
                receipt["host_observation"]["audit"]["committed"],
            )
            simulation = attach_fixture_live(
                simulation, Path(review["scope_path"]), receipt_path, digest
            )
            checkpoint_simulation(simulation, Path(review["simulation_state"]))
            from adaptive_agent_harness.orchestration.user_incubation import _artifact, _mutate

            def attach(state):
                if state.harness.context != runtime.record.context:
                    raise ValueError("STANDALONE_PROJECT_BINDING_CHANGED")
                return _artifact(
                    state,
                    "standalone-live-evidence.json",
                    {
                        **accepted,
                        "raw_receipt_path": str(receipt_path),
                        "raw_receipt_sha256": digest,
                        "review_path": str(review_path),
                        "review_sha256": review_sha256,
                    },
                )

            state = _mutate(Path(review["project_state"]), "STANDALONE_LIVE_COMPLETED", attach)
            authority.settle(scope.run_id, receipt_sha256=digest)
            authority.complete(digest)
            result = {
                "status": "STANDALONE_HARNESS_VERIFIED",
                "raw_receipt_sha256": digest,
                "project_evidence_sha256": state.artifacts["standalone-live-evidence.json"],
                "accepted": accepted,
                "ledger": authority.snapshot(),
                "review_sha256": review_sha256,
                "user_agent_origin": "FIXTURE",
                "world_origin": "VERIFIED_DEFAULT",
                "device_execution": "UNKNOWN",
            }
            publish_private_json(root / "session-receipt.json", result)
            return result
        except BaseException as error:
            failure = {
                "first_failure_type": type(error).__name__,
                "reason": "STANDALONE_STOP_NO_RETRY",
                "raw_receipt_path": str(receipt_path) if receipt_path.exists() else None,
            }
            failure_path = root / "driver-failure.json"
            publish_private_json(failure_path, failure)
            snapshot = authority.snapshot()
            if snapshot["pending"]:
                authority.settle(
                    scope.run_id,
                    receipt_sha256=hashlib.sha256(failure_path.read_bytes()).hexdigest(),
                    safety_failure="STANDALONE_DRIVER_OR_INTEGRITY_FAILURE",
                )
            elif not snapshot["halted"]:
                authority._append({"kind": "HALT", "reason": "STANDALONE_POST_EXECUTION_FAILURE"})
            raise
    finally:
        authority.close()


def inspect_standalone(review_path, evidence_sha256):
    """Read historical evidence only; never open writable Authority or auto-resume."""
    root = Path(review_path).parent
    result = json.loads((root / "session-receipt.json").read_bytes())
    policy = StandaloneSessionPolicy.model_validate_json((root / "policy.json").read_bytes())
    previous = "0" * 64
    events = []
    with sqlite3.connect("file:" + str(root / "authority.sqlite") + "?mode=ro", uri=True) as db:
        for seq, raw, prior, digest in db.execute("SELECT * FROM events ORDER BY seq"):
            if (
                seq != len(events) + 1
                or prior != previous
                or hashlib.sha256((str(seq) + prior + raw).encode()).hexdigest() != digest
            ):
                raise ValueError("STANDALONE_LEDGER_CHANGED")
            events.append(json.loads(raw))
            previous = digest
    if (
        not events
        or events[0] != {"kind": "OPEN", "policy": policy.model_dump(mode="json")}
        or events[-1]["kind"] != "COMPLETE"
        or any(e["kind"] == "HALT" for e in events)
        or result["ledger"]["events"] != events
        or result["ledger"]["head"] != previous
        or result["project_evidence_sha256"] != evidence_sha256
        or result["status"] != "STANDALONE_HARNESS_VERIFIED"
    ):
        raise ValueError("STANDALONE_SESSION_NOT_ACCEPTED")
    review = read_bound_json(Path(review_path), policy.review_sha256)
    if (
        content_hash(review) != policy.review_subject_sha256
        or result["review_sha256"] != policy.review_sha256
    ):
        raise ValueError("STANDALONE_REVIEW_CHANGED")
    raw_path = Path(review["scope_path"]).parent / "execution/receipt.json"
    receipt = read_bound_json(raw_path, result["raw_receipt_sha256"], maximum=16 * 1024**2)
    project_evidence = read_bound_json(
        Path(review["project_state"]).parent / "standalone-live-evidence.json", evidence_sha256
    )
    if project_evidence != {
        **result["accepted"],
        "raw_receipt_path": str(raw_path),
        "raw_receipt_sha256": result["raw_receipt_sha256"],
        "review_path": str(Path(review_path)),
        "review_sha256": policy.review_sha256,
    }:
        raise ValueError("STANDALONE_PROJECT_EVIDENCE_CHANGED")
    audit = verify_attempt_audit(
        raw_path.parent / "resource-audit.sqlite3",
        receipt["host_observation"]["audit"]["committed"],
    )
    if audit != result["accepted"]["resource_audit"]:
        raise ValueError("STANDALONE_RESOURCE_AUDIT_CHANGED")
    return result
