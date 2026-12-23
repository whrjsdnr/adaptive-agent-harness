"""Prepare exact local-payload/content/probe review. No grants, installation or Docker."""

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from scripts.inspect_vision_dependencies import inspect_installed_cv2
from scripts.prepare_bridge_direct_abi_review import prepare
from scripts.prepare_bridge_runtime_review import save, sha, validate_review

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.build_backends import verified_members
from adaptive_agent_harness.porting.vision_dependencies import (
    CORE_GUEST_PATH,
    CORE_MEMBER,
    OPERATION,
    mount_access_contract,
)
from adaptive_agent_harness.porting.vision_packaging import verify_camera_package
from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content


def prepare_wheel_mount_copies(root: Path, rows: list[dict]) -> list[dict]:
    """Expose new exact-byte0444 files, preserving private original cache modes."""
    no_symlink_ancestors(root)
    root.mkdir(mode=0o755)
    copied = []
    for row in rows:
        original = Path(row["path"])
        target = root / original.name
        with regular_file(original.parent, original.name) as source, target.open("xb") as dest:
            digest = hashlib.sha256()
            count = 0
            while chunk := source.read(1024**2):
                count += len(chunk)
                if count > row["size_bytes"]:
                    raise ValueError("VISION_WHEEL_COPY_SIZE")
                digest.update(chunk)
                dest.write(chunk)
            dest.flush()
            os.fsync(dest.fileno())
        if count != row["size_bytes"] or digest.hexdigest() != row["sha256"]:
            raise ValueError("VISION_WHEEL_COPY_CHANGED")
        target.chmod(0o444)
        copied.append({**row, "path": str(target), "original_source_path": str(original)})
    root.chmod(0o555)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return copied


def preserve_work_noexec(argv: list[str]) -> list[str]:
    """Propose explicit noexec; never widen /work execution rights."""
    result = list(argv)
    indices = [
        i + 1
        for i, value in enumerate(argv[:-1])
        if value == "--tmpfs" and argv[i + 1].startswith("/work:")
    ]
    if len(indices) != 1:
        raise ValueError("VISION_NATIVE_TMPFS_COMMAND_AMBIGUOUS")
    index = indices[0]
    point, value = result[index].split(":", 1)
    options = value.split(",")
    if "exec" in options:
        raise ValueError("VISION_WORK_EXEC_FORBIDDEN")
    if "noexec" not in options:
        options.append("noexec")
    result[index] = point + ":" + ",".join(options)
    return result


def prepare_core_extension(root: Path, wheel: dict) -> dict:
    artifact = WheelArtifact(
        name=wheel["name"],
        version=wheel["version"],
        filename=Path(wheel["path"]).name,
        sha256=wheel["sha256"],
        size_bytes=wheel["size_bytes"],
    )
    members = verified_members(Path(wheel["path"]).parent, artifact, limit=64 * 1024**2)
    raw = members[CORE_MEMBER]
    authorize_packaging_content(
        CORE_MEMBER,
        raw,
        name=wheel["name"],
        version=wheel["version"],
        wheel_sha256=wheel["sha256"],
        runtime_sha256=None,
    )
    no_symlink_ancestors(root)
    root.mkdir(mode=0o755)
    path = root / Path(CORE_MEMBER).name
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o444)
    elf = subprocess.run(
        ["/usr/bin/readelf", "-h", "-d", "-V", str(path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout
    if "ELF64" not in elf or "X86-64" not in elf:
        raise ValueError("VISION_CORE_ELF_ARCHITECTURE")
    save(
        root / "static-elf.json",
        {
            "scope": "STATIC_ONLY_NOT_OCI_LOAD",
            "sha256": sha(path),
            "ELF_DT_NEEDED_SYMBOL_VERSIONS": elf,
            "Wheel_RECORDED_member": CORE_MEMBER,
            "license_files": {
                n: hashlib.sha256(b).hexdigest()
                for n, b in members.items()
                if "LICENSE" in n.upper()
            },
        },
    )
    (root / "static-elf.json").chmod(0o444)
    root.chmod(0o555)
    return {
        "host_path": str(path),
        "guest_path": CORE_GUEST_PATH,
        "member": CORE_MEMBER,
        "sha256": sha(path),
        "size_bytes": len(raw),
        "wheel_sha256": wheel["sha256"],
        "version": wheel["version"],
        "init_sha256": hashlib.sha256(members["pydantic_core/__init__.py"]).hexdigest(),
        "policy": "ONLY_THIS_NATIVE_EXTENSION_RO_BIND; unchanged package init in noexec work; no privileged/remount/memfd",
    }


def prepare_vision(
    root: Path,
    *,
    native_reuse: Path | None = None,
    wheel_reuse: Path | None = None,
    native_extension_overlay: bool = False,
):
    if not native_extension_overlay:
        raise ValueError("VISION_NATIVE_OVERLAY_REQUIRES_NEW_REVIEW_SCOPE")
    project = Path.cwd()
    prior = project / "artifacts/phase16-j-dependency-closure-20261028/prepared-final"
    package = project / "artifacts/phase16-j-vision-packaging-20261028/final-package/camera-package"
    verify_camera_package(package)
    review_path = prepare(
        root,
        project / "artifacts/phase16-i-load-bypass-20261028/virtual-rootfs/summary.json",
        project / "artifacts/phase16-i-load-bypass-20261028/static-package-abi-assessment.json",
    )
    root = review_path.parent
    data = json.loads(review_path.read_bytes())
    scope = data["scope"]
    review_path.rename(root / "bridge-only-template-NOT-AUTHORIZED.json")
    support = root / "support"
    support.chmod(0o755)
    (support / "bridge_stage.py").rename(support / "bridge_base.py")
    shutil.copyfile(project / "scripts/vision_dependency_guest.py", support / "bridge_stage.py")
    site = Path(
        "/home/geonug/kdt-linux/team_project/team_project/.venv/lib/python3.10/site-packages"
    )
    record = inspect_installed_cv2(site)
    native = native_reuse.absolute() if native_reuse else root / "reviewed-native-payload"
    no_symlink_ancestors(native)
    if not native.is_relative_to(project / "artifacts"):
        raise ValueError("VISION_NATIVE_ARTIFACT_ROOT_REQUIRED")
    if native_reuse:
        expected_paths = {row["path"] for row in record["record_checked"]}
        if {
            p.relative_to(native).as_posix() for p in native.rglob("*") if p.is_file()
        } != expected_paths:
            raise ValueError("VISION_NATIVE_REUSE_FILE_SET")
    else:
        native.mkdir(mode=0o755)
    members = {}
    for row in record["record_checked"]:
        target = native / row["path"]
        if not native_reuse:
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        from contextlib import nullcontext

        with (
            regular_file(native if native_reuse else site, row["path"]) as source,
            nullcontext(None) if native_reuse else target.open("xb") as dest,
        ):
            algorithm, expected = row["record_hash"].split("=", 1)
            digest = hashlib.new(algorithm)
            digest256 = hashlib.sha256()
            size = 0
            while chunk := source.read(1024**2):
                digest.update(chunk)
                digest256.update(chunk)
                size += len(chunk)
                if dest is not None:
                    dest.write(chunk)
            if dest is not None:
                dest.flush()
                os.fsync(dest.fileno())

        if (
            size != row["bytes"]
            or base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=") != expected
        ):
            raise ValueError("VISION_NATIVE_COPY_RECORD_CHANGED")
        members[row["path"]] = digest256.hexdigest()
        if not native_reuse:
            target.chmod(0o444)
    if not native_reuse:
        for p in sorted(native.rglob("*"), reverse=True):
            if p.is_dir():
                p.chmod(0o555)
        native.chmod(0o555)
    previous = json.loads(
        (
            project / "artifacts/phase16-j-vision-packaging-20261028/dependency-analysis.json"
        ).read_bytes()
    )
    wheels = []
    for row in previous["AAH_wheel_candidates"]["wheels"]:
        artifact = WheelArtifact(
            name=row["name"],
            version=row["version"],
            filename=Path(row["path"]).name,
            sha256=row["sha256"],
            size_bytes=row["size_bytes"],
        )
        raw = verified_members(Path(row["path"]).parent, artifact, limit=64 * 1024**2)
        wheels.append(
            {k: row[k] for k in ("name", "version", "path", "sha256", "size_bytes")}
            | {"members": {name: hashlib.sha256(b).hexdigest() for name, b in raw.items()}}
        )
    if wheel_reuse:
        reusable = []
        no_symlink_ancestors(wheel_reuse)
        for wheel in wheels:
            path = wheel_reuse.absolute() / Path(wheel["path"]).name
            if sha(path) != wheel["sha256"] or path.stat().st_size != wheel["size_bytes"]:
                raise ValueError("VISION_REUSED_WHEEL_CHANGED")
            reusable.append({**wheel, "original_source_path": wheel["path"], "path": str(path)})
        wheels = reusable
    else:
        wheels = prepare_wheel_mount_copies(root / "wheel-mount-inputs", wheels)
    overlay = prepare_core_extension(
        root / "core-native-extension", next(w for w in wheels if w["name"] == "pydantic-core")
    )
    content = json.loads((prior / "credential-content-review.json").read_bytes())
    plan = {
        "protocol": "VISION_LOCAL_DEPENDENCIES_V1",
        "wheels": wheels,
        "native_members": members,
        "bridge_base_sha256": sha(support / "bridge_base.py"),
        "core_native_overlay": overlay,
    }
    save(support / "vision-dependency-plan.json", plan)
    sources = {
        "/opt/harness": str(support),
        "/opt/vision-native": str(native),
        "/opt/vision-package": str(package),
    }
    sources.update({"/opt/vision-wheels/" + Path(w["path"]).name: w["path"] for w in wheels})
    sources[overlay["guest_path"]] = overlay["host_path"]
    argv = scope["commands"]["create_abi"]
    index = argv.index("--entrypoint")
    extra = []
    for target, source in sources.items():
        if target != "/opt/harness":
            extra += ["--mount", f"type=bind,src={source},dst={target},readonly"]
    argv[index:index] = extra
    argv = preserve_work_noexec(argv)
    scope["commands"]["create_abi"] = argv
    for p in support.iterdir():
        p.chmod(0o444)
    support.chmod(0o555)
    access = mount_access_contract(
        {
            "vision_dependencies": {
                "environment": {"uid": 65532, "gid": 65532},
                "bind_sources": sources,
            }
        }
    )
    environment = {
        "image_id": scope["source_image_id"],
        "python": "3.12.3",
        "architecture": "amd64",
        "uid": 65532,
        "gid": 65532,
        "read_only_rootfs": True,
        "network": "none",
        "PYTHONSAFEPATH": "1",
        "dependency_scope": "DISPOSABLE_TMPFS_WHEELS_AND_EXACT_LOCAL_OPENCV_PAYLOAD_NO_AGENT",
        "native_manifest_sha256": content_hash(members),
        "wheels": [{k: w[k] for k in ("name", "version", "sha256", "size_bytes")} for w in wheels],
        "package_manifest_sha256": verify_camera_package(package)["manifest_sha256"],
        "argv": argv,
        "resource_policy": scope["resource_policy"],
        "guest_sha256": sha(support / "bridge_stage.py"),
        "mount_access_contract_sha256": content_hash(access),
        "core_native_overlay": overlay,
    }
    scope.update(
        operation=OPERATION,
        maximum_session_seconds=900,
        ABI_container_seconds=180,
        maximum_ABI_containers=1,
        maximum_containers=1,
        maximum_disposable_dependency_materializations=1,
        vision_dependencies={
            "native_mapping_contract": "WORK_NOEXEC; one hash-bound core extension file RO bind; explicit package __path__ overlay; no remount/memfd",
            "core_native_overlay": overlay,
            "environment": environment,
            "environment_sha256": content_hash(environment),
            "content_review": content,
            "wheels": wheels,
            "bind_sources": sources,
            "bind_destinations": sorted(sources),
            "mount_access_contract": access,
            "content_approval_required": True,
            "native_provenance": "USER_LOCAL_RECORD_VERIFIED_NOT_PUBLISHER_AUTHENTICATED; explicit exact-payload reuse acceptance required by session scope",
            "native_license": "Apache2.0 and retained bundled third-party notices",
            "Agent_runs": 0,
            "camera_messages": 0,
        },
    )
    scope["commands_sha256"] = content_hash(scope["commands"])
    scope["stages"] = [
        "Exact hashes/grants/content approval before any Docker request",
        "Revalidate image/Base lineage, local payload, resource and readonly mount contracts",
        "Critical INSTALL_ENVIRONMENT then INVOKE_TOOL; one UID65532 RO existing-image probe",
        "Bridge ABI plus approved tmpfs AAH wheels, local OpenCV, OCI NumPy, Schema and120frame synthetic AVI decoder",
        "No Agent execution or camera communication. Stop/reap owned resources; Drain/checkpoint/hash-chain/independent restore",
    ]
    scope["scope_exclusions"] += [
        "All real Agent execution, Camera messages, persistent environment installation, new images, downloads"
    ]
    save(
        root / "content-approval-request.json",
        {
            "status": "REQUESTED_NOT_AUTHORIZED",
            "review_sha256": content_hash(content),
            "environment_sha256": content_hash(environment),
            "scope": "ONE_WHEEL_ONE_MEMBER_EXACT_MATCHES_ONE_ENVIRONMENT",
            "expires_no_later_than": scope["expires_at"],
            "requires_explicit_user_decision": True,
            "member": content["member"],
            "member_sha256": content["member_sha256"],
            "matches": len(content["matches"]),
            "exclusion_analysis": "networks.py has106runtime definitions and public imports; removing it or editing docstrings would change distribution/RECORD. Preserve original wheel bytes; no content approved by preparation.",
        },
    )
    ledger = root / "prepared-ledger.json"
    ledger.rename(root / "bridge-only-ledger-NOT-AUTHORIZED.json")
    data["scope_sha256"] = content_hash(scope)
    save(
        ledger,
        {
            "status": "PREPARED",
            "run_id": scope["run_id"],
            "session_id": scope["session_id"],
            "scope_sha256": data["scope_sha256"],
            "ABI_probes_used": 0,
            "disposable_materializations_used": 0,
            "image_operations": 0,
            "prior_sessions_reused": False,
        },
    )
    for path in [
        *support.iterdir(),
        *native.rglob("*"),
        *package.rglob("*"),
        *(root / "core-native-extension").iterdir(),
        ledger,
        root / "content-approval-request.json",
        Path(__file__).absolute(),
        project / "scripts/vision_dependency_guest.py",
        project / "src/adaptive_agent_harness/porting/vision_dependencies.py",
        prior / "credential-content-review.json",
    ]:
        if path.is_file():
            data["bound_files"][str(path)] = sha(path)
    for w in wheels:
        data["bound_files"][w["path"]] = w["sha256"]
        data["bound_files"][w["original_source_path"]] = w["sha256"]
    data["approvals"] = [
        IntegrationApproval(
            action=a,
            subject_sha256=data["scope_sha256"],
            approved_by="USER_APPROVAL_REQUIRED",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
        ).model_dump(mode="json")
        for a in ["SESSION_OPEN", "INSTALL_ENVIRONMENT", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    save(review_path, data)
    validate_review(review_path, sha(review_path))
    print(
        json.dumps(
            {
                "review": str(review_path),
                "sha256": sha(review_path),
                "status": "REQUESTED_NOT_AUTHORIZED",
                "content_approval": str(root / "content-approval-request.json"),
            }
        )
    )
    return review_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--native-reuse", type=Path)
    parser.add_argument("--wheel-reuse", type=Path)
    parser.add_argument("--native-extension-overlay", action="store_true")
    args = parser.parse_args()
    prepare_vision(
        args.root,
        native_reuse=args.native_reuse,
        wheel_reuse=args.wheel_reuse,
        native_extension_overlay=args.native_extension_overlay,
    )
