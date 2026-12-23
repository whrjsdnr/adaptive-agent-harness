"""Prepare an exact, inactive diagnostic/helper review; no container starts or grants."""

import argparse
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as N
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_simulation import SimulationResourcePolicy
from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.camera_runtime import (
    camera_helper_source,
    prepare_helper_output,
    verify_helper_output,
)
from adaptive_agent_harness.porting.sensors import ImageFrame, SensorAdapter
from adaptive_agent_harness.porting.support_access import (
    inspect_support_access,
    prepare_support_copy,
    verify_scope_support_access,
)
from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter
from adaptive_agent_harness.runtime.managed import implementation_hash

IMAGE = "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path: Path, value: dict) -> None:
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def validate_review(path: Path, expected_sha256: str) -> dict:
    raw, _ = read_regular(path.parent, path.name, 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("CAMERA_REVIEW_SHA_CHANGED")
    review = json.loads(raw)
    scope = review["scope"]
    if datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"]):
        raise ValueError("CAMERA_REVIEW_EXPIRED")
    if (
        content_hash(scope) != review["scope_sha256"]
        or implementation_hash() != scope["implementation_sha256"]
    ):
        raise ValueError("CAMERA_REVIEW_IMPLEMENTATION_OR_SCOPE_CHANGED")
    for name, digest in review["bound_files"].items():
        item = Path(name)
        raw, _ = read_regular(item.parent, item.name, 16 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("CAMERA_REVIEW_FILE_CHANGED")
    if Path(scope["execution_root"]).exists():
        raise ValueError("CAMERA_PROBE_ALREADY_CLAIMED_NO_RETRY")
    if scope.get("artifact_export_protocol") == "PERSISTENT_BIND_V1":
        verify_helper_output(scope["artifact_output_contract"], require_empty=True)
    return review


def prepare(root: Path) -> Path:
    project = Path(__file__).resolve().parents[1]
    root = root.absolute()
    if ".." in root.parts or not root.is_relative_to(project / "artifacts"):
        raise ValueError("CAMERA_PROBE_ARTIFACT_ROOT_REQUIRED")
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700)
    run_id = uuid4()
    output_contract = prepare_helper_output(root, str(run_id))
    name = "aah-camera-closure-" + str(run_id)
    policy = SimulationResourcePolicy()
    if not {0, 1} <= os.sched_getaffinity(0):
        raise ValueError("CAMERA_PROBE_AFFINITY_UNAVAILABLE")
    image = json.loads(
        subprocess.run(
            ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "image", "inspect", IMAGE],
            capture_output=True,
            check=True,
            timeout=10,
        ).stdout
    )[0]
    if image["Id"] != IMAGE or image["Os"] != "linux" or image["Architecture"] != "amd64":
        raise ValueError("CAMERA_PROBE_IMAGE_ID_OR_PLATFORM_CHANGED")
    save(root / "image-before.json", image)

    # Inert tiny AVI input for OCI decoder validation, explicitly not a sensor sample.
    def fact(value):
        return known(value, "SYNTHETIC_ABI_PROBE_NOT_CAMERA")

    common = dict(
        kind="IMAGE",
        transport=fact("ROS2_READ_ONLY"),
        message_type=fact("sensor_msgs/msg/Image"),
        topic=fact("/fixture"),
        encoding=fact("bgr8"),
        width=fact(2),
        height=fact(1),
        rate_hz=fact(30.0),
        reliability=fact("BEST_EFFORT"),
        durability=fact("VOLATILE"),
        frame_id=fact("fixture"),
        timestamp_source=fact("ROS_HEADER"),
        synchronized=fact(False),
    )
    capture = VisionFileInputAdapter(
        root / "capture",
        SensorAdapter(
            SensorRequirement(name="fixture", **common),
            SensorProvision(name="fixture", available=fact(True), **common),
        ),
        VisionFilePolicy(max_frames=2),
    )
    try:
        for n in range(2):
            capture.offer(
                ImageFrame("/fixture", "fixture", n * 33333333, 2, 1, "bgr8", 6, b"abcdef")
            )
            capture.drain_one()
        capture.seal()
        video = (capture.root / "input.avi").read_bytes()
    finally:
        capture.cleanup()
    files = {
        "artifact-output-contract.json": json.dumps(output_contract, sort_keys=True).encode(),
        "camera_inventory.py": (
            project / "src/adaptive_agent_harness/runtime/camera_inventory.py"
        ).read_bytes(),
        "gazebo-camera-cli.cc": camera_helper_source(
            (project / "tests/fixtures/px4_simulation/gazebo_cli.cc").read_bytes(), "x500_mono_cam"
        ),
        "probe.avi": video,
    }
    support = root / "support"
    prepare_support_copy(support, files)
    hashes = {n: hashlib.sha256(raw).hexdigest() for n, raw in files.items()}
    ancestor = (
        project
        / "artifacts/phase16-e-permission-recovery-20261027/prepared-final/execution/receipt.json"
    )
    access = inspect_support_access(
        support,
        hashes,
        uid=65532,
        gid=65532,
        mount_target="/opt/harness",
        readonly=True,
        read_only_rootfs=True,
        guest_ancestors={"/": True, "/opt": True},
    )
    access["ancestor_receipt_sha256"] = sha(ancestor)
    verify_scope_support_access(
        N(
            support_root=str(support),
            support_sha256=hashes,
            support_access_sha256=content_hash(access),
            support_ancestor_receipt_path=str(ancestor),
            support_ancestor_receipt_sha256=sha(ancestor),
            profile=N(local_runtime=N(image_id=IMAGE)),
            specification=N(
                security=N(user_id=65532, group_id=65532, read_only_rootfs_compatible=N(value=True))
            ),
        )
    )
    save(root / "support-access.json", access)
    execute = root / "execution"
    docker = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
    create = [
        *docker,
        "create",
        "--pull",
        "never",
        "--name",
        name,
        "--label",
        "org.adaptive-harness.camera-closure=" + str(run_id),
        "--cpus",
        "2",
        "--cpuset-cpus",
        "0,1",
        "--memory",
        "3221225472",
        "--memory-swap",
        "3221225472",
        "--pids-limit",
        "128",
        "--network",
        "none",
        "--user",
        "65532:65532",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--init",
        "--ipc",
        "private",
        "--cgroupns",
        "private",
        "--workdir",
        "/work",
        "--tmpfs",
        "/work:rw,noexec,nosuid,nodev,size=67108864,mode=0700,uid=65532,gid=65532",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=16777216,mode=0700,uid=65532,gid=65532",
        "--mount",
        f"type=bind,src={support},dst=/opt/harness,readonly",
        "--mount",
        f"type=bind,src={output_contract['root']},dst=/artifacts",
        "--env",
        "AAH_CAMERA_CLOSURE_PROBE=1",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "HOME=/work",
        "--env",
        "TMPDIR=/work",
        "--env",
        "OMP_NUM_THREADS=1",
        "--env",
        "OPENBLAS_NUM_THREADS=1",
        "--entrypoint",
        "/usr/bin/python3",
        IMAGE,
        "-B",
        "-u",
        "/opt/harness/camera_inventory.py",
        "--compile-helper",
        "--persist-artifact",
    ]
    commands = {
        "create": create,
        "start": [*docker, "start", name],
        "inspect": [*docker, "inspect", name],
        "logs": [*docker, "logs", name],
        "stop": [*docker, "stop", "--time", "5", name],
        "kill_if_still_owned_and_running": [*docker, "kill", name],
        "remove_after_confirmed_stop": [*docker, "rm", name],
    }
    scope = {
        "operation": "CAMERA_CLOSURE_INVENTORY_AND_SINGLE_HELPER_COMPILE",
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(run_id),
        "project_root": str(project),
        "execution_root": str(execute),
        "expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
        "max_containers": 1,
        "max_helper_compiles": 1,
        "automatic_retries": 0,
        "container_seconds": 150,
        "overall_seconds": 215,
        "implementation_sha256": implementation_hash(),
        "image_id": IMAGE,
        "image_config_and_rootfs_sha256": content_hash(
            {"config": image["Config"], "rootfs": image["RootFS"]}
        ),
        "commands": commands,
        "resource_policy": policy.model_dump(mode="json"),
        "audit_deadline_seconds": 5,
        "audit_completion_contract": "STRICT_COMMIT_V1",
        "artifact_export_protocol": "PERSISTENT_BIND_V1",
        "artifact_output_contract": output_contract,
        "artifact_maximum_bytes": 4 * 1024**2,
        "helper_runtime_probe_argv": ["/artifacts/gz-camera"],
        "helper_runtime_probe_expected_exit": 64,
        "scope_exclusions": [
            "Gazebo/PX4/DDS/ROS node/User Agent execution",
            "APT/install/download",
            "image build",
            "source/model/map edits",
        ],
        "cleanup": "Ownership-label and immutable container identity checks; stop/kill only owned process; preserve dedicated output final/partial files; never docker cp tmpfs; host revalidation after cleanup",
        "audit": "QueuedBuildAudit.commit_barrier over FIFO COMMIT prefix and exact transaction event evidence, not durable_at; PersistentAttemptAudit WAL/FULL; strict 5s; drain/final checkpoint/hash-chain and verify_camera_completion separate-process receipt/ledger restore; any failure HALTS",
        "monitor": "Reuse LinuxBuildHostSampler/BuildPressureGuard; poll resource policy while owned container runs; any resource/integrity/audit/cleanup failure HALTS",
    }
    digest = content_hash(scope)
    requested = [
        IntegrationApproval(
            action=action,
            subject_sha256=digest,
            approved_by="USER_APPROVAL_REQUIRED",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
        ).model_dump(mode="json")
        for action in (
            IntegrationAction.SESSION_OPEN,
            IntegrationAction.TOOL,
            IntegrationAction.TERMINATE,
        )
    ]
    bound = {str(support / n): h for n, h in hashes.items()}
    for p in (
        Path(__file__),
        project / "scripts/run_camera_closure_probe.py",
        ancestor,
        project / "AGENTS.md",
        root / "image-before.json",
        root / "support-access.json",
    ):
        bound[str(p)] = sha(p)
    review = root / "execution-approval-request.json"
    save(
        review,
        {
            "status": "REQUESTED_NOT_AUTHORIZED",
            "scope": scope,
            "scope_sha256": digest,
            "bound_files": bound,
            "approvals": requested,
        },
    )
    save(
        root / "prepared-ledger.json",
        {
            "scope_sha256": digest,
            "status": "PREPARED",
            "probe_used": 0,
            "helper_compiles_used": 0,
            "prior_ledger_reused": False,
        },
    )
    validate_review(review, sha(review))
    return review


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    review = prepare(parser.parse_args().output)
    print(
        json.dumps(
            {"review": str(review), "sha256": sha(review), "status": "REQUESTED_NOT_AUTHORIZED"}
        )
    )
