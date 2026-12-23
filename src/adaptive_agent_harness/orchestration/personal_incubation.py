"""Mode-bound review orchestration; existing Host runner and iteration engine execute."""

import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.adaptation import AdaptationBudget, ApprovedCandidateRequest
from adaptive_agent_harness.contracts.integration import IntegratedExecutionRequest, OnboardedAgent
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.bootstrap import load_profile
from adaptive_agent_harness.orchestration.host_runner import HostBaselineRunner
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.execution_review import (
    accept_reviewed_request,
    execution_policy_binding,
    prepare_execution_review,
)
from adaptive_agent_harness.porting.incubation_review import (
    plan_observed_candidates,
    prepare_trial_batch,
    read_baseline,
    require_comparable_baseline,
    trial_commands,
)
from adaptive_agent_harness.porting.manager import CandidatePackage, PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import create_private_output, publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def _review_command(root: Path, path: Path, seconds: float) -> list[str]:
    return [
        "/usr/bin/timeout",
        "--signal=TERM",
        "--kill-after=5s",
        f"{seconds}s",
        sys.executable,
        "-m",
        "adaptive_agent_harness",
        "incubate",
        "--root",
        str(root),
        "--review",
        str(path),
        "--approved-sha256",
        "<SHA256_OF_THIS_FILE>",
        "--execute-approved",
    ]


def prepare_review(
    root: Path,
    record: OnboardedAgent,
    plan: BaselinePlan,
    *,
    docker_sha256: str,
    image_id: str,
    max_seconds: float = 360,
    publish: bool = True,
) -> tuple[Path, dict]:
    """No Docker query/build; image/tool provenance must be independently supplied."""
    profile = load_profile(root)
    verify_onboarding(PortingManager(), record)
    if not 1 <= plan.repetitions <= 3 or not 0 <= plan.warmups <= 1 or not 1 <= max_seconds <= 600:
        raise ValueError("TRIAL_BUDGET_EXCEEDED")
    output = root / "results" / str(uuid4())
    tickets = prepare_trial_batch(
        record, plan, output=output, docker_sha256=docker_sha256, image_id=image_id
    )
    blockers = list(record.blockers)
    if plan.repetitions < 3:
        blockers.append("MINIMUM_MEASUREMENTS_REQUIRED")
    if plan.expected_stdout is None:
        blockers.append("FUNCTIONAL_EVALUATION_REQUIRED")
    if profile.backend != "DOCKER":
        blockers.append("NATIVE_ISOLATION_UNVERIFIED")
    bindings = []
    for ticket in tickets:
        try:
            bindings.append(execution_policy_binding(profile.core, record, ticket))
        except ValueError:
            blockers.append("RUNTIME_POLICY_NOT_SATISFIED")
    review = {
        "schema": "dual-incubation-v1",
        "stage": "BASELINE",
        "profile_sha256": profile.digest,
        "implementation_sha256": implementation_hash(),
        "registration": record.model_dump(mode="json"),
        "baseline_plan": plan.model_dump(mode="json"),
        "tickets": [t.model_dump(mode="json") for t in tickets],
        "commands": [trial_commands(record, t, docker_binary="/usr/bin/docker") for t in tickets],
        "policy_bindings": bindings,
        "output": str(output),
        "max_seconds": max_seconds,
        "status": "BLOCKED" if blockers else "REQUESTED",
        "blockers": blockers,
        "cleanup": "Existing Host Runtime only; preserve reservations on unknown termination; no retries",
        "candidate_reviews": [],
        "baseline_run_ids": [],
    }
    path = root / "artifacts" / f"{output.name}.review.json"
    review["command"] = _review_command(root, path, max_seconds)
    review["python_sha256"] = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    if publish:
        publish_private_json(path, review)
    return path, review


def observed_candidates(
    root: Path, record: OnboardedAgent, run_ids: tuple[UUID, ...], **kwargs
) -> tuple:
    load_profile(root)
    _, results = read_baseline(root / "state.sqlite", tuple(run_ids))
    return plan_observed_candidates(record, results, **kwargs)


def execute_review(root: Path, path: Path, approved_sha256: str) -> dict:
    """Explicit local approval; no mode-based permission or native fallback."""
    profile = load_profile(root)
    path = path.absolute()
    raw, _ = read_regular(path.parent, path.name, 16 * 1024**2)
    if hashlib.sha256(raw).hexdigest() != approved_sha256:
        raise ValueError("REVIEW_HASH_MISMATCH")
    r = json.loads(raw)
    if r["schema"] != "dual-incubation-v1" or r["status"] != "REQUESTED" or r["blockers"]:
        raise ValueError("REVIEW_BLOCKED")
    if r["profile_sha256"] != profile.digest or r["implementation_sha256"] != implementation_hash():
        raise ValueError("MODE_OR_IMPLEMENTATION_CHANGED")
    if r["command"] != _review_command(root, path, r["max_seconds"]) or (
        hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest() != r["python_sha256"]
    ):
        raise ValueError("EXECUTION_COMMAND_OR_INTERPRETER_CHANGED")
    if profile.backend != "DOCKER" or not 1 <= r["max_seconds"] <= 600:
        raise ValueError("BACKEND_OR_BUDGET_INVALID")
    if r["stage"] not in ("BASELINE", "CANDIDATES"):
        raise ValueError("UNSUPPORTED_REVIEW_STAGE")
    if (
        r["stage"] == "CANDIDATES"
        and hashlib.sha256((root / "state.sqlite").read_bytes()).hexdigest()
        != r["baseline_db_sha256"]
    ):
        raise ValueError("BASELINE_DATABASE_CHANGED")
    record = OnboardedAgent.model_validate(r["registration"])
    records = {record.context.harness_id: record}
    for entry in r["candidate_reviews"]:
        derived = OnboardedAgent.model_validate(entry["registration"])
        records[derived.context.harness_id] = derived
    for enrolled in records.values():
        verify_onboarding(PortingManager(), enrolled)
    tickets = tuple(IntegratedExecutionRequest.model_validate(t) for t in r["tickets"])
    if not 1 <= len(tickets) <= 12 or len({t.context.run_id for t in tickets}) != len(tickets):
        raise ValueError("RUN_COUNT_INVALID")
    if [
        execution_policy_binding(profile.core, records[t.context.harness_id], t) for t in tickets
    ] != r["policy_bindings"]:
        raise ValueError("POLICY_CHANGED")
    if [
        trial_commands(records[t.context.harness_id], t, docker_binary="/usr/bin/docker")
        for t in tickets
    ] != r["commands"]:
        raise ValueError("COMMAND_CHANGED")
    output = Path(r["output"])
    if output.parent != root / "results":
        raise ValueError("OUTPUT_SCOPE_MISMATCH")
    if any(Path(t.output_directory) != output / f"run-{i}" for i, t in enumerate(tickets)):
        raise ValueError("OUTPUT_SCOPE_MISMATCH")
    approved = tuple(
        accept_reviewed_request(
            t, review_sha256=approved_sha256, actor_reference=f"local-uid-{os.getuid()}"
        )
        for t in tickets
    )
    # SQLite ownership and active reservations checked before output claim/runtime.
    with SQLiteHarnessStateStore(root / "state.sqlite") as store:
        state = store.load()
        if (
            r["stage"] == "CANDIDATES"
            and hashlib.sha256((root / "state.sqlite").read_bytes()).hexdigest()
            != r["baseline_db_sha256"]
        ):
            raise ValueError("BASELINE_DATABASE_CHANGED")
        if state.configuration != profile.core or state.host.reservations:
            raise ValueError("RECOVERY_OR_CONFIGURATION_REVIEW_REQUIRED")
        create_private_output(root / "results", output)
        for t in tickets:
            create_private_output(output, Path(t.output_directory))
        manager = IntegratedHarnessPlatform.resume(store)
        try:
            if record.context.harness_id not in {x.context.harness_id for x in state.registrations}:
                manager.register(record)

            def availability():
                return sample_admission_pool(
                    profile.core.capacity, manager.host.resource_snapshot().reservations
                )

            if r["stage"] == "BASELINE":
                results = HostBaselineRunner(
                    manager, approved, availability=availability, stop_on_failed_run=True
                ).run(
                    Path(record.package_directory),
                    approval=approved[0].runtime_approval.execution,
                    agent=record.agent,
                    host=record.host,
                    target=record.target,
                    plan=BaselinePlan.model_validate(r["baseline_plan"]),
                    max_total_seconds=r["max_seconds"],
                )
                require_comparable_baseline(record, results)
                result = {
                    "status": "BASELINE_RECORDED",
                    "runs": [str(x.runtime.run_id) for x in results],
                    "next": "NEW_MEASURED_CANDIDATE_REVIEW_REQUIRED",
                    "automatically_deployed": False,
                }
            elif r["stage"] == "CANDIDATES":
                baseline = manager.baseline_results(tuple(UUID(x) for x in r["baseline_run_ids"]))
                require_comparable_baseline(record, baseline)
                packages = {}
                requests = []
                for entry in r["candidate_reviews"]:
                    request = ApprovedCandidateRequest.model_validate(entry["request"])
                    derived = OnboardedAgent.model_validate(entry["registration"])
                    packages[request.plan.candidate.candidate_id] = CandidatePackage(
                        Path(derived.package_directory), derived.specification, None
                    )
                    requests.append(request)
                create_private_output(output, output / "experiments")
                budget = AdaptationBudget.model_validate(r["budget"])
                if budget.max_total_seconds > r["max_seconds"]:
                    raise ValueError("CANDIDATE_TIME_BUDGET_EXCEEDED")
                engine = manager.incubation_engine(
                    tickets=approved,
                    packages=packages,
                    experiment_directory=output / "experiments",
                    availability=availability,
                    stop_on_failed_run=True,
                )
                result = engine.run(
                    requests,
                    baseline_package=Path(record.package_directory),
                    baseline=baseline,
                    agent=record.agent,
                    host=record.host,
                    target=record.target,
                    output_root=output,
                    budget=budget,
                ).model_dump(mode="json")
            else:
                raise ValueError("UNSUPPORTED_REVIEW_STAGE")
            publish_private_json(output / "result.json", result)
            return result
        finally:
            manager.close()  # Never blindly release/kill unknown running work.


def prepare_candidate_review(
    root: Path,
    record: OnboardedAgent,
    run_ids: tuple[UUID, ...],
    *,
    docker_sha256,
    image_id,
    policy,
    budget,
    max_latency_seconds,
    configurations=(),
) -> tuple[Path, dict]:
    """Measured Planner -> Porting package -> exact new Host tickets. No execution."""
    from adaptive_agent_harness.contracts.adaptation import CandidateAuthorization
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.runtime import ExecutionApproval
    from adaptive_agent_harness.harness import ContainerHarnessBuilder

    profile = load_profile(root)
    _, baseline = read_baseline(root / "state.sqlite", tuple(run_ids))
    plans, findings, rejected = plan_observed_candidates(
        record,
        baseline,
        configurations=configurations,
        max_latency_seconds=max_latency_seconds,
        policy=policy,
        budget=budget,
    )
    output = root / "results" / str(uuid4())
    tickets = []
    entries = []
    pairs = []
    # No strategy is inferred from Agent type; only existing measured hypotheses.
    for plan in plans[:3]:
        if plan.pipeline_specification is not None:
            rejected = (*rejected, {"reason": "SEPARATE_DATA_APPROVAL_REQUIRED"})
            continue
        package = PortingManager().materialize(
            plan,
            Path(record.package_directory),
            agent=record.agent,
            host=record.host,
            target=record.target,
            runtime_plan=baseline[0].plan,
            output_root=root / "artifacts",
        )
        manifest = ContainerHarnessBuilder().verify(package.directory)
        derived = OnboardedAgent.model_validate(
            {
                **record.model_dump(),
                "context": record.context.model_copy(
                    update={
                        "harness_id": package.specification.harness_id,
                        "harness_specification_sha256": manifest.specification_sha256,
                        "package_sha256": hashlib.sha256(
                            (package.directory / "manifest.json").read_bytes()
                        ).hexdigest(),
                    }
                ),
                "specification": package.specification,
                "package_directory": str(package.directory),
            }
        )
        auth = CandidateAuthorization(
            approved_by="Inactive pending exact outer review approval",
            plan_sha256=content_hash(plan.model_dump(mode="json")),
            baseline_approval_ids=tuple(
                sorted({b.approval.approval_id for b in baseline}, key=str)
            ),
            reviewed_candidate_unknowns=package.specification.unknowns,
        )
        execution = ExecutionApproval(
            approval_id=auth.approval_id,
            approved_by=auth.approved_by,
            mode=auth.mode,
            agent_source_sha256=record.context.source_sha256,
            source_bundle_sha256=manifest.source_bundle_sha256,
            specification_sha256=manifest.specification_sha256,
            manifest_sha256=derived.context.package_sha256,
            reviewed_unknowns=package.specification.unknowns,
        )
        master = baseline[0].plan.model_copy(
            update={"warmups": 1, "repetitions": policy.min_repetitions}
        )
        batch = prepare_trial_batch(
            derived,
            master,
            output=output,
            docker_sha256=docker_sha256,
            image_id=image_id,
            candidate_id=plan.candidate.candidate_id,
            execution_approval=execution,
        )
        # Flat output slots remain unique across candidates.
        for t in batch:
            t = prepare_execution_review(
                derived,
                t.baseline_plan,
                output_directory=output / f"run-{len(tickets)}",
                docker_sha256=docker_sha256,
                base_image_id=image_id,
                allow_shared_user_namespace=True,
                candidate_id=plan.candidate.candidate_id,
                execution_approval=execution,
            )
            tickets.append(t)
            pairs.append((derived, t))
        entries.append(
            {
                "request": {
                    "plan": plan.model_dump(mode="json"),
                    "authorization": auth.model_dump(mode="json"),
                },
                "registration": derived.model_dump(mode="json"),
            }
        )
    blockers = list(record.blockers)
    if profile.backend != "DOCKER":
        blockers.append("NATIVE_ISOLATION_UNVERIFIED")
    bindings = []
    if not tickets:
        blockers.append("NO_SUPPORTED_MEASURED_CANDIDATE")
    if len(tickets) > 12:
        blockers.append("RUN_BUDGET_EXCEEDED")
    for derived, t in pairs:
        try:
            bindings.append(execution_policy_binding(profile.core, derived, t))
        except ValueError:
            blockers.append("RUNTIME_POLICY_NOT_SATISFIED")
    review = {
        "schema": "dual-incubation-v1",
        "stage": "CANDIDATES",
        "profile_sha256": profile.digest,
        "implementation_sha256": implementation_hash(),
        "registration": record.model_dump(mode="json"),
        "tickets": [t.model_dump(mode="json") for t in tickets],
        "commands": [trial_commands(d, t, docker_binary="/usr/bin/docker") for d, t in pairs],
        "policy_bindings": bindings,
        "output": str(output),
        "max_seconds": 600,
        "budget": AdaptationBudget(max_candidates=3, max_runs=12, max_total_seconds=600).model_dump(
            mode="json"
        ),
        "status": "BLOCKED" if blockers else "REQUESTED",
        "blockers": blockers,
        "candidate_reviews": entries,
        "baseline_run_ids": [str(x) for x in run_ids],
        "baseline_db_sha256": hashlib.sha256((root / "state.sqlite").read_bytes()).hexdigest(),
        "findings": [f.model_dump(mode="json") for f in findings],
        "rejected": rejected,
        "cleanup": "Host Runtime only; preserve UNKNOWN reservations; no automatic retry or deployment",
    }
    path = root / "artifacts" / f"{output.name}.review.json"
    review["command"] = _review_command(root, path, review["max_seconds"])
    review["python_sha256"] = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    publish_private_json(path, review)
    return path, review
