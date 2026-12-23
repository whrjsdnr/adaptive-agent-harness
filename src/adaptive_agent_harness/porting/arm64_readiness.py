"""Pinned static ARM64 audit; no download, emulation or device execution."""

import hashlib
import json
import re
import shutil
import zipfile
from email.parser import Parser
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.tags import parse_tag
from packaging.utils import parse_wheel_filename

from adaptive_agent_harness.porting.vision_bindings import verify_static_lock


def cached_base_candidate(row: dict) -> dict:
    """Validate a historical descriptor inventory, not registry bytes or a RootFS.

    Callers must pin the source document independently. A descriptor's digest is
    an acquisition target; it is not proof that the referenced bytes were read.
    """
    repository = row.get("repository")
    if repository not in {"docker.io/library/python", "docker.io/library/ros"}:
        raise ValueError("ARM64_BASE_OFFICIAL_REPOSITORY_REQUIRED")
    platform = row.get("platform", {})
    if platform.get("os") != "linux" or platform.get("architecture") != "arm64":
        raise ValueError("ARM64_BASE_PLATFORM_REQUIRED")
    if platform.get("variant") not in {None, "v8"}:
        raise ValueError("ARM64_BASE_VARIANT_UNSUPPORTED")

    def descriptor(value: dict, expected_media: str | None = None) -> dict:
        digest, size = value.get("digest"), value.get("size")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("ARM64_BASE_DESCRIPTOR_DIGEST")
        if type(size) is not int or not 0 < size <= 512 * 1024**2:
            raise ValueError("ARM64_BASE_DESCRIPTOR_SIZE")
        media = value.get("mediaType")
        if expected_media and media != expected_media:
            raise ValueError("ARM64_BASE_DESCRIPTOR_MEDIA_TYPE")
        return {"digest": digest, "size_bytes": size, "media_type": media}

    manifest = descriptor({"digest": row.get("manifest_digest"), "size": row.get("manifest_bytes")})
    config = descriptor(row.get("config", {}), "application/vnd.oci.image.config.v1+json")
    layers = row.get("layers", [])
    if not isinstance(layers, list) or not 1 <= len(layers) <= 64:
        raise ValueError("ARM64_BASE_LAYERS_REQUIRED")
    blobs = [config] + [
        descriptor(layer, "application/vnd.oci.image.layer.v1.tar+gzip") for layer in layers
    ]
    if len({blob["digest"] for blob in blobs}) != len(blobs):
        raise ValueError("ARM64_BASE_DUPLICATE_BLOB")
    total = sum(blob["size_bytes"] for blob in blobs)
    if type(row.get("compressed_blob_bytes")) is not int or total != row["compressed_blob_bytes"]:
        raise ValueError("ARM64_BASE_TOTAL_SIZE_MISMATCH")
    registry_path = repository.removeprefix("docker.io/")
    for blob in blobs:
        blob["url"] = f"https://registry-1.docker.io/v2/{registry_path}/blobs/{blob['digest']}"
    return {
        "status": "HISTORICAL_OFFICIAL_METADATA_CANDIDATE_NOT_ACQUIRED",
        "repository": repository,
        "tag_metadata_only": row.get("tag_metadata_only"),
        "platform": platform,
        "immutable_reference": f"{repository}@{manifest['digest']}",
        "manifest": manifest,
        "manifest_url": (
            f"https://registry-1.docker.io/v2/{registry_path}/manifests/{manifest['digest']}"
        ),
        "blobs": blobs,
        "compressed_blob_bytes": total,
        "manifest_and_blobs_bytes": total + manifest["size_bytes"],
        "request_budget": "UNBOUND_REGISTRY_AUTH_AND_REDIRECTS_REQUIRE_SEPARATE_REVIEW",
        "raw_manifest_digest_verified": False,
        "rootfs_verified": False,
        "loader_verified": False,
        "runtime_verified": False,
        "execution_authorized": False,
    }


def execution_foundation_preparation(
    lock: dict, base_candidates: tuple[dict, ...], qemu_candidate: dict
) -> dict:
    """Non-executable foundation design using existing static lock evidence."""
    from adaptive_agent_harness.contracts.arm64 import Arm64LockPreparation

    pending = Arm64LockPreparation.model_validate(lock)
    candidates = [cached_base_candidate(row) for row in base_candidates]
    return {
        "status": "BLOCKED_MISSING_EXECUTION_BINDINGS_NOT_REQUESTED",
        "base_candidates": candidates,
        "qemu": {
            "candidate": qemu_candidate,
            "mode": "EXPLICIT_HOST_AMD64_QEMU_WITH_ARM64_GUEST_ROOTFS",
            "global_binfmt_changes": False,
            "installation": "NONE_PROPOSED_EXTRACT_VERIFIED_BINARY_ONLY",
            "binary_sha256": None,
            "binary_elf_and_static_linkage": "UNKNOWN_UNACQUIRED",
            "guest_subprocess": "BLOCKED_EACH_FOREIGN_EXEC_REQUIRES_EXPLICIT_EMULATOR_PREFIX",
            "shell_entrypoint": "DO_NOT_EXECUTE_FOREIGN_SHELL_WITHOUT_EMULATOR",
        },
        "mount_design": {
            "status": "PROPOSED_NOT_MATERIALIZED_OR_APPROVED",
            "rootfs": "READ_ONLY_VERIFIED_ARM64_BASE_REQUIRED",
            "uid": 65532,
            "gid": 65532,
            "work": {"target": "/work", "read_only": False, "noexec": True},
            "packages": {
                "target": "/opt/aah/packages",
                "read_only": True,
                "noexec": True,
                "data_access": "MATERIALIZED_FILES_NOT_ASSUMED_ZIPIMPORT",
            },
            "native_overlays": {
                "scope": "EXACT_VERIFIED_ELF_FILES_ONLY_AT_ORIGINAL_PACKAGE_RELATIVE_PATHS",
                "read_only": True,
                "noexec": False,
                "file_mode": "0444",
                "parent_mode": "0555",
                "files": None,
                "preserve_origin_layout": True,
                "static_rpath_approval_is_runtime_approval": False,
            },
            "emulator": {
                "target": "/opt/aah/emulator/qemu-aarch64-static",
                "read_only": True,
                "noexec": False,
                "file_mode": "0555",
                "host_source_and_sha256": None,
            },
            "agent": {"target": "/opt/aah/agent", "read_only": True, "noexec": True},
            "input": {"target": "/opt/aah/input", "read_only": True, "noexec": True},
            "output": {"target": "/work/output", "read_only": False, "noexec": True},
            "temp": {"target": "/tmp", "noexec": True, "size_bytes": None},
            "host_sources_inodes_ownership_and_traverse": "UNBOUND",
            "actual_mountinfo": None,
        },
        "preflight_gates": [
            "RAW_OCI_MANIFEST_CONFIG_AND_LAYER_SHA_SIZE_DIFFIDS_WHITEOUTS_LINKS",
            "ARM64_PYTHON_3_12_INTERPRETER_PT_INTERP_AND_LOADER_SHA",
            "GLIBC_GLIBCXX_SYMBOLS_AND_ALL_EXTERNAL_SONAME_PROVIDERS",
            "QEMU_DEB_AND_EXTRACTED_BINARY_SHA_HOST_ELF_AND_DEPENDENCIES",
            "GENERATED_HARNESS_FOREIGN_SUBPROCESS_EMULATOR_PREFIX",
            "EXACT_PACKAGE_OVERLAYS_RPATH_LAYOUT_UID_ACCESS_AND_MOUNTINFO",
            "PYDANTIC_11_MATCH_CONTENT_APPROVAL_BOUND_TO_ACTUAL_BASE_AND_MOUNTS",
            "ALL_20_PACKAGE_RESOLVER_AND_REUSE_APPROVALS",
            "EXACT_COMMAND_TIMEOUT_RESOURCE_WATCHDOG_AND_UNUSED_SESSION",
            "AUDIT_RECEIPT_SQLITE_RESTORE_AND_OWNED_RESOURCE_CLEANUP",
        ],
        "source_lock_blockers": list(pending.blockers),
        "approvals": [],
        "commands": [],
        "session_id": None,
        "expires_at": None,
        "execution_authority": False,
        "ARM64_BASE_ARTIFACT_VERIFIED": False,
        "QEMU_ARTIFACT_VERIFIED": False,
        "ARM64_DEPENDENCY_LOCK_VERIFIED": False,
        "ARM64_HARNESS_READY": False,
        "ARM64_EMULATED_RUNTIME_VERIFIED": False,
    }


def classify_artifact(row: dict, *, wheel_text: str = "", elf_machines=()) -> dict:
    tags = set()
    if row.get("artifact_path", "").endswith(".whl"):
        tags.update(parse_wheel_filename(Path(row["artifact_path"]).name)[3])
    for value in Parser().parsestr(wheel_text).get_all("Tag", []):
        tags.update(parse_tag(value))
    machines = set(elf_machines)
    python_ok = (
        "3.12.3" in SpecifierSet(row["requires_python"]) if row.get("requires_python") else None
    )
    wrong_native = any(m not in {None, 183} for m in machines) or any(
        "x86_64" in t.platform for t in tags
    )
    declared = row.get("architecture")
    if wrong_native or declared in {"x86_64", "amd64"}:
        status = "INCOMPATIBLE"
    elif python_ok is False:
        status = "INCOMPATIBLE_PYTHON"
    elif python_ok is None:
        status = "UNKNOWN_PYTHON_CONSTRAINT"
    elif (
        declared == "pure_python"
        and not machines
        and tags
        and all(t.platform == "any" and t.abi == "none" for t in tags)
    ):
        status = "STATIC_PURE_PYTHON_CANDIDATE_REUSE_APPROVAL_REQUIRED"
    else:
        status = "UNKNOWN_TARGET_ABI_AND_NATIVE_CLOSURE"
    return {
        "name": row["name"],
        "version": row["version"],
        "source_artifact_sha256": row.get("artifact_sha256"),
        "requires_python": row.get("requires_python"),
        "python_3_12_constraint_satisfied": python_ok,
        "wheel_tags": sorted(str(t) for t in tags),
        "elf_machines": sorted(machines, key=str),
        "status": status,
        "arm64_artifact_sha256": None,
        "native_runtime_verified": False,
    }


def arm64_readiness(lock_path: Path, lock_sha256: str, hardware_profile: Path) -> dict:
    verify_static_lock(lock_path, lock_sha256)
    lock = json.loads(lock_path.read_bytes())
    profile = json.loads(hardware_profile.read_bytes())
    if profile["target"]["hardware"]["platform"]["architecture"]["value"] not in {
        "arm64",
        "aarch64",
    }:
        raise ValueError("ARM64_TARGET_PROFILE_REQUIRED")
    rows = []
    for item in lock["packages"]:
        binding = (
            json.loads(Path(item["binding_path"]).read_bytes()) if item.get("binding_path") else {}
        )
        machines = [
            v["elf"].get("machine") for v in binding.get("files", {}).values() if v.get("elf")
        ]
        row = classify_artifact(item, wheel_text=binding.get("WHEEL", ""), elf_machines=machines)
        row["binding_sha256"] = (
            hashlib.sha256(Path(item["binding_path"]).read_bytes()).hexdigest()
            if item.get("binding_path")
            else None
        )
        row["needed"] = sorted(
            {
                n
                for v in binding.get("files", {}).values()
                if v.get("elf")
                for n in v["elf"].get("needed", [])
            }
        )
        rows.append(row)
    emulator = shutil.which("qemu-aarch64-static") or shutil.which("qemu-aarch64")
    return {
        "status": "ARM64_STATIC_AUDIT_COMPLETE_COMPATIBILITY_BLOCKED",
        "lock_sha256": lock_sha256,
        "profile_sha256": hashlib.sha256(hardware_profile.read_bytes()).hexdigest(),
        "profile_evidence": "RESOURCE_SIMULATION_REPRESENTATIVE_NOT_DEVICE",
        "packages": rows,
        "additional_native_support": ["pydantic-core==2.46.5 ARM64 bytes/ABI required"],
        "glibc": "UNKNOWN_TARGET_VERSION_AND_SYMBOL_CLOSURE",
        "libstdcxx": "UNKNOWN_TARGET_GLIBCXX_SYMBOL_CLOSURE",
        "ros2": "UNKNOWN_ARM64_JAZZY_ARTIFACT_AND_ABI",
        "sensor_adapter": "Existing Python contract reused; ARM64 native dependencies UNKNOWN",
        "qemu": {"path": emulator, "executed": False, "approved": False},
        "deployment_manifest": {
            "architecture": "aarch64",
            "python": "3.12",
            "image_digest": None,
            "status": "BLOCKED_NO_PINNED_ARM64_RUNTIME",
            "x86_image_must_not_be_deployed": True,
            "sensor_binding": "UNKNOWN",
            "device_identity": None,
        },
        "rollback_plan": {
            "retain_original_source_and_x86_runtime": True,
            "previous_arm64_image_digest": None,
            "deployment_performed": False,
            "rollback_exercised": False,
            "gate": "Before deployment, pin previous device image/healthcheck and verify rollback",
        },
        "ARM64_STATIC_COMPATIBILITY_VERIFIED": False,
        "ARM64_EMULATED_RUNTIME_VERIFIED": False,
        "ARM64_REAL_DEVICE_VERIFIED": False,
        "phase6a": "BLOCKED / INCONCLUSIVE",
    }


def binfmt_observation(root: Path = Path("/proc/sys/fs/binfmt_misc")) -> dict:
    entries = {}
    advertised = None
    filesystem_evidence = None
    if root == Path("/proc/sys/fs/binfmt_misc") and Path("/proc/filesystems").is_file():
        raw_filesystems = Path("/proc/filesystems").read_bytes()
        advertised = any(
            line.split()[-1] == "binfmt_misc"
            for line in raw_filesystems.decode().splitlines()
            if line.split()
        )
        filesystem_evidence = {
            "path": "/proc/filesystems",
            "sha256": hashlib.sha256(raw_filesystems).hexdigest(),
        }
    if root.is_dir():
        for path in sorted(root.iterdir()):
            if path.name == "register" or not path.is_file():
                continue
            with path.open("rb") as source:
                raw = source.read(4097)
            if len(raw) > 4096:
                raise ValueError("ARM64_BINFMT_ENTRY_TOO_LARGE")
            entries[path.name] = {
                "text": raw.decode(errors="replace"),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
    return {
        "path": str(root),
        "exposed_directory": root.is_dir(),
        "entries": entries,
        "kernel_filesystem_advertised": advertised,
        "filesystem_evidence": filesystem_evidence,
        "kernel_support": "EXPOSED" if entries else "UNKNOWN_NOT_EXPOSED_OR_NOT_REGISTERED",
        "registration_changed": False,
        "emulator_executed": False,
        "arm64_registration_observed": any(
            "aarch64" in k.lower() or "aarch64" in v["text"].lower() for k, v in entries.items()
        ),
    }


def emulation_preparation_observation() -> dict:
    """Observe local paths and registration only; never invoke Docker or a foreign ELF."""
    emulator = shutil.which("qemu-aarch64-static") or shutil.which("qemu-aarch64")
    return {
        "qemu_path": emulator,
        "qemu_sha256": hashlib.sha256(Path(emulator).read_bytes()).hexdigest()
        if emulator
        else None,
        "binfmt_misc": binfmt_observation(),
        "docker_cli_path": shutil.which("docker"),
        "docker_daemon_inventory": "NOT_QUERIED_NO_DOCKER_EXECUTION_AUTHORITY",
        "ARM64_base_image_digest": None,
        "ARM64_base_cache": "UNKNOWN_NO_VERIFIED_LOCAL_ARM64_IMAGE_BOUND",
        "Python_3_12_interpreter": "UNKNOWN_TARGET_NOT_HOST_PYTHON",
        "dynamic_loader": {"required": "/lib/ld-linux-aarch64.so.1", "observed": None},
        "GLIBC": None,
        "libstdcxx": None,
        "FFmpeg": None,
        "ROS2_Jazzy": None,
        "QEMU_executed": False,
        "installed": False,
        "registration_changed": False,
    }


def arm64_dependency_plan(lock_path: Path, lock_sha256: str, hardware_profile: Path) -> dict:
    audit = arm64_readiness(lock_path, lock_sha256, hardware_profile)
    lock = json.loads(lock_path.read_bytes())
    candidates = []
    for item in lock["packages"]:
        if item["architecture"] == "pure_python":
            continue
        if item.get("binding_path"):
            binding = json.loads(Path(item["binding_path"]).read_bytes())
            requires = binding.get("requirements")
        else:
            with zipfile.ZipFile(item["artifact_path"]) as archive:
                names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
                if len(names) != 1 or archive.getinfo(names[0]).file_size > 1024**2:
                    raise ValueError("ARM64_METADATA_BOUNDARY")
                requires = (
                    Parser().parsestr(archive.read(names[0]).decode()).get_all("Requires-Dist", [])
                )
        candidates.append(
            {
                "name": item["name"],
                "version": item["version"],
                "python_target": "CPython3.12",
                "architecture_target": "aarch64",
                "requires_python_source": item.get("requires_python"),
                "source_x86_artifact_sha256": item["artifact_sha256"],
                "source_supplier": item.get("supplier", "Pinned previously verified PyPI Wheel"),
                "source_direct_dependencies": requires,
                "source_transitive_versions": lock["resolver"]["selected_versions"],
                "target_transitive_resolution": "UNKNOWN_NEEDS_ARM64_MARKER_AND_ARTIFACT_RESOLUTION",
                "official_metadata_query_plan": f"https://pypi.org/pypi/{item['name']}/{item['version']}/json",
                "metadata_query_executed": False,
                "arm64_distribution_availability": "UNKNOWN_NOT_QUERIED",
                "wheel_candidate": {
                    "filename": None,
                    "sha256": None,
                    "size": None,
                    "download_url": None,
                    "tag_selection": "cp312 or supported abi3; aarch64 platform; target GLIBC still UNKNOWN",
                },
                "deb_candidate": {
                    "name": None,
                    "version": None,
                    "sha256": None,
                    "status": "UNKNOWN_OFFICIAL_ARM64_INDEX_NOT_ACQUIRED_STRICT_PIN_REQUIRED",
                },
                "content_policy": "REQUIRED_ON_ACTUAL_ARM64_BYTES_NO_X86_APPROVAL_INHERITANCE",
                "ABI": "UNKNOWN_ELF183_NEEDED_GLIBC_GLIBCXX_AND_LOADER_REQUIRED",
            }
        )
    if len(candidates) != 8 or len({x["name"] for x in candidates}) != 8:
        raise ValueError("ARM64_EXPECTED_EIGHT_NATIVE_DEPENDENCIES")
    return {
        "status": "EIGHT_NATIVE_DEPENDENCY_PLAN_VALIDATED_NOT_RUNTIME_READY",
        "ARM64_DEPENDENCY_PLAN_VERIFIED": True,
        "verification_scope": "PINNED_X86_LOCK_AND_EXPLICIT_UNKNOWNS_ONLY",
        "native_packages": candidates,
        "audit": audit,
        "binfmt_misc": binfmt_observation(),
        "new_download_count": None,
        "download_count_reason": "No official ARM64 metadata/artifact closure; cannot infer files from relation count",
        "new_requests_executed": 0,
        "ARM64_STATIC_COMPATIBILITY_VERIFIED": False,
        "ARM64_EMULATED_RUNTIME_VERIFIED": False,
        "ARM64_REAL_DEVICE_VERIFIED": False,
        "additional_native_support": audit["additional_native_support"],
    }
