"""Lock-bound Bridge acquisition/installation gates, with no execution on import."""

import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath

from adaptive_agent_harness.contracts.apt_repository import DebianPackageLock
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.apt_repository import _control, parse_deb822
from adaptive_agent_harness.porting.bridge_dependencies import verify_bridge_candidate_records

BRIDGE_LOCK_SHA256 = "072a34d13dc6040428fda5f480958876496892f7f98f868d85d6723e5bbeda6a"
HELPER_SHA256 = "bea88f6b3cb2742c70565126fe8c6882f4c4aa74deba47395ddc5d4cc1038257"


def verified_bridge_lock(path: Path, expected_sha256: str) -> dict:
    """An exact operator-reviewed Lock is required, not a replacement candidate set."""
    raw, _ = read_regular(path.parent, path.name, 4 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("BRIDGE_LOCK_SHA_CHANGED")
    lock = json.loads(raw)
    verify_bridge_candidate_records(lock["packages"], lock["package_records_sha256"])
    rows = lock["packages"]
    if (
        not lock["lock_verified"]
        or len(rows) != lock["new_DEB_count"]
        or sum(r["size_bytes"] for r in rows) != lock["total_download_bytes"]
        or len({r["package"] for r in rows}) != len(rows)
        or any(
            lock["solver"][k] != 0
            for k in (
                "broken_count",
                "upgrades",
                "downgrades",
                "removals",
                "unknown_required_dependencies",
            )
        )
    ):
        raise ValueError("BRIDGE_LOCK_NOT_COMPLETE")
    for row in rows:
        package_url(row)
    return lock


def package_url(row: dict) -> str:
    """Preserve the official HTTP Source; upstream signatures authenticate bytes."""
    uri = row["official_provider"]
    path = PurePosixPath(row["repository_filename"])
    if (
        uri
        not in {
            "http://packages.ros.org/ros2/ubuntu",
            "http://archive.ubuntu.com/ubuntu",
            "http://security.ubuntu.com/ubuntu",
        }
        or path.is_absolute()
        or ".." in path.parts
        or str(path) != row["repository_filename"]
        or not str(path).startswith("pool/")
        or path.name != row["filename"]
        or any(c in str(path) for c in "?&#\\\n\r")
        or not row["metadata_authenticated"]
    ):
        raise ValueError("BRIDGE_OFFICIAL_PACKAGE_PATH_INVALID")
    return uri + "/" + str(path)


def verify_deb_artifact(path: Path, row: dict, *, control_reader=_control) -> dict:
    """Read-only hash/control verification; no extraction or maintainer execution."""
    no_symlink_ancestors(path)
    before = path.stat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_size != row["size_bytes"]
    ):
        raise ValueError("BRIDGE_DEB_FILE_CONTRACT")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        if (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("BRIDGE_DEB_REPLACED")
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != row["sha256"]:
        raise ValueError("BRIDGE_DEB_SHA_MISMATCH")
    control = control_reader(path)
    for name, field in (
        ("Package", "package"),
        ("Version", "version"),
        ("Architecture", "architecture"),
    ):
        if control.get(name) != row[field]:
            raise ValueError("BRIDGE_DEB_CONTROL_MISMATCH:" + name)
    after = path.lstat()
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_nlink) != (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
        1,
    ):
        raise ValueError("BRIDGE_DEB_CHANGED_DURING_VERIFY")
    return {
        "package": row["package"],
        "path": str(path),
        "sha256": digest,
        "bytes": after.st_size,
        "device": after.st_dev,
        "inode": after.st_ino,
        "control_verified": True,
    }


def verify_virtual_package_files(entries: dict, path: Path, row: dict) -> dict:
    """Compare authenticated DEB payload bytes to virtual RootFS; never install/execute."""
    import io
    import subprocess
    import tarfile

    from adaptive_agent_harness.porting.oci_rootfs import FileInspection
    from adaptive_agent_harness.porting.px4_runtime_bundle import resolve_image_file

    artifact = verify_deb_artifact(path, row)
    child = subprocess.run(
        ["/usr/bin/dpkg-deb", "--fsys-tarfile", str(path)],
        capture_output=True,
        timeout=30,
        check=True,
    )
    if len(child.stdout) > 64 * 1024**2:
        raise ValueError("BRIDGE_DEB_DATA_LIMIT")
    files = links = 0
    failures = []
    refinements = {}
    with tarfile.open(fileobj=io.BytesIO(child.stdout), mode="r:") as tar:
        for member in tar:
            name = member.name.removeprefix("./").rstrip("/")
            if ".." in Path(name).parts or name.startswith("/"):
                raise ValueError("BRIDGE_DEB_DATA_PATH")
            if member.isfile():
                try:
                    target = resolve_image_file(entries, "/" + name)
                    got = entries[target]
                    checksum = hashlib.sha256()
                    refinement = (
                        FileInspection(64 * 1024**2)
                        if got.get("elf", {}).get("status", "").startswith("UNKNOWN")
                        else None
                    )
                    data = tar.extractfile(member)
                    for raw in iter(lambda data=data: data.read(1024**2), b""):
                        checksum.update(raw)
                        if refinement is not None:
                            refinement.consume(raw)
                    if got["sha256"] != checksum.hexdigest() or any(
                        got.get(k) != getattr(member, k) for k in ["mode", "uid", "gid"]
                    ):
                        failures.append(name + ":CONTENT_OR_METADATA")
                    elif refinement is not None:
                        refinements[target] = refinement.result()
                    files += 1
                except ValueError as exc:
                    failures.append(name + ":" + str(exc))
            elif member.issym():
                got = entries.get(name, {})
                if got.get("kind") != "symlink" or got.get("target") != member.linkname:
                    failures.append(name + ":SYMLINK")
                links += 1
    return {
        "package": row["package"],
        "DEB_sha256": artifact["sha256"],
        "files_verified": files,
        "symlinks_verified": links,
        "failures": failures,
        "elf_refinements": refinements,
        "verified": bool(files) and not failures,
        "scope": "STATIC_PAYLOAD_SHA256_AND_FILE_MODE_OWNER; NOT_RUNTIME_LOADING",
    }


def acquisition_plan(lock: dict, root: Path) -> dict:
    """Exact sequential URLs, budgets and exclusive output names; no requests."""
    packages = []
    for row in lock["packages"]:
        item = DebianPackageLock.model_validate(
            {
                k: row[k]
                for k in ("package", "version", "architecture", "filename", "size_bytes", "sha256")
            }
        )
        target = root / "debs" / item.filename
        partial = root / "quarantine" / (item.sha256 + ".part")
        argv = [
            "/usr/bin/curl",
            "--disable",
            "--fail",
            "--silent",
            "--show-error",
            "--proto",
            "=http",
            "--max-redirs",
            "0",
            "--retry",
            "0",
            "--connect-timeout",
            "10",
            "--max-time",
            "30",
            "--max-filesize",
            str(item.size_bytes),
            "--noproxy",
            "*",
            "--output",
            str(partial),
            "--write-out",
            "%{http_code}",
            "--url",
            package_url(row),
        ]
        packages.append(
            {
                **row,
                "url": package_url(row),
                "target": str(target),
                "partial": str(partial),
                "argv": argv,
            }
        )
    return {
        "requests_maximum": len(packages),
        "download_bytes_maximum": sum(r["size_bytes"] for r in packages),
        "automatic_retries": 0,
        "concurrency": 1,
        "packages": packages,
        "publish_contract": "Exclusive .part; SHA/control verification; fsync; atomic renameat2(RENAME_NOREPLACE); parent fsync; retain failed partials quarantined",
        "reuse_contract": "Verify regular nlink=1 size/hash/control and identity before reusing; no request for a verified existing artifact",
        "commands_sha256": content_hash([r["argv"] for r in packages]),
    }


def verify_bridge_installed_delta(before: bytes, after: bytes, packages: list[dict]) -> dict:
    def installed(raw):
        rows = parse_deb822(raw)
        if any(r.get("Status", "").split()[1:] != ["ok", "installed"] for r in rows):
            raise ValueError("BRIDGE_DPKG_NOT_FULLY_INSTALLED")
        result = {r["Package"]: (r["Version"], r["Architecture"], r["Status"]) for r in rows}
        if len(result) != len(rows):
            raise ValueError("BRIDGE_DPKG_DUPLICATE_PACKAGE")
        return result

    old, new = installed(before), installed(after)
    wanted = {r["package"]: (r["version"], r["architecture"]) for r in packages}
    if len(wanted) != len(packages) or old.keys() & wanted.keys():
        raise ValueError("BRIDGE_INSTALL_EXISTING_PACKAGE_REPLACEMENT")
    if any(new.get(name) != value for name, value in old.items()):
        raise ValueError("BRIDGE_INSTALL_EXISTING_PACKAGE_CHANGED")
    if new.keys() - old.keys() != wanted.keys() or any(
        new[name][:2] != value for name, value in wanted.items()
    ):
        raise ValueError("BRIDGE_INSTALL_DELTA_NOT_EXACT_LOCK")
    return {
        "before": len(old),
        "after": len(new),
        "new_packages": sorted(wanted),
        "upgrades": 0,
        "downgrades": 0,
        "removals": 0,
    }


def publish_deb_artifact(
    partial: Path, target: Path, row: dict, *, control_reader=_control
) -> dict:
    """Keep partial evidence, publish a separate durable copy without overwrite."""
    from adaptive_agent_harness.porting.apt_repository import _copy_locked
    from adaptive_agent_harness.runtime.camera_inventory import rename_artifact_noreplace

    if (
        not partial.is_absolute()
        or not target.is_absolute()
        or ".." in partial.parts
        or ".." in target.parts
        or target.name != row["filename"]
        or partial.parent.parent != target.parent.parent
    ):
        raise ValueError("BRIDGE_OUTPUT_PATH_CONTRACT")
    verified = verify_deb_artifact(partial, row, control_reader=control_reader)
    no_symlink_ancestors(target.parent)
    directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = target.parent / (".publish-" + row["sha256"] + ".part")
    try:
        parent = os.fstat(directory)
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError("BRIDGE_OUTPUT_DIRECTORY_NOT_PRIVATE_OWNED")
        item = DebianPackageLock.model_validate(
            {
                k: row[k]
                for k in ("package", "version", "architecture", "filename", "size_bytes", "sha256")
            }
        )
        _copy_locked(partial, temporary, item)
        verify_deb_artifact(temporary, row, control_reader=control_reader)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        info = target.parent.lstat()
        if (info.st_dev, info.st_ino) != (parent.st_dev, parent.st_ino):
            raise ValueError("BRIDGE_OUTPUT_DIRECTORY_REPLACED")
        rename_artifact_noreplace(directory, temporary.name, target.name)
        os.fsync(directory)
        result = verify_deb_artifact(target, row, control_reader=control_reader)
        return {
            **result,
            "partial_sha256": verified["sha256"],
            "published_noreplace": True,
            "file_and_directory_fsync": True,
        }
    finally:
        os.close(directory)


def require_bridge_grants(review: dict, review_sha256: str, grants: list) -> None:
    """REQUESTED templates and earlier session grants never authorize dispatch."""
    from datetime import UTC, datetime

    from adaptive_agent_harness.contracts.integration import IntegrationApproval

    expected = {
        "SESSION_OPEN",
        "CONNECT_NETWORK",
        "INSTALL_ENVIRONMENT",
        "BUILD_IMAGE",
        "INVOKE_TOOL",
        "TERMINATE_AGENT",
    }
    if review["scope"].get("acquisition", {}).get("requests_maximum") == 0:
        expected.remove("CONNECT_NETWORK")
    if review["scope"].get("operation") == "BRIDGE_EXISTING_LAYER_CONFIG_RECOVERY_ABI":
        expected.remove("INSTALL_ENVIRONMENT")
    if review["scope"].get("operation") == "BRIDGE_EXISTING_INSTALL_DIRECT_ABI_PROBE":
        expected -= {"INSTALL_ENVIRONMENT", "BUILD_IMAGE"}
    if review["scope"].get("operation") == "VISION_LOCAL_DEPENDENCY_EXISTING_IMAGE_PROBE":
        if review["scope"].get("mode") != "DEV_TEST":
            raise ValueError("VISION_DEPENDENCY_DEV_TEST_ONLY")
        expected.remove("BUILD_IMAGE")
    approvals = [IntegrationApproval.model_validate(g) for g in grants]
    if len(approvals) != len(expected) or {g.action.value for g in approvals} != expected:
        raise ValueError("BRIDGE_APPROVAL_COVERAGE")
    if content_hash(review["scope"]) != review["scope_sha256"]:
        raise ValueError("BRIDGE_SCOPE_SHA_CHANGED")
    expiry = datetime.fromisoformat(review["scope"]["expires_at"])
    if datetime.now(UTC) >= expiry:
        raise ValueError("BRIDGE_REVIEW_EXPIRED")
    for grant in approvals:
        if grant.review_sha256 != review_sha256 or grant.expires_at > expiry:
            raise ValueError("BRIDGE_APPROVAL_REVIEW_MISMATCH")
        grant.require(grant.action, review["scope_sha256"])


def bridge_runtime_config(base: dict, run_id: str, library_path: str) -> dict:
    """Exact Base config, with only the reviewed library path and ownership label changed."""
    import copy

    config = copy.deepcopy(base["Config"])
    env = config.get("Env", [])
    parsed = dict(row.split("=", 1) for row in env)
    if len(parsed) != len(env):
        raise ValueError("BRIDGE_AMBIGUOUS_IMAGE_ENVIRONMENT")
    if not library_path or any(c.isspace() for c in library_path):
        raise ValueError("BRIDGE_LIBRARY_PATH_UNSAFE")
    config["Env"] = [
        "LD_LIBRARY_PATH=" + library_path if row.startswith("LD_LIBRARY_PATH=") else row
        for row in env
    ]
    if "LD_LIBRARY_PATH" not in parsed:
        config["Env"].append("LD_LIBRARY_PATH=" + library_path)
    config["Labels"] = {
        **(config.get("Labels") or {}),
        "org.adaptive-harness.bridge-integration": run_id,
    }
    return config


def normalized_image_config(config: dict) -> dict:
    """Docker inspect may omit optional null keys; only empty command arrays normalize."""
    result = {k: v for k, v in config.items() if v is not None}
    for key in ("Entrypoint", "Cmd"):
        if result.get(key) == []:
            result.pop(key)
    return result


def verify_derived_bridge_image(base: dict, derived: dict, run_id: str, library_path: str) -> dict:
    """Prove owned local commit lineage/config, never substitute a tag or image."""
    import re

    layers = base["RootFS"]["Layers"]
    if (
        not re.fullmatch(r"sha256:[a-f0-9]{64}", derived.get("Id", ""))
        or derived["Id"] == base["Id"]
        or derived.get("Architecture") != "amd64"
        or derived.get("Os") != base.get("Os")
        or derived["RootFS"]["Layers"][:-1] != layers
        or len(derived["RootFS"]["Layers"]) != len(layers) + 1
        or derived["Config"].get("Labels", {}).get("org.adaptive-harness.bridge-integration")
        != run_id
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", derived.get("Descriptor", {}).get("digest", ""))
    ):
        raise ValueError("BRIDGE_DERIVED_IMAGE_IDENTITY_OR_LINEAGE")
    for key in ("User", "WorkingDir"):
        if derived["Config"].get(key) != base["Config"].get(key):
            raise ValueError("BRIDGE_DERIVED_RUNTIME_CONFIGURATION_CHANGED")
    for key in ("Entrypoint", "Cmd"):
        if (derived["Config"].get(key) or []) != (base["Config"].get(key) or []):
            raise ValueError("BRIDGE_DERIVED_RUNTIME_CONFIGURATION_CHANGED")

    def environment(image):
        rows = image["Config"].get("Env", [])
        parsed = dict(x.split("=", 1) for x in rows)
        if len(parsed) != len(rows):
            raise ValueError("BRIDGE_AMBIGUOUS_IMAGE_ENVIRONMENT")
        return parsed

    if environment(derived) != {**environment(base), "LD_LIBRARY_PATH": library_path}:
        raise ValueError("BRIDGE_UNREVIEWED_IMAGE_ENVIRONMENT_CHANGE")
    expected = bridge_runtime_config(base, run_id, library_path)
    if normalized_image_config(derived["Config"]) != normalized_image_config(expected):
        raise ValueError("BRIDGE_UNREVIEWED_IMAGE_CONFIGURATION_CHANGE")
    return {
        "image_id": derived["Id"],
        "manifest_digest": derived["Descriptor"]["digest"],
        "config_digest": derived.get("Descriptor", {}).get("annotations", {}).get("config.digest"),
        "base_layer_prefix_verified": True,
        "runtime_configuration_restored": True,
    }


def verify_install_stage_result(result: dict, before: bytes, packages: list[dict]) -> dict:
    """Import preflight or partial output can never count as successful installation."""
    if result.get("mode") != "install" or not isinstance(result.get("installed_status"), str):
        raise ValueError("BRIDGE_INSTALL_RESULT_INCOMPLETE")
    after = result["installed_status"].encode()
    if hashlib.sha256(after).hexdigest() != result.get("installed_status_sha256"):
        raise ValueError("BRIDGE_INSTALL_RESULT_STATUS_SHA")
    delta = verify_bridge_installed_delta(before, after, packages)
    if result.get("delta") != delta or not result.get("preserved_runtime_files"):
        raise ValueError("BRIDGE_INSTALL_RESULT_PRESERVATION_OR_DELTA")
    return delta


def parse_abi_journal(raw: str) -> list[dict]:
    """Validate guest stage records even when the final container exit is nonzero."""
    records = []
    for line in raw.splitlines():
        if not line.startswith("AAH_ABI_EVIDENCE:"):
            continue
        row = json.loads(line.removeprefix("AAH_ABI_EVIDENCE:"))
        claimed = row.pop("evidence_sha256")
        actual = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if claimed != actual or row["sequence"] != len(records) + 1:
            raise ValueError("BRIDGE_ABI_JOURNAL_INTEGRITY")
        records.append({**row, "evidence_sha256": claimed})
    return records


def verify_usage_entrypoint(result: dict) -> bool:
    """The pinned binary's usage return -1 is not normal bridge traffic success."""
    if result.get("help_exit_code") == 0:
        return True  # Preserve previously reviewed zero-exit ABI result contracts.
    stages = result.get("stages", [])
    if not stages or any(row.get("verdict") != "PASS" for row in stages):
        return False
    try:
        checked = parse_abi_journal(
            "\n".join("AAH_ABI_EVIDENCE:" + json.dumps(row) for row in stages)
        )
    except (ValueError, KeyError, TypeError):
        return False
    required = {
        "Package_Inventory",
        "ELF_DT_NEEDED",
        "Dynamic_Loader",
        "Gazebo_ROS_Shared_Load",
        "Image_CameraInfo_Type_Support",
        "RMW",
        "Bridge_Entrypoint",
    }
    if not required <= {row["stage"] for row in checked} or any(
        row["exit_code"] != 0 for row in checked[:-1]
    ):
        return False
    last = checked[-1]
    return (
        result.get("help_exit_code") == 255
        and result.get("entrypoint_contract") == "PINNED_USAGE_RETURN_MINUS_ONE"
        and result.get("entrypoint_package_version") == "1.0.24-1noble.20260920.234644"
        and result.get("entrypoint_binary_sha256")
        == "c913a164072ee795bad4f7598d2a8b945e24723e20461cc2941fbbb091980c80"
        and last["stage"] == "Bridge_Entrypoint"
        and last["exit_code"] == 255
        and last["command"] == ["/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge", "--help"]
        and last["stdout"] == result.get("help_output")
        and hashlib.sha256(last["stdout"].encode()).hexdigest()
        == "f5f0f07f904a8ea2dbcee08231d5c1c7ce1f51521b7b42b22f5f4b3f45c88c19"
    )


def verify_abi_stage_result(result: dict, expected_status_sha256: str) -> None:
    """Loader, type support and entrypoint proof are separate from dpkg success."""
    if (
        result.get("mode") != "abi"
        or result.get("loader") != "PASS"
        or not verify_usage_entrypoint(result)
        or result.get("RMW_and_Image_CameraInfo") != "rmw_fastrtps_cpp"
        or result.get("installed_status_sha256") != expected_status_sha256
        or not result.get("libraries")
    ):
        raise ValueError("BRIDGE_ABI_RESULT_INCOMPLETE")
    for library in result["libraries"]:
        headers = library.get("ELF_DT_NEEDED", "")
        resolution = library.get("ldd", "")
        if (
            "ELF64" not in headers
            or "X86-64" not in headers
            or not resolution
            or "not found" in resolution
        ):
            raise ValueError("BRIDGE_ABI_RESULT_DEPENDENCY_FAILED")
