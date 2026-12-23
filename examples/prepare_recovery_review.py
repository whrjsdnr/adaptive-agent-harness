"""Static, once-only review generation. No Docker commands or Agent execution."""

import argparse
import hashlib
import json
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
from adaptive_agent_harness.contracts.integration import PlatformConfiguration
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.runtime_recovery import execution_identity
from adaptive_agent_harness.porting.execution_review import (
    execution_policy_binding,
    prepare_execution_review,
)
from adaptive_agent_harness.porting.incubation_review import trial_commands
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import check_output_child, create_private_output

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prepare(output):
    output = Path(output).absolute()
    create_private_output(output.parent, output)
    historical = (
        ROOT
        / "artifacts/phase8b-integration-20261016/runtime-review-final/execution-approval-request.json"
    )
    if sha(historical) != "3b4bb281142891a95c41b58235df0018605f5ed08dac7950b33292fdc0a98823":
        raise ValueError("HISTORICAL_METADATA_CHANGED")
    old = json.loads(historical.read_bytes())
    host = HostProfile.model_validate(old["registration"]["host"])
    limits = ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2)
    target = TargetProfile.simulate_resources(host, limits, "bounded Manager recovery trial")
    configuration = PlatformConfiguration(capacity=limits, require_separate_user_namespace=False)
    source = ROOT / "tests/fixtures/recovery_agent"
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference=old["base_image_digest"],
            platforms=("linux/amd64",),
            python_version=known(old["image_python_env"], "historical metadata only"),
        ),
        argv=("/usr/local/bin/python3", "-I", "-B", "/opt/agent/app.py"),
        working_directory=known("/opt/agent", "fixture declaration"),
        resource_limits=limits,
        network_required=known(False, "fixture source"),
        source_complete=known(True, "explicit source"),
        source_files={"app.py": sha(source / "app.py")},
        installation=DependencyInstallation(mode="NONE"),
        security=SecuritySettings(
            user_id=10001,
            group_id=10001,
            pids_limit=16,
            read_only_rootfs_compatible=known(True, "no filesystem writes"),
        ),
    )
    record = PortingManager().onboard_agent(
        source,
        host=host,
        target=target,
        request=request,
        output_root=output,
        requirements=OperationalRequirements(
            os=known("Linux", "fixture"),
            architecture=known("x86_64", "fixture"),
            python_specifier=known(">=3.12,<3.13", "fixture"),
            min_cpu_cores=known(1, "fixture"),
            min_ram_bytes=known(32 * 1024**2, "fixture"),
            gpu_required=known(False, "fixture"),
            cuda_required=known(False, "fixture"),
            execution_mode=known("PYTHON", "fixture"),
        ),
    )
    execution = output / "execution-once"
    output_initialization = check_output_child(output, execution)
    plan = BaselinePlan(
        input_sha256=sha(source / "app.py"),
        repetitions=1,
        warmups=0,
        timeout_seconds=45,
        build_timeout_seconds=30,
        log_limit_bytes=4096,
        expected_stdout=hashlib.sha256(b"aah-recovery-fixture-v1").hexdigest() + "\n",
    )
    ticket = prepare_execution_review(
        record,
        plan,
        output_directory=execution / "runtime-results",
        docker_sha256=old["docker_sha256"],
        base_image_id=old["base_image_id"],
        allow_shared_user_namespace=True,
    )
    files = {str(p): sha(p) for p in (ROOT / "src").rglob("*.py")}
    for p in (
        source / "app.py",
        Path(old["docker_binary"]),
        ROOT / "examples/run_recovery_review.py",
        ROOT / "examples/prepare_recovery_review.py",
        ROOT / ".venv/bin/python",
        Path("/usr/bin/timeout"),
    ):
        files[str(p)] = sha(p)
    for p in Path(record.package_directory).rglob("*"):
        if p.is_file():
            files[str(p)] = sha(p)
    review_path = output / "execution-approval-request.json"
    identity = execution_identity(ticket, host.host_id, configuration, record.specification)
    review = {
        "status": "REQUESTED_NOT_EXECUTED",
        "phase": "8D",
        "scenarios": ["A_MANAGER_CRASH", "C_EXIT_WHILE_MANAGER_DOWN"],
        "registration": record.model_dump(mode="json"),
        "ticket": ticket.model_dump(mode="json"),
        "configuration": configuration.model_dump(mode="json"),
        "policy_binding": execution_policy_binding(configuration, record, ticket),
        "runtime_identity_template": identity.model_dump(mode="json"),
        "runtime_identity_template_sha256": identity.digest,
        "runtime_identity_binding": "REQUESTED template; actual identity additionally binds accepted review SHA and local actor before execution",
        "implementation_sha256": implementation_hash(),
        "files": files,
        "output": str(execution),
        "output_initialization": output_initialization,
        "output_initialization_sha256": sha(
            ROOT / "src/adaptive_agent_harness/storage/baseline.py"
        ),
        "allowed_directory_creation": [str(execution), str(execution / "runtime-results")],
        "initialization_order": [
            "APPROVAL_AND_PLAN",
            "PRIVATE_OUTPUT_ROOT",
            "EXCLUSIVE_OUTPUT_CREATION",
            "RESULTS_CREATION_AND_VALIDATION",
            "JSON_RESULT_STORE",
            "SQLITE_AUDIT",
            "RUNTIME_SUBMISSION",
        ],
        "container_count": 1,
        "agent_start_count": 1,
        "manager_sigkill_count": 1,
        "base_image_id": old["base_image_id"],
        "docker_binary": old["docker_binary"],
        "docker_sha256": old["docker_sha256"],
        "network": "none",
        "cpu_cores": 1,
        "ram_bytes": 128 * 1024**2,
        "pids_limit": 16,
        "total_seconds": 120,
        "user_namespace": "SHARED_EXPLICIT_LOCAL_TRIAL_ONLY",
        "retries": 0,
        "command": [
            "/usr/bin/timeout",
            "--signal=TERM",
            "--kill-after=5s",
            "120s",
            str(ROOT / ".venv/bin/python"),
            str(ROOT / "examples/run_recovery_review.py"),
            "--review",
            str(review_path),
            "--approved-sha256",
            "<SHA256_OF_THIS_FILE>",
        ],
        "runtime_commands": trial_commands(record, ticket, docker_binary=old["docker_binary"]),
        "additional_labels": "RuntimeIdentity.labels deterministically bound to accepted review SHA, host/run/source/environment/policy; no operator-supplied labels",
        "recovery_authority": {
            "action": "RECONCILE_RUNTIME",
            "subject": ticket.subject_sha256,
            "expires_at": ticket.runtime_approval.expires_at.isoformat(),
        },
        "read_only_commands": [
            "info --format {{json .}}",
            "ps -aq --no-trunc --filter name=^/aah-<approved-run-id>$",
            "inspect <identity-verified-container-id>",
        ],
        "cleanup": "After identity-bound exited evidence and durable journal only: rm --volumes <exact-id> (no force); remove this run image tag. Missing/query failure retains UNKNOWN; no blind cleanup.",
        "failure": "First unexpected failure stops; preserve evidence/reservation. Finite fixture naturally exits after 30 seconds; failed cleanup requires a new explicit review.",
        "build_worker_limits": "COPY-only local build CPU/RAM limits NOT_VERIFIED; no install/download/pull permitted",
        "not_approved": [
            "SOC",
            "inference",
            "download",
            "candidate optimization",
            "production deployment",
            "B/D/E/F/G Docker trials",
        ],
        "verification_scope": "Runtime identity/reservation recovery only; functional result and benchmark remain UNKNOWN after worker loss",
    }
    with review_path.open("x") as stream:
        json.dump(review, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return review_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    path = prepare(parser.parse_args().output)
    print(path)
    print(sha(path))
