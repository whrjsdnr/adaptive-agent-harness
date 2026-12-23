"""Prepare Phase 8C files only. Never invoke Docker, install packages, or run an Agent."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from adaptive_agent_harness.contracts import (
    BaseImage,
    ContainerHarnessRequest,
    DependencyInstallation,
    HostProfile,
    OperationalRequirements,
    ResourceLimits,
    SecuritySettings,
    TargetProfile,
    known,
)
from adaptive_agent_harness.contracts.adaptation import (
    AdaptationBudget,
    CandidateAuthorization,
    NumericConfiguration,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import OnboardedAgent, PlatformConfiguration
from adaptive_agent_harness.contracts.optimization import ComparisonPolicy, ExperimentBudget
from adaptive_agent_harness.contracts.runtime import BaselinePlan, ExecutionApproval
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.execution_review import execution_policy_binding
from adaptive_agent_harness.porting.incubation_review import (
    plan_observed_candidates,
    prepare_trial_batch,
    read_baseline,
    trial_commands,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.runtime.managed import implementation_hash

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def baseline(output):
    # Historical metadata is a planning input, not proof of current Docker availability.
    old_path = (
        ROOT
        / "artifacts/phase8b-integration-20261016/runtime-review-final/execution-approval-request.json"
    )
    if sha(old_path) != "3b4bb281142891a95c41b58235df0018605f5ed08dac7950b33292fdc0a98823":
        raise ValueError("HISTORICAL_METADATA_CHANGED")
    old = json.loads(old_path.read_bytes())
    if sha(old["docker_binary"]) != old["docker_sha256"]:
        raise ValueError("DOCKER_TOOL_CHANGED")
    host = HostProfile.model_validate(old["registration"]["host"])
    capacity = ResourceLimits(cpu_cores=2, ram_bytes=256 * 1024**2)
    target = TargetProfile.simulate_resources(host, capacity, "Phase 8C bounded local CPU trial")
    source = ROOT / "tests/fixtures/incubation_agent"
    workload = json.loads((source / "workload.json").read_bytes())
    expected = (
        json.dumps(
            {
                "completed_hashes": workload["jobs"] * workload["rounds"],
                "digest": workload["expected_digest"],
            },
            sort_keys=True,
        )
        + "\n"
    )
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference=old["base_image_digest"],
            platforms=("linux/amd64",),
            python_version=known(old["image_python_env"], "Phase 8B pinned image metadata"),
        ),
        argv=(
            "/usr/local/bin/python3",
            "-I",
            "-B",
            "/opt/agent/app.py",
            "--workers",
            "1",
            "--rounds",
            str(workload["rounds"]),
        ),
        working_directory=known("/opt/agent", "reviewed fixed-work fixture"),
        resource_limits=ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2),
        network_required=known(False, "static fixture review"),
        source_complete=known(True, "two explicit fixture files"),
        source_files={name: sha(source / name) for name in ("app.py", "workload.json")},
        installation=DependencyInstallation(mode="NONE"),
        security=SecuritySettings(
            user_id=10001,
            group_id=10001,
            pids_limit=16,
            read_only_rootfs_compatible=known(True, "read-only input and stdout only"),
        ),
    )
    record = PortingManager().onboard_agent(
        source,
        host=host,
        target=target,
        request=request,
        output_root=output,
        requirements=OperationalRequirements(
            os=known("Linux", "fixture declaration"),
            architecture=known("x86_64", "fixture declaration"),
            python_specifier=known(">=3.12,<3.13", "fixture declaration"),
            min_cpu_cores=known(1, "fixture declaration, runtime unverified"),
            min_ram_bytes=known(32 * 1024**2, "fixture declaration, runtime unverified"),
            gpu_required=known(False, "fixture review"),
            cuda_required=known(False, "fixture review"),
            execution_mode=known("PYTHON", "explicit entry point"),
        ),
    )
    master = BaselinePlan(
        input_sha256=sha(source / "workload.json"),
        expected_stdout=expected,
        repetitions=3,
        warmups=1,
        timeout_seconds=20,
        build_timeout_seconds=30,
        log_limit_bytes=4096,
    )
    tickets = prepare_trial_batch(
        record,
        master,
        output=output,
        docker_sha256=old["docker_sha256"],
        image_id=old["base_image_id"],
    )
    return {
        "stage": "BASELINE",
        "registration": record.model_dump(mode="json"),
        "baseline_plan": master.model_dump(mode="json"),
        "configuration": PlatformConfiguration(
            capacity=capacity, require_separate_user_namespace=False
        ).model_dump(mode="json"),
        "tickets": [t.model_dump(mode="json") for t in tickets],
        "candidate_reviews": [],
        "baseline_db": None,
        "baseline_db_sha256": None,
        "baseline_run_ids": [],
        "base_image_id": old["base_image_id"],
        "docker_binary": old["docker_binary"],
        "docker_sha256": old["docker_sha256"],
        "total_seconds": 360,
        "completed_units": workload["jobs"] * workload["rounds"],
        "workload_file": str(source / "workload.json"),
        "workload_sha256": master.input_sha256,
        "candidate_policy": {
            "latency_threshold_seconds": 1.0,
            "configurations": [
                NumericConfiguration(
                    name="--workers",
                    argument_index=5,
                    minimum=1,
                    maximum=4,
                    alternatives=(2,),
                    reason="Compare declared parallelism only after observed latency evidence",
                ).model_dump(mode="json")
            ],
            "comparison": ComparisonPolicy().model_dump(mode="json"),
            "max_candidates": 3,
            "ram_review": "Only observed OOM can produce the existing RAM growth hypothesis; no invented pressure",
        },
        "planning_image_evidence": "Historical Phase 8B metadata only; live preflight mandatory after approval",
    }, [(record, t) for t in tickets]


def candidates(output, baseline_review):
    previous = json.loads(baseline_review.read_bytes())
    if previous["stage"] != "BASELINE":
        raise ValueError("BASELINE_REVIEW_REQUIRED")
    record = OnboardedAgent.model_validate(previous["registration"])
    from adaptive_agent_harness.contracts.integration import IntegratedExecutionRequest

    ids = tuple(
        IntegratedExecutionRequest.model_validate(t).context.run_id for t in previous["tickets"]
    )
    db = Path(previous["execution_root"]) / "central.sqlite"
    state, results = read_baseline(db, ids)
    if state.registrations != (record,):
        raise ValueError("BASELINE_REGISTRATION_CHANGED")
    policy = previous["candidate_policy"]
    plans, findings, rejected = plan_observed_candidates(
        record,
        results,
        configurations=tuple(
            NumericConfiguration.model_validate(c) for c in policy["configurations"]
        ),
        max_latency_seconds=policy["latency_threshold_seconds"],
        policy=ComparisonPolicy.model_validate(policy["comparison"]),
        budget=ExperimentBudget(max_runs=4, max_total_seconds=360),
    )
    reviews, pairs, tickets = [], [], []
    for plan in plans[: policy["max_candidates"]]:
        package = PortingManager().materialize(
            plan,
            Path(record.package_directory),
            agent=record.agent,
            host=record.host,
            target=record.target,
            runtime_plan=results[0].plan,
            output_root=output,
        )
        manifest = ContainerHarnessBuilder().verify(package.directory)
        derived = OnboardedAgent.model_validate(
            {
                **record.model_dump(),
                "context": record.context.model_copy(
                    update={
                        "harness_id": package.specification.harness_id,
                        "harness_specification_sha256": manifest.specification_sha256,
                        "package_sha256": sha(package.directory / "manifest.json"),
                    }
                ),
                "specification": package.specification,
                "package_directory": str(package.directory),
            }
        )
        authorization = CandidateAuthorization(
            approved_by="Phase 8C exact candidate review; inactive until outer approval",
            plan_sha256=content_hash(plan.model_dump(mode="json")),
            baseline_approval_ids=tuple(sorted({r.approval.approval_id for r in results}, key=str)),
            reviewed_candidate_unknowns=package.specification.unknowns,
        )
        execution = ExecutionApproval(
            approval_id=authorization.approval_id,
            approved_by=authorization.approved_by,
            mode=authorization.mode,
            agent_source_sha256=record.context.source_sha256,
            source_bundle_sha256=manifest.source_bundle_sha256,
            specification_sha256=manifest.specification_sha256,
            manifest_sha256=derived.context.package_sha256,
            reviewed_unknowns=package.specification.unknowns,
        )
        master = BaselinePlan.model_validate(previous["baseline_plan"])
        batch = prepare_trial_batch(
            derived,
            master,
            output=output / str(plan.candidate.candidate_id),
            docker_sha256=previous["docker_sha256"],
            image_id=previous["base_image_id"],
            candidate_id=plan.candidate.candidate_id,
            execution_approval=execution,
        )
        reviews.append(
            {
                "status": "REQUESTED",
                "plan": plan.model_dump(mode="json"),
                "authorization": authorization.model_dump(mode="json"),
                "registration": derived.model_dump(mode="json"),
            }
        )
        tickets.extend(t.model_dump(mode="json") for t in batch)
        pairs.extend((derived, t) for t in batch)
    next_review = {
        **previous,
        "stage": "CANDIDATES",
        "tickets": tickets,
        "candidate_reviews": reviews,
        "baseline_db": str(db),
        "baseline_db_sha256": sha(db),
        "baseline_run_ids": [str(i) for i in ids],
        "findings": [f.model_dump(mode="json") for f in findings],
        "planning_rejections": rejected,
        "total_seconds": 1080,
        "baseline_review_sha256": sha(baseline_review),
    }
    return next_review, pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline-review", type=Path)
    args = parser.parse_args()
    output = args.output.absolute()
    output.mkdir(mode=0o700, exist_ok=False)
    review, pairs = (
        candidates(output, args.baseline_review.absolute())
        if args.baseline_review
        else baseline(output)
    )
    files = sorted((ROOT / "src/adaptive_agent_harness").rglob("*.py")) + [
        Path(__file__).resolve(),
        ROOT / "examples/run_incubation_review.py",
        ROOT / "tests/fixtures/incubation_agent/app.py",
        ROOT / "tests/fixtures/incubation_agent/workload.json",
        Path(review["docker_binary"]),
    ]
    review.update(
        {
            "status": "REQUESTED_NOT_EXECUTED",
            "phase": "8C",
            "implementation_sha256": implementation_hash(),
            "protected_files": {str(p): sha(p) for p in files},
            "execution_root": str(output / "execution-once"),
            "commands": [
                trial_commands(r, t, docker_binary=review["docker_binary"]) for r, t in pairs
            ],
            "budget": AdaptationBudget(
                max_candidates=3, max_runs=12, max_total_seconds=1000, max_no_improvement=3
            ).model_dump(mode="json"),
            "limits": {
                "containers": len(pairs),
                "attempts_per_run": 1,
                "parallel_trials": 1,
                "pid_limit": 16,
                "agent_log_bytes": 4096,
            },
            "security": {
                "network": "none",
                "user": "10001:10001",
                "read_only_root": True,
                "cap_drop": "ALL",
                "no_new_privileges": True,
                "user_namespace": "SHARED_EXPLICIT_TRIAL_ONLY",
                "host_mounts": [],
                "agent_writable_paths": [],
                "socket_exposed": False,
            },
            "build_scope": "COPY-only pinned local image; build worker CPU/RAM and daemon disk quotas unverified",
            "forbidden": [
                "downloads",
                "installation",
                "SOC",
                "model inference",
                "source modification",
                "network enablement",
                "automatic retry",
                "operational deployment",
                "commit",
                "push",
            ],
            "command": [
                "timeout",
                "--signal=TERM",
                "--kill-after=10s",
                str(review["total_seconds"]) + "s",
                str(Path(sys.executable).absolute()),
                str(ROOT / "examples/run_incubation_review.py"),
                "--review",
                str(output / "execution-approval-request.json"),
                "--approved-sha256",
                "<this-file-sha256>",
                "--execute-approved",
            ],
        }
    )
    configuration = PlatformConfiguration.model_validate(review["configuration"])
    try:
        review["policy_bindings"] = [
            execution_policy_binding(configuration, record, ticket) for record, ticket in pairs
        ]
    except ValueError as exc:
        write_new(output / "BLOCKED.json", {"status": "BLOCKED", "reason": str(exc)})
        raise
    path = output / "execution-approval-request.json"
    write_new(path, review)
    print(
        json.dumps(
            {
                "review": str(path),
                "sha256": sha(path),
                "stage": review["stage"],
                "planned_runs": len(pairs),
                "runs_executed": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
