"""Prepare one offline DEV_TEST review; never grant approval or dispatch Docker work."""

import hashlib
import inspect
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.apt_repository import DebianPackageLock
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.contracts.px4_compile import PX4CompilePaths, PX4SourceMount
from adaptive_agent_harness.porting import apt_repository
from adaptive_agent_harness.porting.px4_plugin_recovery import render_guest_graph_helpers
from adaptive_agent_harness.porting.px4_runtime_image import runtime_context_inventory
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.managed import implementation_hash


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)


def validate_review(path, expected_sha256):
    """Read-only preflight, also required immediately before recording any grants."""
    if path.is_symlink() or sha(path) != expected_sha256:
        raise ValueError("EXACT_REVIEW_SHA_MISMATCH")
    review = json.loads(path.read_bytes())
    scope = review["scope"]
    if content_hash(scope) != review["scope_sha256"]:
        raise ValueError("REVIEW_SCOPE_CHANGED")
    if datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"]):
        raise ValueError("REVIEW_EXPIRED")
    project = Path(scope["project_root"])
    if implementation_hash() != scope["implementation_sha256"]:
        raise ValueError("IMPLEMENTATION_CHANGED")
    for name, digest in review["bound_files"].items():
        item = project / name
        if item.is_symlink() or sha(item) != digest:
            raise ValueError("BOUND_FILE_CHANGED:" + name)
    paths = PX4CompilePaths.model_validate(scope["compile_paths"])
    if paths.create_argv() != scope["container_argv"]["create"]:
        raise ValueError("CONTAINER_COMMAND_CHANGED")
    template = json.loads((paths.prepared_root / "checkpoint-binding-template.json").read_bytes())
    repository = next(
        p.source for p in paths.source_mounts if p.destination.endswith("/repository")
    )
    for name, digest in template["repository_hashes"].items():
        if sha(repository / name) != digest:
            raise ValueError("REPOSITORY_CHANGED:" + name)
    for mount in paths.source_mounts:
        if "/source/" in mount.destination:
            prefix = Path(mount.destination).name
            for name, digest in template["source_hashes"].items():
                if name.startswith(prefix + "/") and sha(mount.source / Path(name).name) != digest:
                    raise ValueError("SOURCE_CHANGED:" + name)
    if (
        content_hash(runtime_context_inventory(Path(scope["build_context_source"])))
        != scope["original_context_sha256"]
    ):
        raise ValueError("PRESERVED_CONTEXT_CHANGED")
    root = Path(scope["output_root"])
    if (root / "execution-marker.json").exists():
        raise ValueError("SESSION_ALREADY_CLAIMED_CHECK_EXISTING_LEDGER_NO_REPLAY")
    return review


def main():
    project = Path(__file__).resolve().parents[1]
    artifacts = project / "artifacts"
    root = artifacts / ("phase13-gst-camera-runtime-completion-20261022-" + uuid4().hex[:8])
    root.mkdir(mode=0o700)  # Exclusive: preserve every earlier preparation and execution.
    prior = artifacts / "phase13-ubuntu-404-recovery-20261022"
    lock_path = (
        artifacts / "phase13-gstreamer-plugin-recovery-20261022/preparation-v2/package-lock.json"
    )
    lock = json.loads(lock_path.read_bytes())
    if sha(lock_path) != "70ddb17e5a3ba52e58103b528f477c2bf5720220ba5d945aa67a6e928ea5dd67":
        raise ValueError("ORIGINAL_LOCK_CHANGED")
    closure = json.loads((prior / "closure-validation.json").read_bytes())
    if (lock["count"], lock["upgrades"], lock["removals"], len(closure["packages"])) != (
        25,
        0,
        0,
        25,
    ):
        raise ValueError("PACKAGE_CLOSURE_NOT_25")
    if closure["status"] != "GSTREAMER_DEPENDENCIES_VERIFIED":
        raise ValueError("DEPENDENCY_CLOSURE_NOT_VERIFIED")
    preservation = {}
    for directory in (
        prior,
        artifacts / "phase13-gstreamer-plugin-recovery-20261022",
        artifacts / "phase13-simulation-mount-evidence-20261022/review-final",
    ):
        for path in sorted(directory.rglob("*")):
            if path.is_file() and not path.is_symlink():
                preservation[str(path.relative_to(project))] = sha(path)
    save(root / "preservation-before.json", preservation)
    keyring = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
    home = root / "signature-home"
    home.mkdir(mode=0o700)
    metadata = root / "metadata-verification"
    metadata.mkdir()
    signed_records, signature_results = [], []
    for suite in ("noble", "noble-updates", "noble-security", "snapshot"):
        release = prior / (
            "snapshot-InRelease" if suite == "snapshot" else f"metadata/{suite}-InRelease"
        )
        index = prior / (
            "snapshot-main-Packages" if suite == "snapshot" else f"metadata/{suite}-main-Packages"
        )
        plain = metadata / (suite + "-Release")
        argv = [
            "/usr/bin/gpgv",
            "--homedir",
            str(home),
            "--status-fd",
            "1",
            "--keyring",
            str(keyring),
            "--output",
            str(plain),
            str(release),
        ]
        result = subprocess.run(argv, capture_output=True, check=True, timeout=15)
        if b"VALIDSIG F6ECB3762474EDA9D21B7022871920D1991BC93C " not in result.stdout:
            raise ValueError("UBUNTU_SIGNATURE_IDENTITY_MISMATCH")
        rows = apt_repository.parse_deb822(plain.read_bytes())[0]["SHA256"].splitlines()
        entries = [r.split() for r in rows if r.strip()]
        if [sha(index), str(index.stat().st_size), "main/binary-amd64/Packages"] not in entries:
            raise ValueError("SIGNED_PACKAGES_INDEX_HASH_MISMATCH:" + suite)
        signed_records.extend(apt_repository.parse_deb822(index.read_bytes()))
        signature_results.append(
            {
                "suite": suite,
                "release": str(release),
                "sha256": sha(release),
                "index": str(index),
                "index_sha256": sha(index),
                "signature": result.stdout.decode(),
            }
        )
    lookup = {
        (r.get("Package"), r.get("Version"), r.get("Architecture"), r.get("SHA256"))
        for r in signed_records
    }
    package_inputs = []
    locks = []
    for row in lock["packages"]:
        identity = tuple(row[k] for k in ("package", "version", "architecture", "sha256"))
        if identity not in lookup:
            raise ValueError("PACKAGE_NOT_IN_SIGNED_OFFICIAL_METADATA:" + row["package"])
        acquired = [r for r in closure["packages"] if r["package"] == row["package"]]
        if len(acquired) != 1 or any(
            acquired[0][k] != row[k]
            for k in ("version", "architecture", "sha256", "bytes", "filename")
        ):
            raise ValueError("CLOSURE_LOCK_MISMATCH")
        source = project / acquired[0]["verified_path"]
        if (
            source.is_symlink()
            or source.stat().st_nlink != 1
            or source.stat().st_size != row["bytes"]
            or sha(source) != row["sha256"]
        ):
            raise ValueError("ACQUIRED_PACKAGE_CHANGED")
        control = apt_repository._control(source)
        if any(
            control[k] != row[j]
            for k, j in (
                ("Package", "package"),
                ("Version", "version"),
                ("Architecture", "architecture"),
            )
        ):
            raise ValueError("PACKAGE_CONTROL_MISMATCH")
        item = DebianPackageLock(
            package=row["package"],
            version=row["version"],
            architecture=row["architecture"],
            filename=row["filename"],
            size_bytes=row["bytes"],
            sha256=row["sha256"],
        )
        locks.append(item)
        package_inputs.append({**item.model_dump(mode="json"), "source": str(source)})
    repository = root / "repository"
    apt_repository.build_repository(
        Path(package_inputs[0]["source"]).parent, repository, tuple(locks)
    )
    apt_repository.sign_repository(repository, tuple(locks))
    save(
        root / "package-validation.json",
        {
            "status": "25_LOCAL_DEBS_REVERIFIED",
            "packages": package_inputs,
            "official_signatures": signature_results,
            "new_downloads": 0,
            "upgrades": 0,
            "removals": 0,
        },
    )
    source = (
        artifacts / "phase13-source-build-20261021/execution-not-authorized/sources/PX4-Autopilot"
    )
    revision = (
        subprocess.run(
            ["/usr/bin/git", "-C", str(source), "rev-parse", "HEAD"],
            capture_output=True,
            check=True,
            timeout=5,
        )
        .stdout.decode()
        .strip()
    )
    if revision != "d6f12ad1c4f70ad3230afd7d86e971421e02fef4":
        raise ValueError("PX4_REVISION_CHANGED")
    source_mounts = [
        (source / "src/modules/simulation/gz_plugins/gstreamer", "gstreamer"),
        (source / "src/modules/simulation/gz_msgs", "gz_msgs"),
    ]
    prior_plan = json.loads((prior / "next-plugin-stage-plan.json").read_bytes())
    source_hashes = {}
    for name, expected in prior_plan["source_sha256"].items():
        if sha(project / name) != expected:
            raise ValueError("PX4_SOURCE_CHANGED:" + name)
    for directory, name in source_mounts:
        for path in sorted(directory.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise ValueError("UNEXPECTED_SOURCE_ENTRY")
            source_hashes[name + "/" + path.name] = sha(path)
    context = artifacts / "phase13-runtime-dev-session-b9520db6-a0b1-4456-889f-b8bf9b622ef7/context"
    inventory = runtime_context_inventory(context)
    inventory_path = (
        artifacts / "phase13-oci-image-acceptance-20261022/qualification-02/source-inventory.json"
    )
    if inventory != json.loads(inventory_path.read_bytes()):
        raise ValueError("ORIGINAL_RUNTIME_CONTEXT_CHANGED")
    if (
        content_hash(inventory)
        != "dcda04d808b34edd54d7476d0f9a4101033aaa91bc46dcd7214861c8bbc9ac94"
    ):
        raise ValueError("ORIGINAL_CONTEXT_DIGEST_CHANGED")
    save(root / "preserved-context-inventory.json", inventory)
    prepared = root / "prepared"
    prepared.mkdir()
    shutil.copyfile(
        project / "scripts/phase13_gst_camera_guest.py", prepared / "compile_checkpoint_driver.py"
    )
    helpers = (
        "from __future__ import annotations\nimport re\n"
        + render_guest_graph_helpers()
        + "\n"
        + inspect.getsource(apt_repository.validate_package_install_plan)
        + inspect.getsource(apt_repository.validate_install_plan)
    )
    (prepared / "helpers.py").write_text(helpers)
    (prepared / "CMakeLists.txt").write_text("""cmake_minimum_required(VERSION 3.22)
project(AAHGstCameraRecovery LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
find_package(gz-transport13 REQUIRED)
find_package(gz-sim8 REQUIRED)
find_package(gz-sensors8 REQUIRED)
find_package(gz-plugin2 REQUIRED COMPONENTS register)
set(GZ_TRANSPORT_TARGET "gz-transport13::gz-transport13")
set(GZ_SIM_TARGET "gz-sim8::gz-sim8")
set(GZ_SENSORS_TARGET "gz-sensors8::gz-sensors8")
set(GZ_PLUGIN_TARGET "gz-plugin2::gz-plugin2")
add_subdirectory(/opt/aah-input/source/gz_msgs gz_msgs)
add_subdirectory(/opt/aah-input/source/gstreamer gstreamer)
""")
    run_id = str(uuid4())
    image_run_ids = [str(uuid4()), str(uuid4())]
    repository_hashes = {
        str(p.relative_to(repository)): sha(p) for p in repository.rglob("*") if p.is_file()
    }
    binding = {
        "review_sha256": "DERIVE_FROM_EXACT_APPROVED_REVIEW_SHA256",
        "run_id": run_id,
        "packages": [p.model_dump(mode="json") for p in locks],
        "base_status_sha256": lock["base_status_sha256"],
        "source_hashes": source_hashes,
        "repository_hashes": repository_hashes,
    }
    save(prepared / "checkpoint-binding-template.json", binding)
    base = "sha256:ce75ccdd79d8c77a148856ef0b22f3e61c1dbe3962099a1e83ccda2fd121fee5"
    paths = PX4CompilePaths(
        run_id=run_id,
        image_id=base,
        prepared_root=prepared,
        artifact_root=root / "binding",
        execution_root=root / "execution",
        owner_uid=os.getuid(),
        source_mounts=tuple(
            [
                PX4SourceMount(source=p, destination="/opt/aah-input/source/" + n)
                for p, n in source_mounts
            ]
            + [PX4SourceMount(source=repository, destination="/opt/aah-input/repository")]
        ),
    )
    name = "aah-px4-compile-" + run_id
    docker = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
    now = datetime.now(UTC)
    tool = (
        artifacts / "phase13-buildkit-session-integration-20261022/tools/buildx-v0.30.1.linux-amd64"
    )
    scope = {
        "run_id": run_id,
        "execution_mode": "DEV_TEST",
        "status": "REQUESTED",
        "created_at": now.isoformat(),
        "implementation_sha256": implementation_hash(),
        "expires_at": (now + timedelta(hours=12)).isoformat(),
        "session_seconds": 3600,
        "project_root": str(project),
        "output_root": str(root),
        "actions_requested": [
            "SESSION_OPEN",
            "INSTALL_ENVIRONMENT",
            "BUILD_IMAGE",
            "TERMINATE_AGENT",
        ],
        "download_or_live_authority": False,
        "network": "none",
        "packages": binding["packages"],
        "original_lock": str(lock_path),
        "original_lock_sha256": sha(lock_path),
        "installed_base_image": base,
        "preserved_runtime_image": "sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4",
        "source_revision": revision,
        "source_hashes": source_hashes,
        "build_roots": ["GstCameraSystem"],
        "allowed_dependencies": ["px4_gz_msgs"],
        "build_context_source": str(context),
        "preserved_inventory_sha256": sha(inventory_path),
        "original_context_sha256": content_hash(inventory),
        "compile_paths": paths.model_dump(mode="json"),
        "container_argv": {
            "create": paths.create_argv(),
            "start": docker + ["start", "--attach", name],
            "inspect": docker + ["inspect", name],
            "export": docker + ["cp", name + ":/work/gst-camera/.", str(root / "execution/export")],
            "stop": docker + ["stop", "--time", "1", name],
            "kill": docker + ["kill", name],
            "remove": docker + ["rm", name],
        },
        "limits": {
            "cpu_cores": 2,
            "cpu_affinity": [0, 1],
            "ram_bytes": 3221225472,
            "swap_bytes": 0,
            "pids": 128,
            "install_and_compile_seconds_per_attempt": 600,
            "export_seconds": 120,
            "cleanup_seconds": 5,
            "image_build_seconds": 600,
            "image_verification_seconds": 300,
        },
        "watchdog": DevTestBuildKitWatchdogPolicy().model_dump(mode="json"),
        "maximum_compile_attempts": 2,
        "maximum_image_attempts": 2,
        "image_run_ids": image_run_ids,
        "automatic_retry": False,
        "repairable": [
            "CMAKE_CONFIGURE_ERROR",
            "BUILD_SCRIPT_ERROR",
            "LOCAL_PATH_ERROR",
            "BUILDKIT_SESSION_UNAVAILABLE",
            "LOCAL_BASE_RESOLUTION",
            "TEST_FAILED",
        ],
        "repair_policy": "Only wrapper/guest packaging fixes, bounded by unchanged source/25DEBs/base/resources/targets; append diff/hash/test/audit before a manually selected second attempt; new container ID, no ledger reset. Scope changes require a new review.",
        "halt_on": [
            "RESOURCE_LIMIT_OR_PRESSURE",
            "INPUT_OR_OUTPUT_INTEGRITY",
            "CLEANUP_FAILURE",
            "UNREVIEWED_TARGET_OR_PACKAGE",
            "SECOND_IDENTICAL_FAILURE",
            "EXPIRED_APPROVAL",
        ],
        "export_policy": "Stop and verify ownership and PID=0; copy plugin/evidence/receipt before deletion; compare host/guest bytes and hash; append SQLite Audit and durable host Receipt plus new Runtime Manifest, then remove exact owned container. On export failure preserve stopped owned container at most24h for explicit recovery, never resume automatically; halt session.",
        "derived_binding_policy": "The sole replacement of review_sha256 in the bound checkpoint template is the exact approved review file SHA256. Source, repository and package records must remain byte-identical.",
        "runtime_delta_policy": {
            "new_context_root": str(root / "runtime-context"),
            "allowed_new_file": "runtime/lib/libGstCameraSystem.so",
            "preserve_all_existing_inventory_records": True,
            "recipe_unchanged": True,
            "new_runtime_shared_libraries": [],
            "missing_runtime_library_action": "HALT_AND_PREPARE_EXACT_NEW_LIBRARY_REVIEW",
            "required_checks": [
                "ELF64_AMD64_ET_DYN",
                "DT_NEEDED_ALL_RESOLVE_IN_ORIGINAL_BASE_OR_BUNDLE",
                "HARMONIC_ABI",
                "GzPluginHook_DEFINED",
                "custom::GstCameraSystem_ALIAS",
                "NO_BUILD_RPATH_RUNPATH",
                "ldd-r",
                "RTLD_NOW_NO_GAZEBO_PROCESS",
            ],
        },
        "image_policy": {
            "executor": "RuntimeBuildSessionExecutor / BuildSessionAuthority / BuildxSessionClient",
            "recipe": str(context / "Dockerfile.runtime"),
            "recipe_sha256": sha(context / "Dockerfile.runtime"),
            "local_base_oci": str(
                artifacts / "phase13-buildkit-session-integration-20261022/local-base-oci"
            ),
            "buildx": str(tool),
            "buildx_sha256": sha(tool),
            "pull": False,
            "copy_only": True,
            "daemon_hard_cpu_ram_limits": False,
            "protection": "Existing DEV_TEST Balanced host watchdog; COPY only, no RUN/container workload in image builder",
            "derived_child_scope_policy": "After verified export, compute exact new Bundle/context/inventory hashes from preserved inventory plus the sole exported plugin. Bind child DevBuildSessionScope and BUILD approval to parent review SHA and these derived hashes; existing authority limits COPY-only attempts and appends its own fresh SQLite ledger. No prior grants reused.",
            "qualification": [
                "local OCI blob/config/layer digests",
                "base diffID prefix",
                "image ID and OCI Manifest Descriptor digest pinned separately",
                "image save and verify_runtime_image_archive full file/link/mode/SHA inventory",
                "original environment/user/policy/type hashes unchanged",
            ],
        },
        "evidence_outputs": [
            "execution-marker.json",
            "approval-grants.json",
            "session-ledger.json",
            "session-audit.sqlite3",
            "execution/receipt.json",
            "runtime-manifest.json",
            "image-session/build-session.sqlite",
            "qualified-image-proof.json",
            "final-report.json",
        ],
        "forbidden": [
            "external downloads",
            "package upgrades/removals",
            "full PX4 build",
            "other plugin rebuilds",
            "ROS2 type regeneration",
            "Gazebo/PX4/DDS live",
            "host administrative changes",
            "old image/bundle/evidence modification or deletion",
            "git stage/commit/push",
        ],
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    bound = {str(p.relative_to(project)): sha(p) for p in prepared.iterdir() if p.is_file()}
    for name in (
        "scripts/phase13_gst_camera_guest.py",
        "scripts/prepare_phase13_gst_camera_review.py",
        "src/adaptive_agent_harness/porting/px4_plugin_recovery.py",
        "src/adaptive_agent_harness/porting/apt_repository.py",
        "src/adaptive_agent_harness/porting/build_session.py",
        "src/adaptive_agent_harness/porting/runtime_build_session.py",
        "src/adaptive_agent_harness/runtime/px4_checkpoint_docker.py",
        "src/adaptive_agent_harness/runtime/build_cleanup.py",
        "src/adaptive_agent_harness/runtime/buildkit_observation.py",
        "src/adaptive_agent_harness/runtime/buildx_session.py",
        "src/adaptive_agent_harness/contracts/px4_compile.py",
        "src/adaptive_agent_harness/contracts/build_session.py",
    ):
        bound[name] = sha(project / name)
    bound[str(lock_path.relative_to(project))] = sha(lock_path)
    bound[str(keyring)] = sha(keyring)
    bound["/usr/bin/docker"] = sha(Path("/usr/bin/docker"))
    review = root / "execution-approval-request.json"
    save(
        review,
        {
            "scope": scope,
            "scope_sha256": content_hash(scope),
            "bound_files": bound,
            "execution_authority": False,
            "prior_download_approval_reused": False,
        },
    )
    append_attempt_audit(
        root / "preparation-audit.sqlite3",
        {
            "kind": "OFFLINE_REVIEW_PREPARED",
            "review_sha256": sha(review),
            "scope_sha256": content_hash(scope),
            "packages": 25,
            "containers_started": 0,
            "installs": 0,
            "image_builds": 0,
        },
    )
    save(
        root / "preparation-audit-validation.json",
        verify_attempt_audit(root / "preparation-audit.sqlite3", 1),
    )
    changed = [n for n, digest in preservation.items() if sha(project / n) != digest]
    if changed:
        raise ValueError("HISTORICAL_EVIDENCE_CHANGED:" + repr(changed))
    save(
        root / "preparation-result.json",
        {
            "status": "INTEGRATED_DEV_TEST_REVIEW_PREPARED_APPROVAL_REQUIRED",
            "run_id": run_id,
            "review_sha256": sha(review),
            "packages_verified": 25,
            "new_downloads": 0,
            "historical_files_preserved": len(preservation),
            "original_lock_unchanged": True,
            "GST_CAMERA_PLUGIN_VERIFIED": "NOT_RUN",
            "RUNTIME_OCI_IMAGE_VERIFIED": "NOT_RUN",
            "GAZEBO_LIVE_REVIEW_READY": False,
            "Gazebo_Discovery": "NOT_RUN",
            "CPU_RAM": None,
            "cleanup": "NO_CONTAINERS_CREATED",
            "Phase6A": "BLOCKED / INCONCLUSIVE",
        },
    )
    print(json.dumps({"root": str(root), "review_sha256": sha(review), "run_id": run_id}))


if __name__ == "__main__":
    main()
