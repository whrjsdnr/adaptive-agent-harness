"""Offline installation planning only; not an execution or exception grant."""

from pathlib import PurePosixPath
from typing import Literal, Self

from pydantic import Field, model_validator

from .base import SHA256, Contract, Fact, content_hash
from .environment import EnvironmentSpecification
from .harness import HostPath, SafeText
from .profiles import ResourceLimits
from .secure_build import BuildSandbox
from .wheel_build import InstallationReadiness


def installation_environment(spec: EnvironmentSpecification, candidate: str) -> dict[str, str]:
    output = PurePosixPath(candidate) / "output"
    prefix = PurePosixPath(spec.interpreter).parent.parent
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "UV_HTTP_RETRIES": "0",
        "UV_OFFLINE": "1",
        "UV_NO_CONFIG": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_LINK_MODE": "copy",
        "LD_LIBRARY_PATH": str(prefix) + "/lib:/runtime-libs",
        "HOME": str(output),
        "TMPDIR": str(output / "tmp"),
        "UV_CACHE_DIR": str(output / "cache"),
        "XDG_CACHE_HOME": str(output / "cache"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


class StartupDiagnosticBinding(Contract):
    review_sha256: SHA256
    receipt_sha256: SHA256
    report_sha256: SHA256
    runtime_sha256: SHA256
    runtime_manifest_sha256: SHA256
    libraries_manifest_sha256: SHA256
    wheel_sha256: SHA256
    pth_sha256: SHA256
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    evidence_files: dict[HostPath, SHA256]
    python_version: Literal["3.12.14"] = "3.12.14"
    scope: Literal["ONE_EXPLICIT_SITE_ADDSITEDIR_ONLY"] = "ONE_EXPLICIT_SITE_ADDSITEDIR_ONLY"
    user_namespace: Literal["SHARED", "DISTINCT"]
    status: Literal["PASS"] = "PASS"
    installation_authorized: Literal[False] = False


class InstallationMount(Contract):
    source: HostPath
    destination: HostPath
    readonly: bool


class InstallationCommand(Contract):
    stage: Literal["CREATE_EMPTY_VENV", "INSTALL_PINNED_WHEELS"]
    argv: tuple[SafeText, ...]
    cwd: HostPath
    scope: Literal["FUTURE_VERIFIED_INSTALLATION_SANDBOX"] = "FUTURE_VERIFIED_INSTALLATION_SANDBOX"


class OfflineInstallationPlan(Contract):
    specification: EnvironmentSpecification
    managed_root: HostPath
    candidate_root: HostPath
    runtime_manifest: HostPath
    runtime_manifest_sha256: SHA256
    libraries_manifest: HostPath
    libraries_manifest_sha256: SHA256
    sandbox: BuildSandbox
    # Installer memory can exceed the Agent runtime target; separately approval-bound.
    installer_resource_limits: ResourceLimits | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    require_distinct_user_namespace: bool = True
    disk_budget_bytes: int = Field(gt=0, le=16 * 1024**3)
    compressed_wheel_bytes: int = Field(ge=0)
    declared_unpacked_bytes: int = Field(ge=0)
    free_disk_bytes: Fact[int]
    runtime_ram_required_bytes: Fact[int] = Field(default_factory=Fact)
    dependency_status: Literal["SATISFIABLE", "CONFLICT", "UNKNOWN"]
    archive_verified_wheels: int = Field(ge=0)
    commands: tuple[InstallationCommand, ...]
    mounts: tuple[InstallationMount, ...]
    environment: dict[SafeText, SafeText]
    inherit_environment: Literal[False] = False
    requirements_lock: str = Field(min_length=1, max_length=65536)
    startup_diagnostic: StartupDiagnosticBinding | None = None
    readiness: InstallationReadiness
    # Today's NativeProvisioningRuntime is not an OS/resource sandbox.
    executor_implemented: Literal[False] = False
    execute_authorized: Literal[False] = False
    max_attempts: Literal[1] = 1
    automatic_retry: Literal[False] = False
    rollback: Literal["REMOVE_ONLY_OWNED_FAILED_CANDIDATE_AFTER_CONFIRMED_STOP"] = (
        "REMOVE_ONLY_OWNED_FAILED_CANDIDATE_AFTER_CONFIRMED_STOP"
    )

    @model_validator(mode="after")
    def blocked_until_executor_exists(self) -> Self:
        if self.readiness.specification_sha256 != content_hash(
            self.specification.model_dump(mode="json")
        ):
            raise ValueError("INSTALL_SPECIFICATION_BINDING_MISMATCH")
        if self.readiness.state == "READY":
            raise ValueError("INSTALLATION_EXECUTOR_NOT_IMPLEMENTED")
        candidate = PurePosixPath(self.candidate_root)
        if candidate.parent != PurePosixPath(self.managed_root):
            raise ValueError("CANDIDATE_OUTSIDE_MANAGED_ROOT")
        output = candidate / "output"
        writable = [m for m in self.mounts if not m.readonly]
        if (
            len(writable) != 1
            or writable[0].source != str(output)
            or writable[0].destination != str(output)
        ):
            raise ValueError("ONLY_CANDIDATE_OUTPUT_WRITABLE")
        for mount in self.mounts:
            if mount.readonly and (
                PurePosixPath(mount.source).is_relative_to(output)
                or PurePosixPath(mount.destination).is_relative_to(output)
            ):
                raise ValueError("WRITABLE_ALIAS_OF_INSTALL_INPUT")
        readonly = candidate / "readonly"
        prefix = str(PurePosixPath(self.specification.interpreter).parent.parent)
        expected_mounts = {
            (str(output), str(output), False),
            (str(readonly / "runtime"), prefix, True),
            (str(readonly / "uv"), self.specification.installer, True),
            (str(readonly / "libraries"), "/runtime-libs", True),
            (str(readonly / "libraries/ld-linux-x86-64.so.2"), "/lib64/ld-linux-x86-64.so.2", True),
            (str(readonly / "wheels"), str(readonly / "wheels"), True),
            (str(readonly / "requirements.lock"), str(readonly / "requirements.lock"), True),
            (self.specification.source_root, self.specification.source_root, True),
        }
        if self.specification.model_root:
            expected_mounts.add(
                (self.specification.model_root, self.specification.model_root, True)
            )
        if (
            any(m.destination == "/" for m in self.mounts)
            or len(self.mounts) != len(expected_mounts)
            or {(m.source, m.destination, m.readonly) for m in self.mounts} != expected_mounts
        ):
            raise ValueError("UNREVIEWED_INSTALL_MOUNT")
        if (
            self.environment.get("UV_OFFLINE") != "1"
            or self.environment.get("UV_PYTHON_DOWNLOADS") != "never"
        ):
            raise ValueError("OFFLINE_INSTALL_ENVIRONMENT_REQUIRED")
        if self.environment != installation_environment(self.specification, self.candidate_root):
            raise ValueError("UNREVIEWED_INSTALL_ENVIRONMENT")
        if self.sandbox.python_version != self.specification.python_version:
            raise ValueError("INSTALL_PYTHON_VERSION_MISMATCH")
        installer_limits = self.installer_resource_limits or self.specification.resource_limits
        if (self.sandbox.cpu_cores, self.sandbox.ram_bytes) != (
            installer_limits.cpu_cores,
            installer_limits.ram_bytes,
        ):
            raise ValueError("INSTALL_RESOURCE_CONTRACT_MISMATCH")
        lock = (
            "\n".join(
                f"{w.name}=={w.version} --hash=sha256:{w.sha256}"
                for w in self.specification.dependencies.wheels
            )
            + "\n"
        )
        if self.requirements_lock != lock:
            raise ValueError("INSTALL_LOCK_NOT_EXACTLY_HASH_PINNED")
        if len(self.commands) != 2:
            raise ValueError("FIXED_INSTALL_COMMANDS_REQUIRED")
        if [c.stage for c in self.commands] != ["CREATE_EMPTY_VENV", "INSTALL_PINNED_WHEELS"]:
            raise ValueError("INSTALL_COMMAND_STAGE_MISMATCH")
        expected_create = (
            self.specification.installer,
            "venv",
            "--offline",
            "--no-config",
            "--no-project",
            "--no-python-downloads",
            "--python",
            self.specification.interpreter,
            str(output / "venv"),
        )
        expected_install = (
            self.specification.installer,
            "pip",
            "install",
            "--offline",
            "--no-config",
            "--no-index",
            "--no-build",
            "--no-deps",
            "--require-hashes",
            "--python",
            str(output / "venv/bin/python"),
            "--find-links",
            str(candidate / "readonly/wheels"),
            "--requirement",
            str(candidate / "readonly/requirements.lock"),
        )
        if (self.commands[0].argv, self.commands[1].argv) != (expected_create, expected_install):
            raise ValueError("UNREVIEWED_INSTALL_COMMAND")
        if any(c.cwd != str(output) for c in self.commands):
            raise ValueError("INSTALL_CWD_OUTSIDE_OUTPUT")
        return self
