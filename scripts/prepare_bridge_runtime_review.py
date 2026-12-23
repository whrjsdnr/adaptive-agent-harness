"""Prepare an inactive exact Bridge download/install/ABI review, with no Docker/network."""

import hashlib
import inspect
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts.phase13_gst_camera_guest import apt_configuration

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting import apt_repository as apt
from adaptive_agent_harness.porting.bridge_integration import (
    BRIDGE_LOCK_SHA256,
    HELPER_SHA256,
    acquisition_plan,
    verified_bridge_lock,
    verify_bridge_installed_delta,
    verify_deb_artifact,
)
from adaptive_agent_harness.runtime.managed import implementation_hash


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def validate_review(path, expected_sha256):
    if sha(path) != expected_sha256:
        raise ValueError("BRIDGE_REVIEW_SHA_CHANGED")
    review = json.loads(path.read_bytes())
    scope = review["scope"]
    if datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"]):
        raise ValueError("BRIDGE_REVIEW_EXPIRED")
    if (
        content_hash(scope) != review["scope_sha256"]
        or implementation_hash() != scope["implementation_sha256"]
    ):
        raise ValueError("BRIDGE_IMPLEMENTATION_OR_SCOPE_CHANGED")
    for name, digest in review["bound_files"].items():
        file = Path(name)
        no_symlink_ancestors(file)
        if file.stat().st_nlink != 1 or sha(file) != digest:
            raise ValueError("BRIDGE_BOUND_FILE_CHANGED:" + name)
    if Path(scope["execution_root"]).exists():
        raise ValueError("BRIDGE_SESSION_ALREADY_CLAIMED")
    verified_bridge_lock(Path(scope["lock_path"]), scope["lock_sha256"])
    return review


def prepare(root: Path, *, reuse_debs: Path | None = None):
    project = Path(__file__).resolve().parents[1]
    lock_path = project / "artifacts/phase16-i-isolated-apt-20261027/bridge-dependency-lock.json"
    lock = verified_bridge_lock(lock_path, BRIDGE_LOCK_SHA256)
    if len(lock["packages"]) != 13 or lock["total_download_bytes"] != 6094950:
        raise ValueError("BRIDGE_APPROVED_LOCK_QUANTITY_CHANGED")
    root = root.absolute()
    if not root.is_relative_to(project / "artifacts"):
        raise ValueError("BRIDGE_ARTIFACT_ROOT_REQUIRED")
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700)
    support = root / "support"
    support.mkdir(mode=0o755)
    shutil.copyfile(project / "scripts/bridge_runtime_guest.py", support / "bridge_stage.py")
    shutil.copyfile(lock_path, support / "lock.json")
    helpers = "from __future__ import annotations\nimport gzip,hashlib,os,re,subprocess\nfrom pathlib import Path\nHarnessError=ValueError\n"
    for func in (
        no_symlink_ancestors,
        apt._hash,
        apt.parse_deb822,
        apt.validate_package_index,
        apt.verify_repository,
        apt.validate_package_install_plan,
        apt.validate_install_plan,
        apt.parse_new_install_plan,
        verify_bridge_installed_delta,
        apt_configuration,
    ):
        helpers += "\n" + inspect.getsource(func)
    (support / "bridge_guest_helpers.py").write_text(helpers)
    shutil.copyfile(
        lock_path.parent / "solver-verified.stdout", support / "validated-install-plan.txt"
    )
    save(
        support / "bridge-loader-contract.json",
        {
            "helper_sha256": sha(support / "bridge_guest_helpers.py"),
            "intent": "EXECUTE_STAGE",
            "PYTHONSAFEPATH": "1",
            "guest_helper_path": "/opt/harness/bridge_guest_helpers.py",
        },
    )
    for path in support.iterdir():
        path.chmod(0o444)
        compile(path.read_bytes(), str(path), "exec") if path.suffix == ".py" else None
    support.chmod(0o555)
    preflight_support = root / "support-import-preflight"
    preflight_support.mkdir(mode=0o755)
    for path in support.iterdir():
        if path.name != "bridge-loader-contract.json":
            shutil.copyfile(path, preflight_support / path.name)
    contract = json.loads((support / "bridge-loader-contract.json").read_bytes())
    save(
        preflight_support / "bridge-loader-contract.json",
        {**contract, "intent": "IMPORT_PREFLIGHT"},
    )
    for path in preflight_support.iterdir():
        path.chmod(0o444)
    preflight_support.chmod(0o555)
    rid, sid = str(uuid4()), str(uuid4())
    execution = root / "execution"
    tag = "aah-ros-gz-bridge:" + rid
    docker = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
    image = lock["image_id"]
    inv = (
        project
        / "artifacts/phase16-i-bridge-dependency-closure-20261027/review-inventory-final/execution"
    )
    cached = json.loads((inv / "preflight.json").read_bytes())["image"]
    if cached["Id"] != image or cached["Architecture"] != "amd64":
        raise ValueError("BRIDGE_BASE_IMAGE_EVIDENCE_CHANGED")
    label = "org.adaptive-harness.bridge-integration"

    def create(stage, reference, rootfs_ro, *, name_stage=None, support_root=support):
        argv = docker + [
            "create",
            "--pull",
            "never",
            "--name",
            f"aah-bridge-{name_stage or stage}-{rid}",
            "--label",
            label + "=" + rid,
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
            "--init",
            "--ipc",
            "private",
            "--cgroupns",
            "private",
            "--security-opt",
            "no-new-privileges:true",
            "--user",
            "65532:65532" if rootfs_ro else "0:0",
            "--cap-drop",
            "ALL" if rootfs_ro else "NET_RAW",
            "--workdir",
            "/work",
            "--tmpfs",
            "/work:rw,nosuid,nodev,size=134217728,mode=0700,uid="
            + ("65532,gid=65532" if rootfs_ro else "0,gid=0"),
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=16777216,mode=1777",
            "--mount",
            f"type=bind,src={support_root},dst=/opt/harness,readonly",
        ]
        if rootfs_ro:
            argv += ["--read-only"]
        else:
            argv += [
                "--mount",
                f"type=bind,src={execution}/repository,dst=/opt/bridge-repository,readonly",
            ]
        return argv + [
            "--entrypoint",
            "/usr/bin/python3",
            reference,
            "-B",
            "-u",
            "/opt/harness/bridge_stage.py",
            stage,
        ]

    install_name, abi_name, import_name = [
        f"aah-bridge-{name}-{rid}" for name in ("install", "abi", "import-preflight")
    ]
    commit = docker + [
        "commit",
        "--change",
        "USER " + cached["Config"]["User"],
        "--change",
        "WORKDIR " + cached["Config"]["WorkingDir"],
        "--change",
        "ENTRYPOINT " + json.dumps(cached["Config"].get("Entrypoint") or []),
        "--change",
        "CMD " + json.dumps(cached["Config"].get("Cmd") or []),
        "--change",
        "ENV LD_LIBRARY_PATH={VERIFIED_VENDOR_LIBRARY_PATH}",
        "--change",
        "LABEL " + label + "=" + rid,
        install_name,
        tag,
    ]
    commands = {
        "create_import_preflight": create(
            "install", image, False, name_stage="import-preflight", support_root=preflight_support
        ),
        "create_install": create("install", image, False),
        "create_abi": create("abi", "{VERIFIED_DERIVED_IMAGE_ID}", True),
        "commit": commit,
        "stages": {
            name: {
                "start": docker + ["start", name],
                "inspect": docker + ["inspect", name],
                "logs": docker + ["logs", name],
                "stop": docker + ["stop", "--time", "5", name],
                "kill_if_owned_running": docker + ["kill", name],
                "remove_if_owned_stopped": docker + ["rm", name],
            }
            for name in (install_name, abi_name, import_name)
        },
        "base_inspect": docker + ["image", "inspect", image],
        "derived_inspect": docker + ["image", "inspect", tag],
    }
    helper = (
        project / "artifacts/phase16-h-persistent-export-20261027/review-final/output/gz-camera"
    )
    if sha(helper) != HELPER_SHA256:
        raise ValueError("BRIDGE_EXISTING_HELPER_CHANGED")
    planned = acquisition_plan(lock, execution)
    bound = {str(lock_path): BRIDGE_LOCK_SHA256, str(helper): HELPER_SHA256}
    reuse = None
    if reuse_debs is not None:
        reuse_debs = reuse_debs.absolute()
        no_symlink_ancestors(reuse_debs)
        if not reuse_debs.is_relative_to(project / "artifacts") or ".." in reuse_debs.parts:
            raise ValueError("BRIDGE_REUSE_ARTIFACT_DIRECTORY_REQUIRED")
        proofs = []
        for row in lock["packages"]:
            path = reuse_debs / row["filename"]
            proofs.append(verify_deb_artifact(path, row))
            bound[str(path)] = row["sha256"]
        for name in (
            "receipt.json",
            "ledger.json",
            "separate-process-restore.json",
            "final-report.json",
            "audit.sqlite3",
        ):
            path = reuse_debs.parent / name
            bound[str(path)] = sha(path)
        prior_ledger = json.loads((reuse_debs.parent / "ledger.json").read_bytes())
        if prior_ledger["status"] != "HALTED":
            raise ValueError("BRIDGE_PRIOR_HALTED_RECORD_EXPECTED")
        reuse = {
            "source_dir": str(reuse_debs),
            "proofs": proofs,
            "prior_session_id": prior_ledger["session_id"],
            "prior_run_id": prior_ledger["run_id"],
            "downloaded_again": False,
        }
        planned = {
            "requests_maximum": 0,
            "download_bytes_maximum": 0,
            "automatic_retries": 0,
            "packages": [
                {**row, "source": str(reuse_debs / row["filename"])} for row in lock["packages"]
            ],
            "reuse_verified_count": len(proofs),
            "reuse_verified_bytes": sum(p["bytes"] for p in proofs),
            "network_commands": [],
            "network_permitted": False,
        }
    for r in lock["repositories"]:
        path = Path(r["path"])
        if sha(path) != r["sha256"]:
            raise ValueError("BRIDGE_SIGNED_INDEX_CHANGED")
        bound[str(path)] = r["sha256"]
        bound[r["proof"]] = sha(Path(r["proof"]))
    for r in lock["signature_proofs"]:
        if sha(Path(r["path"])) != r["sha256"]:
            raise ValueError("BRIDGE_SIGNATURE_PROOF_CHANGED")
        bound[r["path"]] = r["sha256"]
    for name in [
        "native-solver-verified.json",
        "solver-verified.stdout",
        "final-report.json",
        "lock-integrity.json",
    ]:
        path = lock_path.parent / name
        bound[str(path)] = sha(path)
    for path in [
        Path(lock["actual_status"]["path"]),
        inv / "preflight.json",
        inv / "receipt.json",
        inv / "ledger.json",
        inv / "separate-process-restore.json",
        project / "AGENTS.md",
        Path(__file__),
        project / "scripts/bridge_runtime_guest.py",
        project / "scripts/run_bridge_runtime_review.py",
        project / "src/adaptive_agent_harness/porting/bridge_integration.py",
        project / "src/adaptive_agent_harness/porting/apt_repository.py",
        *support.iterdir(),
        *preflight_support.iterdir(),
    ]:
        bound[str(path)] = sha(path)
    tools = {}
    for name in (("curl",) if reuse is None else ()) + (
        "docker",
        "gpg",
        "gpgv",
        "dpkg-deb",
        "apt-get",
    ):
        path = Path("/usr/bin") / name
        tools[str(path)] = sha(path)
        bound[str(path)] = tools[str(path)]
    policy = DevTestBuildKitWatchdogPolicy().model_dump(mode="json")
    scope = {
        "operation": "BRIDGE_LOCKED_DEB_ACQUISITION_INSTALL_DERIVED_OCI_ABI",
        "mode": "DEV_TEST",
        "run_id": rid,
        "session_id": sid,
        "project_root": str(project),
        "execution_root": str(execution),
        "expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
        "lock_path": str(lock_path),
        "lock_sha256": BRIDGE_LOCK_SHA256,
        "implementation_sha256": implementation_hash(),
        "base_image_id": image,
        "base_config_rootfs_sha256": content_hash(
            {"config": cached["Config"], "rootfs": cached["RootFS"]}
        ),
        "helper_sha256": HELPER_SHA256,
        "helper_identity": {
            "inode": helper.stat().st_ino,
            "device": helper.stat().st_dev,
            "uid": helper.stat().st_uid,
            "gid": helper.stat().st_gid,
            "mode": oct(helper.stat().st_mode & 0o777),
        },
        "helper_recompile": False,
        "tools_sha256": tools,
        "acquisition": planned,
        "reuse": reuse,
        "controller": {
            "path": str(project / "scripts/run_bridge_runtime_review.py"),
            "argv": [
                str(project / ".venv/bin/python"),
                "-m",
                "scripts.run_bridge_runtime_review",
                str(root / "execution-approval-request.json"),
                "--review-sha256",
                "{APPROVED_REVIEW_SHA256}",
                "--approvals",
                "{EXTERNAL_EXPLICIT_APPROVED_GRANTS_PATH}",
            ],
            "recovery_dispatch_requires_zero_network": True,
        },
        "commands": commands,
        "commands_sha256": content_hash(commands),
        "resource_policy": policy,
        "maximum_session_seconds": 900,
        "install_container_seconds": 240,
        "import_preflight_seconds": 30,
        "maximum_import_preflight_containers": 1,
        "maximum_containers": 3,
        "ABI_container_seconds": 60,
        "commit_seconds": 60,
        "maximum_install_containers": 1,
        "maximum_ABI_containers": 1,
        "maximum_image_commits": 1,
        "maximum_concurrent_containers": 1,
        "automatic_retries": 0,
        "maximum_guest_log_bytes": 33554432,
        "maximum_installed_status_bytes": 16777216,
        "image_tag": tag,
        "container_cpu_cores": 2,
        "container_memory_bytes": 3221225472,
        "container_swap_bytes": 0,
        "container_pids": 128,
        "audit_contract": "STRICT_COMMIT_V1; Critical5s; WAL/FULL; bounded Queue32; Drain/checkpoint/count/hashchain/independent-process Receipt+Ledger restore",
        "stages": [
            "Revalidate exact review, implementation, tools, Lock, signatures, cached indexes, Helper, Base image/config/rootfs, ownership and current RAM/PSI/Swap/disk",
            "Durable SESSION_OPEN; exclusive claim records each failed dispatch against budget; no resume/reset",
            "For each of 13 DEBs, reuse only verified artifact or durable CONNECT_NETWORK then single exact curl; preserve partial; SHA/size/control/fsync/noreplace publish",
            "Build/sign/verify exact file:// local repository using existing apt_repository; derived signing is not upstream provenance; bind generated manifest/hash receipt before installation",
            "Durable INSTALL_ENVIRONMENT; create/install one network-none root container; enforce CPU/RAM/PID/cgroup; verify exact status delta 1388->1401 and existing /opt runtime file hashes; stop and confirm exit0",
            "Durable BUILD_IMAGE; commit only owned stopped install container; restore base User/WorkingDir/Entrypoint/Cmd; require new image ID/Descriptor digest and base layer-prefix lineage; no base export/rebuild or registry access",
            "Durable INVOKE_TOOL; one readonly UID65532 derived-image ABI container; verify all 13 installed versions, Bridge ELF/ldd/ctypes Image/CameraInfo/RMW and --help exit0; no bridge topics or simulation",
            "Durable TERMINATE_AGENT; stop/kill only owned still-running containers, verify descendants reaped before deleting; foreign resources untouched; preserve derived image quarantined on failure",
            "Drain/checkpoint/hash-chain/row-writer agreement; immutable Receipt/Ledger with separately restored completion proof; base/helper/inputs unchanged before declaring VERIFIED",
        ],
        "late_binding": {
            "vendor_library_path": "Only successful install-stage runtime_library_path: sorted actual /opt/ros/jazzy/opt/gz_*_vendor/lib directories (plus existing architecture subdirs), followed by unchanged Base LD_LIBRARY_PATH; reject newline/whitespace/outside-prefix/symlink escape; substitute only the single ENV value token",
            "derived_image_id": "Only actual ID returned by approved owned commit, with owner label, layer-prefix and manifest/config verification; substitute only that single argv token",
            "repository": "Exactly 13 hash/control-verified Lock payloads; generated file:// Packages+Release/InRelease+ephemeral public key bound in pre-install receipt; no external repository configuration",
            "ABI_installed_status": "Must match successful install-stage after-status SHA and exact Lock versions; no uncontrolled new package state",
        },
        "scope_exclusions": [
            "new metadata/redirects/alternate URL requests",
            "upgrades/downgrades/removals",
            "Helper/PX4/Gazebo compile",
            "Gazebo/PX4/camera/vision Agent execution",
            "host APT, DNS, CA or proxy changes",
            "Docker socket or host RW/project mount in guest",
            "foreign Docker resources, pruning or base image deletion",
            "Git stage/commit/push",
        ],
        "daemon_resources": "Container CPU/RAM/PID are hard limits. Commit is daemon work observed by Balanced Watchdog; no claim of daemon-wide hard cgroup limits.",
        "camera_plan": {
            "width": 384,
            "height": 288,
            "fps": 30,
            "frames": 120,
            "storage_max_bytes": 67108864,
            "actual_image_received": False,
            "DATA_FIT_PASS": False,
            "separate_live_approval_required": True,
        },
        "import_preflight_contract": {
            "helper_module_sha256": contract["helper_sha256"],
            "guest_argv_identical_to_install": True,
            "UID_GID": "0:0",
            "python_executable": "/usr/bin/python3",
            "PYTHONSAFEPATH": "1",
            "script_helper_Lock_and_plan_bytes_identical": True,
            "guest_mount_paths_identical": True,
            "rootfs_policy_identical": "writable overlay; readonly support/repository binds",
            "only_differences": [
                "owned container name",
                "host support copy path",
                "sealed loader contract intent IMPORT_PREFLIGHT vs EXECUTE_STAGE",
            ],
            "APT_install_invocations": 0,
            "installation_success": False,
            "install_gate": "Require preflight import success, exact helper SHA, UID/GID, Python safe-path, readonly mount and kernel resource evidence before INSTALL_ENVIRONMENT dispatch",
        },
    }
    scope["stages"].insert(
        4,
        "Durable INVOKE_TOOL IMPORT_PREFLIGHT; use identical install guest command/security environment with sealed IMPORT_PREFLIGHT intent; verify import/Lock plan without APT or filesystem mutation; stop on failure",
    )
    if reuse is not None:
        scope["operation"] = "BRIDGE_SAFE_PATH_IMPORT_RECOVERY_REUSE_INSTALL_DERIVED_OCI_ABI"
        scope["stages"][2] = (
            "Reverify all 13 retained DEB size/SHA/control and exact Lock; build a new signed file:// repository without downloads; preserve every original artifact"
        )
        scope["scope_exclusions"].insert(0, "All network requests and DEB downloads")
    scope_sha = content_hash(scope)
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=scope_sha,
            approved_by="USER_APPROVAL_REQUIRED",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
        ).model_dump(mode="json")
        for a in [
            "SESSION_OPEN",
            "CONNECT_NETWORK",
            "INSTALL_ENVIRONMENT",
            "BUILD_IMAGE",
            "INVOKE_TOOL",
            "TERMINATE_AGENT",
        ]
        if reuse is None or a != "CONNECT_NETWORK"
    ]
    ledger = {
        "status": "PREPARED",
        "run_id": rid,
        "session_id": sid,
        "scope_sha256": scope_sha,
        "requests_used": 0,
        "install_used": 0,
        "image_commits_used": 0,
        "ABI_probes_used": 0,
        "import_preflights_used": 0,
        "prior_sessions_reused": False,
    }
    save(root / "prepared-ledger.json", ledger)
    bound[str(root / "prepared-ledger.json")] = sha(root / "prepared-ledger.json")
    review = root / "execution-approval-request.json"
    save(
        review,
        {
            "status": "REQUESTED_NOT_AUTHORIZED",
            "scope": scope,
            "scope_sha256": scope_sha,
            "bound_files": bound,
            "approvals": grants,
        },
    )
    validate_review(review, sha(review))
    print(
        json.dumps(
            {"review": str(review), "sha256": sha(review), "status": "PREPARED_NO_EXECUTION"}
        )
    )
    return review


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reuse-debs", type=Path)
    args = parser.parse_args()
    prepare(args.output, reuse_debs=args.reuse_debs)
