"""Exact local Wheel policy gate for an isolated, disposable Vision dependency probe."""

import errno
import hashlib
import os
import stat
from pathlib import Path

from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
)
from adaptive_agent_harness.porting.build_backends import verified_members
from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content

OPERATION = "VISION_LOCAL_DEPENDENCY_EXISTING_IMAGE_PROBE"
CORE_MEMBER = "pydantic_core/_pydantic_core.cpython-312-x86_64-linux-gnu.so"
CORE_GUEST_PATH = "/opt/vision-native-ext/" + CORE_MEMBER


def assess_agent_dependencies(requirements: str, observations: dict, *, image_id: str) -> dict:
    """Evaluate original pins; static/other-runtime evidence never authorizes launch."""
    from packaging.requirements import Requirement
    from packaging.version import Version

    rows = []
    seen = set()
    for line in requirements.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        req = Requirement(line)
        if req.url or req.extras or req.marker or req.name in seen:
            raise ValueError("VISION_AGENT_REQUIREMENT_REVIEW_REQUIRED")
        seen.add(req.name)
        observed = observations.get(req.name, {})
        version = observed.get("version")
        status = "UNKNOWN"
        reason = "No same-image Python3.12 native import and distribution evidence"
        if version is not None and Version(version) not in req.specifier:
            status = "PIN_MISMATCH"
            reason = "Observed version violates unchanged original requirement"
        elif (
            version is not None
            and observed.get("image_id") == image_id
            and observed.get("python") == [3, 12]
            and observed.get("evidence") == "OCI_IMPORT"
            and observed.get("source_sha256")
        ):
            status = "SATISFIED"
            reason = "Exact same-image OCI import evidence; not Agent execution proof"
        rows.append(
            {
                "requirement": str(req),
                "package": req.name,
                "status": status,
                "observed": observed,
                "reason": reason,
            }
        )
    if not rows:
        raise ValueError("VISION_AGENT_REQUIREMENTS_MISSING")
    return {
        "rows": rows,
        "launch_blocked": any(r["status"] != "SATISFIED" for r in rows),
        "Agent_execution_verified": False,
        "execution_authority": False,
    }


def mount_access_contract(scope: dict) -> dict:
    """POSIX access inside each RO bind root, never chmod original cached artifacts.

    Host ancestors above a bind source are resolved by the Docker daemon; they
    are not visible/traversed by the guest. ACLs require a separate analysis.
    """
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    data = scope["vision_dependencies"]
    uid, gid = data["environment"]["uid"], data["environment"]["gid"]
    if (uid, gid) != (65532, 65532):
        raise ValueError("VISION_MOUNT_RUNTIME_IDENTITY_CHANGED")
    result = {}
    for destination, source in sorted(data["bind_sources"].items()):
        root = Path(source)
        no_symlink_ancestors(root)
        paths = [root, *sorted(root.rglob("*"))] if root.is_dir() else [root]
        rows = []
        for path in paths:
            info = path.lstat()
            is_directory = stat.S_ISDIR(info.st_mode)
            if not is_directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise ValueError("VISION_MOUNT_LINK_OR_TYPE:" + destination)
            try:
                os.getxattr(path, "system.posix_acl_access", follow_symlinks=False)
            except OSError as error:
                if error.errno not in {errno.ENODATA, errno.ENOTSUP}:
                    raise
            else:
                raise ValueError("VISION_MOUNT_ACL_REQUIRES_REVIEW:" + destination)
            bits = (
                info.st_mode >> 6
                if info.st_uid == uid
                else info.st_mode >> 3
                if info.st_gid == gid
                else info.st_mode
            ) & 7
            required = 5 if is_directory else 4
            if bits & required != required:
                raise ValueError("VISION_MOUNT_UID_ACCESS_DENIED:" + destination)
            rows.append(
                {
                    "relative": path.relative_to(root).as_posix(),
                    "uid": info.st_uid,
                    "gid": info.st_gid,
                    "mode": stat.S_IMODE(info.st_mode),
                    "inode": info.st_ino,
                    "device": info.st_dev,
                    "kind": "DIRECTORY" if is_directory else "REGULAR_FILE",
                }
            )
        result[destination] = rows
    return result


def authorize_probe_dependencies(scope: dict, approvals: list[dict]) -> None:
    """Must succeed before any container or tmpfs materialization; no implicit exception."""
    if scope.get("mode") != "DEV_TEST":
        raise ValueError("VISION_DEPENDENCY_DEV_TEST_ONLY")
    review = CredentialContentReview.model_validate(scope["vision_dependencies"]["content_review"])
    decisions = tuple(CredentialContentApproval.model_validate(row) for row in approvals)
    environment = scope["vision_dependencies"]["environment_sha256"]
    from adaptive_agent_harness.contracts.base import content_hash

    if environment != content_hash(scope["vision_dependencies"]["environment"]):
        raise ValueError("VISION_DEPENDENCY_ENVIRONMENT_CHANGED")
    for row in scope["vision_dependencies"]["wheels"]:
        artifact = WheelArtifact(
            name=row["name"],
            version=row["version"],
            filename=Path(row["path"]).name,
            sha256=row["sha256"],
            size_bytes=row["size_bytes"],
        )
        members = verified_members(Path(row["path"]).parent, artifact, limit=64 * 1024**2)
        for name, raw in members.items():
            authorize_packaging_content(
                name,
                raw,
                name=row["name"],
                version=row["version"],
                wheel_sha256=row["sha256"],
                runtime_sha256=environment,
                reviews=(review,),
                approvals=decisions,
            )
        actual = {name: hashlib.sha256(raw).hexdigest() for name, raw in members.items()}
        if actual != row["members"]:
            raise ValueError("VISION_WHEEL_MEMBER_PLAN_CHANGED")
    overlay = scope["vision_dependencies"].get("core_native_overlay")
    if overlay:
        validate_core_overlay(scope["vision_dependencies"])


def validate_core_overlay(data: dict) -> None:
    from adaptive_agent_harness.data.local import regular_file

    overlay = data["core_native_overlay"]
    wheel = next(w for w in data["wheels"] if w["name"] == "pydantic-core")
    if (
        overlay["member"] != CORE_MEMBER
        or overlay["guest_path"] != CORE_GUEST_PATH
        or overlay["wheel_sha256"] != wheel["sha256"]
        or overlay["version"] != "2.46.5"
        or overlay["sha256"] != wheel["members"][CORE_MEMBER]
        or overlay["init_sha256"] != wheel["members"]["pydantic_core/__init__.py"]
        or data["bind_sources"][CORE_GUEST_PATH] != overlay["host_path"]
    ):
        raise ValueError("VISION_CORE_OVERLAY_BINDING_CHANGED")
    path = Path(overlay["host_path"])
    with regular_file(path.parent, path.name) as stream:
        if (
            hashlib.file_digest(stream, "sha256").hexdigest() != overlay["sha256"]
            or os.fstat(stream.fileno()).st_size != overlay["size_bytes"]
        ):
            raise ValueError("VISION_CORE_OVERLAY_BYTES_CHANGED")


def verify_vision_probe(result: dict, *, expected_overlay: dict | None = None) -> None:
    """Host semantic acceptance is separate from guest exit zero and Audit completion."""
    v = result.get("vision_dependency_probe", {})
    if (
        v.get("protocol") != "VISION_DEPENDENCY_PROBE_V1"
        or v.get("python") != [3, 12]
        or v.get("cv2_distribution") != "4.10.0.84"
        or v.get("numpy") != "1.26.4"
        or v.get("pydantic") != "2.13.5"
        or v.get("pydantic_core") != "2.46.5"
        or v.get("frames") != 120
        or v.get("dimensions") != [384, 288]
        or v.get("fps") != 30
        or v.get("decoder_backend") != "FFMPEG"
        or not v.get("all_pixels_verified")
        or not v.get("schema_validation")
        or not v.get("safe_path")
        or not v.get("cleanup")
        or v.get("Agent_runs") != 0
        or v.get("camera_messages") != 0
        or not 0 < v.get("AVI_bytes", 0) <= 64 * 1024**2
    ):
        raise ValueError("VISION_DEPENDENCY_PROBE_INCOMPLETE")
    libraries = v.get("native_libraries", [])
    if {row.get("name") for row in libraries} != {"cv2", "numpy", "pydantic_core"}:
        raise ValueError("VISION_NATIVE_EVIDENCE_MISSING")
    for row in libraries:
        if (
            "ELF64" not in row.get("ELF_DT_NEEDED", "")
            or "X86-64" not in row.get("ELF_DT_NEEDED", "")
            or not row.get("ldd")
            or "not found" in row["ldd"]
        ):
            raise ValueError("VISION_NATIVE_EVIDENCE_FAILED")
    if expected_overlay:
        actual = v.get("core_native_overlay", {})
        core = next(row for row in libraries if row["name"] == "pydantic_core")
        if (
            actual.get("path") != expected_overlay["guest_path"]
            or actual.get("sha256") != expected_overlay["sha256"]
            or not actual.get("work_native_absent")
            or core.get("path") != expected_overlay["guest_path"]
            or core.get("sha256") != expected_overlay["sha256"]
            or actual.get("package_search_path")
            != [str(Path(expected_overlay["guest_path"]).parent), "/work/vision-deps/pydantic_core"]
        ):
            raise ValueError("VISION_CORE_LOADED_ORIGIN_UNVERIFIED")
        import json

        from adaptive_agent_harness.porting.bridge_integration import parse_abi_journal

        stages = parse_abi_journal(
            "\n".join(
                "AAH_ABI_EVIDENCE:" + json.dumps(row)
                for row in [*result.get("stages", []), *result.get("vision_stages", [])]
            )
        )
        required = {
            "Vision_Native_Mount",
            "Vision_Probe_Versions",
            "Vision_Core_Native_Bytes",
            "Vision_Import_numpy",
            "Vision_Import_cv2",
            "Vision_Import_pydantic",
            "Vision_Import_pydantic_core",
            "Vision_Import_pydantic_core._pydantic_core",
            "Vision_ELF_pydantic_core",
            "Vision_Loader_pydantic_core",
            "Vision_ELF_cv2",
            "Vision_Loader_cv2",
            "Vision_ELF_numpy",
            "Vision_Loader_numpy",
            "Vision_Schema_Validation",
            "Vision_FFmpeg_Backend",
            "Vision_AVI_Decode",
            "Vision_Cleanup",
        }
        if not required <= {row["stage"] for row in stages} or any(
            row["verdict"] != "PASS" for row in stages
        ):
            raise ValueError("VISION_INDEPENDENT_STAGE_EVIDENCE_INCOMPLETE")
