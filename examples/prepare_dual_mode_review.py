"""Prepare an unexecuted personal fixture and honest BLOCKED 8F review offline."""

import argparse
import hashlib
import json
from pathlib import Path

from adaptive_agent_harness.contracts import (
    BaseImage,
    ContainerHarnessRequest,
    DependencyInstallation,
    OperationalRequirements,
    ResourceLimits,
    SecuritySettings,
    known,
)
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.orchestration.bootstrap import doctor, generate, initialize
from adaptive_agent_harness.orchestration.personal_incubation import prepare_review


def main(output: Path):
    repository = Path(__file__).resolve().parents[1]
    old_path = (
        repository
        / "artifacts/phase8d-r1-output-initialization-20261019/review-final/execution-approval-request.json"
    )
    if (
        hashlib.sha256(old_path.read_bytes()).hexdigest()
        != "d6e708ca1f5fbb11ccdaa0fc7a43a13dc9c17e047d5a48d83560397dbeeedbea"
    ):
        raise ValueError("HISTORICAL_METADATA_CHANGED")
    old = json.loads(old_path.read_bytes())
    source = repository / "tests/fixtures/incubation_agent"
    workload = json.loads((source / "workload.json").read_bytes())
    limits = ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2)
    initialize(output, "PERSONAL", limits)
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference=old["registration"]["specification"]["image"]["reference"],
            platforms=("linux/amd64",),
            python_version=known("3.12.15", "historical pinned image; not live validation"),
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
        working_directory=known("/opt/agent", "fixture"),
        resource_limits=limits,
        network_required=known(False, "static fixture review"),
        source_complete=known(True, "two files"),
        source_files={
            n: hashlib.sha256((source / n).read_bytes()).hexdigest()
            for n in ("app.py", "workload.json")
        },
        installation=DependencyInstallation(mode="NONE"),
        security=SecuritySettings(
            user_id=10001,
            group_id=10001,
            pids_limit=16,
            read_only_rootfs_compatible=known(True, "read-only fixture"),
        ),
    )
    requirements = OperationalRequirements(
        os=known("Linux", "fixture"),
        architecture=known("x86_64", "fixture"),
        python_specifier=known(">=3.12,<3.13", "fixture"),
        min_cpu_cores=known(1, "fixture"),
        min_ram_bytes=known(32 * 1024**2, "fixture"),
        gpu_required=known(False, "fixture"),
        cuda_required=known(False, "fixture"),
        execution_mode=known("PYTHON", "fixture"),
    )
    prep = AgentPreparation(request=request, requirements=requirements)
    (output / "preparation.json").write_text(prep.model_dump_json(indent=2))
    record, _ = generate(output, source, prep)
    plan = BaselinePlan(
        input_sha256=hashlib.sha256((source / "workload.json").read_bytes()).hexdigest(),
        expected_stdout=json.dumps(
            {
                "completed_hashes": workload["jobs"] * workload["rounds"],
                "digest": workload["expected_digest"],
            },
            sort_keys=True,
        )
        + "\n",
        repetitions=3,
        warmups=1,
        timeout_seconds=20,
        build_timeout_seconds=30,
    )
    path, review = prepare_review(
        output, record, plan, docker_sha256=old["docker_sha256"], image_id=old["base_image_id"]
    )
    (output / "doctor.json").write_text(json.dumps(doctor(output), indent=2))
    report = {
        "phase": "8F",
        "status": "BLOCKED",
        "baseline_review": str(path),
        "baseline_review_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "commands": review["command"],
        "runtime_commands": review["commands"],
        "blockers": review["blockers"]
        + [
            "UNCOMMITTED_WORKTREE_NOT_REPRODUCIBLE_BY_GIT_CLONE",
            "CLONE_INSTALL_NETWORK_AND_PACKAGE_SCOPE_NOT_APPROVED",
            "CANDIDATES_REQUIRE_NEW_MEASURED_BASELINE_AND_SEPARATE_REVIEW",
        ],
        "execution_count": 0,
        "policy_default_changed": False,
        "next": "Explicit scoped namespace policy review, reproducible source/install plan, then regenerate exact baseline approval; never edit this review",
    }
    (output / "phase8f-approval-plan.json").write_text(json.dumps(report, indent=2))
    print(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args().output.absolute())
