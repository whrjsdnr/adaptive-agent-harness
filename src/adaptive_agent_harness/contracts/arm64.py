"""ARM64 preparation evidence; these records never grant runtime authority."""

from typing import Literal

from pydantic import Field

from .apt_repository import DebianPackageLock
from .base import SHA256, Contract


class Arm64DebianArtifact(DebianPackageLock):
    architecture: Literal["arm64", "all"]


class Arm64PackageBinding(Contract):
    name: str
    version: str
    architecture: Literal["aarch64", "pure_python"]
    python_target: Literal["3.12"] = "3.12"
    artifact_sha256: SHA256
    digest_kind: Literal[
        "WHEEL_SHA256", "FILE_INVENTORY_MANIFEST_SHA256", "PURE_RUNTIME_ZIP_SHA256"
    ]
    requires_python: str | None
    requirements: tuple[str, ...] = ()
    supplier: str
    source: str
    metadata_sha256: SHA256
    files: dict[str, dict] = Field(default_factory=dict)
    native_files: tuple[dict, ...] = ()
    projection_scope: dict | None = None
    wheel_tags: tuple[str, ...] = ()
    source_provenance: dict = Field(default_factory=dict)
    content_policy: Literal["PASS_STATIC", "BLOCKED", "UNKNOWN"]
    static_scope: str
    reuse_approval: Literal["REQUIRED_FOR_ARM64_RUNTIME"] = "REQUIRED_FOR_ARM64_RUNTIME"
    runtime_verified: Literal[False] = False


class Arm64LockPreparation(Contract):
    protocol: Literal["ARM64_DEPENDENCY_PREPARATION_V1"] = "ARM64_DEPENDENCY_PREPARATION_V1"
    status: Literal["BLOCKED_NOT_INSTALLABLE"] = "BLOCKED_NOT_INSTALLABLE"
    packages: tuple[Arm64PackageBinding, ...]
    resolver: dict
    native_search: dict
    runtime_observation: dict
    blockers: tuple[str, ...]
    dependency_lock_verified: Literal[False] = False
    execution_authorized: Literal[False] = False
    runtime_verified: Literal[False] = False


class QemuPythonBinding(Contract):
    """An explicit argv/layout binding, never an execution grant or ABI result."""

    protocol: Literal["EXPLICIT_QEMU_PYTHON_V1"] = "EXPLICIT_QEMU_PYTHON_V1"
    base_manifest_digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    dependency_lock_sha256: SHA256
    system_dependency_manifest_sha256: SHA256
    emulator: Literal["/opt/aah/emulator/qemu-aarch64-static"] = (
        "/opt/aah/emulator/qemu-aarch64-static"
    )
    rootfs: Literal["/"] = "/"
    system_library_path: Literal["/opt/aah/system-libs"] = "/opt/aah/system-libs"
    python: Literal["/usr/local/bin/python3.12"] = "/usr/local/bin/python3.12"
    loader: Literal["/usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1"] = (
        "/usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1"
    )
    emulator_sha256: SHA256
    python_sha256: SHA256
    loader_sha256: SHA256
    uid: Literal[65532] = 65532
    gid: Literal[65532] = 65532
    network: Literal["none"] = "none"
    work_noexec: Literal[True] = True
    read_only_rootfs: Literal[True] = True
    global_binfmt_changes: Literal[False] = False
    execution_authority: Literal[False] = False
