"""Offline environment materialization, exact approvals, durable attempts and cleanup."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import (
    EnvironmentSpecification,
    ProvisionApproval,
    ProvisionOperation,
    ProvisionResult,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.installation import (
    OfflineInstallationPlan,
    StartupDiagnosticBinding,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import (
    canonical_json,
    no_symlink_ancestors,
    read_regular,
    write_package,
)
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.runtime.docker import DockerCLI, RuntimeFailure
from adaptive_agent_harness.runtime.provisioning import NativeProvisioningRuntime

from .wheel_policy import environment_policy_hash


class PythonEnvironmentRuntime(Protocol):
    def create(
        self, uv: str, interpreter: str, environment: Path, *, cwd: Path, timeout: float
    ) -> None: ...
    def install(
        self,
        uv: str,
        environment: Path,
        requirements: Path,
        wheelhouse: Path,
        *,
        cwd: Path,
        timeout: float,
    ) -> None: ...
    def attest(self, environment: Path, *, cwd: Path, timeout: float) -> dict: ...


def file_hash(path: Path) -> str:
    with regular_file(path.parent, path.name) as stream:
        digest = hashlib.sha256()
        while chunk := stream.read(1024**2):
            digest.update(chunk)
    return digest.hexdigest()


def exclusive_json(path: Path, value: object) -> None:
    """Publish complete JSON by link, without overwriting an existing result."""
    fd, name = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(canonical_json(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(name, path, follow_symlinks=False)
    finally:
        os.unlink(name)


class EnvironmentBuilder:
    def prepare_offline_installation(
        self,
        spec: EnvironmentSpecification,
        wheel_roots: dict[str, Path],
        *,
        sandbox: BuildSandbox,
        runtime_manifest: Path,
        libraries_manifest: Path,
        require_distinct_user_namespace: bool = True,
        startup_diagnostic: StartupDiagnosticBinding | None = None,
        disk_budget_bytes: int = 6 * 1024**3,
        _revalidating: bool = False,
        installer_resource_limits: ResourceLimits | None = None,
    ) -> OfflineInstallationPlan:
        """Read-only plan. Never call the unsandboxed Native runtime or create a venv."""
        from packaging.specifiers import SpecifierSet
        from packaging.utils import parse_wheel_filename
        from packaging.version import Version

        from adaptive_agent_harness.contracts.base import EvidenceKind, Fact
        from adaptive_agent_harness.contracts.installation import (
            InstallationCommand,
            InstallationMount,
            OfflineInstallationPlan,
            installation_environment,
        )
        from adaptive_agent_harness.contracts.secure_build import BuildSandbox
        from adaptive_agent_harness.contracts.wheel_build import InstallationReadiness

        from .dependencies import audit_wheel

        self._check_root()
        spec = EnvironmentSpecification.model_validate_json(spec.model_dump_json())
        sandbox = BuildSandbox.model_validate_json(sandbox.model_dump_json())
        if startup_diagnostic is not None:
            startup_diagnostic = StartupDiagnosticBinding.model_validate_json(
                startup_diagnostic.model_dump_json()
            )
        if spec.backend.value != "PYTHON":
            raise ValueError("NATIVE_PYTHON_PLAN_REQUIRED")
        for path in (
            spec.source_root,
            spec.model_root,
            spec.interpreter,
            spec.installer,
            str(Path(spec.interpreter).parent.parent),
            str(Path(spec.installer).parent),
        ):
            if path and (
                self.root.is_relative_to(Path(path)) or Path(path).is_relative_to(self.root)
            ):
                raise ValueError("MANAGED_ROOT_OVERLAPS_PROTECTED_INPUT")
        candidate = self.root / ("candidate-" + str(spec.environment_id))
        if candidate.exists() or candidate.is_symlink():
            no_symlink_ancestors(candidate)
            info = candidate.stat()
            if not _revalidating or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError("INSTALL_CANDIDATE_ALREADY_EXISTS")
        self._verify_inputs(spec)
        for path, digest in [
            (spec.interpreter, spec.interpreter_sha256),
            (spec.installer, spec.installer_sha256),
        ]:
            if file_hash(Path(path)) != digest:
                raise ValueError("INSTALL_TOOL_CHANGED")
        if (Path(spec.interpreter).parent.parent / "pyvenv.cfg").exists():
            raise ValueError("BASE_INTERPRETER_REQUIRED")
        for path in (runtime_manifest, libraries_manifest):
            no_symlink_ancestors(path.absolute())
        runtime_raw, _ = read_regular(runtime_manifest.parent, runtime_manifest.name, 2 * 1024**2)
        runtime = json.loads(runtime_raw)
        if runtime.get("base_prefix") != str(Path(spec.interpreter).parent.parent):
            raise ValueError("RUNTIME_MANIFEST_PREFIX_MISMATCH")
        if runtime.get("python_version_from_pinned_header") != spec.python_version:
            raise ValueError("RUNTIME_MANIFEST_PYTHON_MISMATCH")
        runtime_bytes = 0
        for name, item in runtime["files"].items():
            path = Path(runtime["base_prefix"]) / name
            if path.is_absolute() and (".." in Path(name).parts or Path(name).is_absolute()):
                raise ValueError("RUNTIME_MANIFEST_ESCAPE")
            if str(path) != item["source"] or file_hash(path) != item["sha256"]:
                raise ValueError("RUNTIME_FILE_CHANGED")
            runtime_bytes += path.stat().st_size
        lib_raw, _ = read_regular(libraries_manifest.parent, libraries_manifest.name, 65536)
        for item in json.loads(lib_raw).values():
            if file_hash(Path(item["source"])) != item["sha256"]:
                raise ValueError("NATIVE_LIBRARY_CHANGED")
        blockers = [
            "INSTALLATION_SANDBOX_ADAPTER_NOT_IMPLEMENTED",
            "PERSISTENT_OUTPUT_UID_AND_CLEANUP_NOT_VERIFIED",
            "OUTPUT_DISK_QUOTA_NOT_VERIFIED",
            "UV_GENERATED_STARTUP_FILES_NOT_REVIEWED",
            "INSTALL_EXECUTION_APPROVAL_REQUIRED",
        ]
        unknowns = ["INSTALLER_PEAK_RAM_UNKNOWN", "NATIVE_ML_ABI_NOT_VERIFIED"]
        unknowns.append("UV_NATIVE_LIBRARY_ABI_NOT_VERIFIED")
        if require_distinct_user_namespace:
            blockers.append("DISTINCT_USER_NAMESPACE_UNAVAILABLE_ON_REVIEWED_DOCKER")
        audits = []
        total = unpacked = 0
        accepted = 0
        for wheel in spec.dependencies.wheels:
            if wheel.filename not in wheel_roots:
                blockers.append("WHEEL_MISSING:" + wheel.name)
                continue
            root = wheel_roots[wheel.filename].absolute()
            if root.is_relative_to(self.root):
                raise ValueError("INSTALL_INPUT_OVERLAPS_OUTPUT_ROOT")
            item = audit_wheel(root, wheel.filename, expected=wheel, max_bytes=spec.max_wheel_bytes)
            audits.append(item)
            total += wheel.size_bytes
            with regular_file(root, wheel.filename) as stream, zipfile.ZipFile(stream) as archive:
                unpacked += sum(e.file_size for e in archive.infolist())
            if not any(
                str(t) in spec.compatible_tags for t in parse_wheel_filename(wheel.filename)[3]
            ):
                blockers.append("WHEEL_TAG_INCOMPATIBLE:" + wheel.name)
            if item.distribution.requires_python and Version(
                spec.python_version
            ) not in SpecifierSet(item.distribution.requires_python):
                blockers.append("WHEEL_PYTHON_INCOMPATIBLE:" + wheel.name)
            try:
                inspect_wheel(
                    root,
                    wheel.filename,
                    expected=wheel,
                    pth_approvals=spec.pth_exceptions,
                    startup_validations=spec.pth_startup_validations,
                    runtime_sha256=environment_policy_hash(spec),
                    credential_reviews=spec.credential_reviews,
                    credential_approvals=spec.credential_approvals,
                )
                accepted += 1
            except ValueError:
                blockers.append("INSTALL_POLICY_REJECTED:" + wheel.name)
        from .dependencies import validate_wheel_closure

        dependency_status, dependency_blockers, _ = validate_wheel_closure(
            spec.dependencies,
            tuple(a.distribution for a in audits),
            python_version=spec.python_version,
        )
        blockers.extend(dependency_blockers)
        free = shutil.disk_usage(self.root).free
        # Declared ZIP bytes and planning budgets are not measured installed size/RAM.
        if (
            total > spec.max_total_wheel_bytes
            or total + unpacked + runtime_bytes > disk_budget_bytes
        ):
            blockers.append("INSTALL_DISK_BUDGET_INSUFFICIENT")
        if free < disk_budget_bytes:
            blockers.append("HOST_DISK_SPACE_INSUFFICIENT")
        if startup_diagnostic is None:
            blockers.append("STARTUP_DIAGNOSTIC_NOT_BOUND")
        elif (
            startup_diagnostic.runtime_manifest_sha256 != hashlib.sha256(runtime_raw).hexdigest()
            or startup_diagnostic.libraries_manifest_sha256 != hashlib.sha256(lib_raw).hexdigest()
            or startup_diagnostic.image_id != sandbox.image_id
        ):
            blockers.append("STARTUP_DIAGNOSTIC_CONTEXT_MISMATCH")
        elif startup_diagnostic.runtime_sha256 != environment_policy_hash(spec):
            blockers.append("DIAGNOSTIC_IS_NOT_FINAL_ENVIRONMENT_STARTUP_APPROVAL")
        output = candidate / "output"
        readonly = candidate / "readonly"
        lock = (
            "\n".join(
                f"{w.name}=={w.version} --hash=sha256:{w.sha256}" for w in spec.dependencies.wheels
            )
            + "\n"
        )
        commands = (
            InstallationCommand(
                stage="CREATE_EMPTY_VENV",
                cwd=str(output),
                argv=(
                    spec.installer,
                    "venv",
                    "--offline",
                    "--no-config",
                    "--no-project",
                    "--no-python-downloads",
                    "--python",
                    spec.interpreter,
                    str(output / "venv"),
                ),
            ),
            InstallationCommand(
                stage="INSTALL_PINNED_WHEELS",
                cwd=str(output),
                argv=(
                    spec.installer,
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
                    str(readonly / "wheels"),
                    "--requirement",
                    str(readonly / "requirements.lock"),
                ),
            ),
        )
        mounts = [
            InstallationMount(source=str(output), destination=str(output), readonly=False),
            InstallationMount(
                source=str(readonly / "runtime"), destination=runtime["base_prefix"], readonly=True
            ),
            InstallationMount(
                source=str(readonly / "uv"), destination=spec.installer, readonly=True
            ),
            InstallationMount(
                source=str(readonly / "libraries"), destination="/runtime-libs", readonly=True
            ),
            InstallationMount(
                source=str(readonly / "libraries/ld-linux-x86-64.so.2"),
                destination="/lib64/ld-linux-x86-64.so.2",
                readonly=True,
            ),
            InstallationMount(
                source=str(readonly / "wheels"), destination=str(readonly / "wheels"), readonly=True
            ),
            InstallationMount(
                source=str(readonly / "requirements.lock"),
                destination=str(readonly / "requirements.lock"),
                readonly=True,
            ),
            InstallationMount(source=spec.source_root, destination=spec.source_root, readonly=True),
        ]
        if spec.model_root:
            mounts.append(
                InstallationMount(
                    source=spec.model_root, destination=spec.model_root, readonly=True
                )
            )
        return OfflineInstallationPlan(
            specification=spec,
            managed_root=str(self.root),
            candidate_root=str(candidate),
            runtime_manifest=str(runtime_manifest.absolute()),
            runtime_manifest_sha256=hashlib.sha256(runtime_raw).hexdigest(),
            libraries_manifest=str(libraries_manifest.absolute()),
            libraries_manifest_sha256=hashlib.sha256(lib_raw).hexdigest(),
            sandbox=sandbox,
            installer_resource_limits=installer_resource_limits,
            require_distinct_user_namespace=require_distinct_user_namespace,
            disk_budget_bytes=disk_budget_bytes,
            compressed_wheel_bytes=total,
            declared_unpacked_bytes=unpacked,
            free_disk_bytes=Fact[int](
                status="KNOWN",
                value=free,
                source="shutil.disk_usage managed root",
                evidence=EvidenceKind.MEASURED,
            ),
            dependency_status=dependency_status,
            archive_verified_wheels=len(audits),
            commands=commands,
            mounts=tuple(mounts),
            requirements_lock=lock,
            startup_diagnostic=startup_diagnostic,
            environment=installation_environment(spec, str(candidate)),
            readiness=InstallationReadiness(
                state="BLOCKED",
                specification_sha256=content_hash(spec.model_dump(mode="json")),
                verified_wheels=accepted,
                blockers=tuple(sorted(set(blockers))),
                unknowns=tuple(unknowns),
            ),
        )

    def __init__(self, root: Path, *, python: PythonEnvironmentRuntime | None = None):
        no_symlink_ancestors(root.absolute())
        self.root = root.resolve(strict=True)
        if any((p / "pyvenv.cfg").exists() for p in (self.root, *self.root.parents)):
            raise ValueError("MANAGED_ROOT_INSIDE_EXISTING_ENVIRONMENT")
        if (
            not self.root.is_dir()
            or self.root.stat().st_uid != os.geteuid()
            or self.root.stat().st_mode & 0o077
        ):
            raise ValueError("PRIVATE_OWNED_ENVIRONMENT_ROOT_REQUIRED")
        self.python = python or NativeProvisioningRuntime()
        info = self.root.stat()
        self._identity = (info.st_dev, info.st_ino)

    def _check_root(self):
        no_symlink_ancestors(self.root)
        info = self.root.stat()
        if (
            (info.st_dev, info.st_ino) != self._identity
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("ENVIRONMENT_ROOT_CHANGED")

    def _validate(self, spec, approval, operations):
        spec = EnvironmentSpecification.model_validate_json(spec.model_dump_json())
        approval = ProvisionApproval.model_validate_json(approval.model_dump_json())
        digest = content_hash(spec.model_dump(mode="json"))
        if digest != approval.specification_sha256 or not set(operations).issubset(
            approval.operations
        ):
            raise ValueError("ENVIRONMENT_APPROVAL_MISMATCH")
        self._check_root()
        for protected in (spec.source_root, spec.model_root):
            if protected:
                path = Path(protected).absolute()
                no_symlink_ancestors(path)
                if self.root.is_relative_to(path) or path.is_relative_to(self.root):
                    raise ValueError("MANAGED_ROOT_OVERLAPS_PROTECTED_SOURCE")
        return spec, approval, digest

    def _verify_inputs(self, spec):
        """Recheck immutable input fingerprints without importing source or loading models."""
        no_symlink_ancestors(Path(spec.source_root))
        observed = AgentAnalyzer().analyze(spec.source_root)
        if observed.source.content_sha256 != spec.agent_source_sha256:
            raise ValueError("ENVIRONMENT_SOURCE_CHANGED")
        for name, digest in spec.model_files.items():
            with regular_file(Path(spec.model_root), name) as stream:
                actual = hashlib.sha256()
                while chunk := stream.read(1024**2):
                    actual.update(chunk)
                if actual.hexdigest() != digest:
                    raise ValueError("ENVIRONMENT_MODEL_CHANGED")

    def _copy_wheels(self, spec, source, destination):
        if spec.dependencies.missing or spec.dependencies.unknowns:
            raise ValueError("NEEDS_DEPENDENCY")
        destination.mkdir(mode=0o700)
        total = 0
        for wheel in spec.dependencies.wheels:
            total += wheel.size_bytes
            if wheel.size_bytes > spec.max_wheel_bytes or total > spec.max_total_wheel_bytes:
                raise ValueError("WHEEL_SIZE_LIMIT")
            # Verified copies are installed, never mutable caller/cache paths.
            with regular_file(source.absolute(), wheel.filename) as stream:
                path = destination / wheel.filename
                digest = hashlib.sha256()
                size = 0
                with path.open("xb") as target:
                    os.fchmod(target.fileno(), 0o444)
                    while chunk := stream.read(1024**2):
                        size += len(chunk)
                        if size > wheel.size_bytes:
                            raise ValueError("WHEEL_SIZE_MISMATCH")
                        digest.update(chunk)
                        target.write(chunk)
            if digest.hexdigest() != wheel.sha256 or size != wheel.size_bytes:
                raise ValueError("WHEEL_HASH_MISMATCH")
            inspected = inspect_wheel(
                destination,
                wheel.filename,
                max_bytes=spec.max_wheel_bytes,
                expected=wheel
                if wheel.source_approval is not None or wheel.source_evidence is not None
                else None,
                pth_approvals=spec.pth_exceptions,
                startup_validations=spec.pth_startup_validations,
                runtime_sha256=environment_policy_hash(spec),
                credential_reviews=spec.credential_reviews,
                credential_approvals=spec.credential_approvals,
            )
            if inspected.artifact.sha256 != wheel.sha256:
                raise ValueError("WHEEL_HASH_MISMATCH")
            if (
                wheel.metadata_sha256 is not None
                and inspected.artifact.metadata_sha256 != wheel.metadata_sha256
            ):
                raise ValueError("WHEEL_METADATA_HASH_MISMATCH")
            from packaging.markers import default_environment
            from packaging.requirements import Requirement
            from packaging.specifiers import SpecifierSet
            from packaging.utils import canonicalize_name, parse_wheel_filename
            from packaging.version import Version

            if not any(
                str(t) in spec.compatible_tags for t in parse_wheel_filename(wheel.filename)[3]
            ):
                raise ValueError("INCOMPATIBLE_WHEEL_TAG")
            if inspected.requires_python and Version(spec.python_version) not in SpecifierSet(
                inspected.requires_python
            ):
                raise ValueError("INCOMPATIBLE_WHEEL_PYTHON")
            versions = {canonicalize_name(w.name): w.version for w in spec.dependencies.wheels}
            marker_env = default_environment() | {
                "sys_platform": "linux",
                "os_name": "posix",
                "platform_machine": "x86_64",
                "python_version": "3.12",
                "python_full_version": spec.python_version,
            }
            for text in inspected.requirements:
                req = Requirement(text)
                extras = spec.dependencies.selected_extras.get(
                    canonicalize_name(wheel.name), ()
                ) or ("",)
                if req.marker and not any(
                    req.marker.evaluate(marker_env | {"extra": e}) for e in extras
                ):
                    continue
                name = canonicalize_name(req.name)
                if name not in versions or Version(versions[name]) not in req.specifier:
                    raise ValueError("INCOMPLETE_WHEEL_DEPENDENCY_CLOSURE")

    def build_python(
        self,
        specification: EnvironmentSpecification,
        approval: ProvisionApproval,
        *,
        wheel_root: Path | None = None,
        install: bool = False,
    ) -> ProvisionResult:
        operations = (
            (ProvisionOperation.CREATE, ProvisionOperation.INSTALL)
            if install
            else (ProvisionOperation.CREATE,)
        )
        spec, approval, digest = self._validate(specification, approval, operations)
        if spec.backend.value != "PYTHON":
            raise ValueError("PYTHON_BACKEND_REQUIRED")
        if (Path(spec.interpreter).parent.parent / "pyvenv.cfg").exists():
            raise ValueError("BASE_INTERPRETER_REQUIRED")
        if (
            file_hash(Path(spec.interpreter)) != spec.interpreter_sha256
            or file_hash(Path(spec.installer)) != spec.installer_sha256
        ):
            raise ValueError("PROVISIONER_IDENTITY_CHANGED")
        return self._attempt(
            spec,
            approval,
            digest,
            lambda folder, remaining: self._python(spec, folder, remaining, wheel_root, install),
        )

    def _python(self, spec, folder, remaining, wheel_root, install):
        environment = folder / "venv"
        self.python.create(
            spec.installer, spec.interpreter, environment, cwd=folder, timeout=remaining()
        )
        cfg, _ = read_regular(environment, "pyvenv.cfg", 65536)
        if "include-system-site-packages = false" not in cfg.decode():
            raise ValueError("NONISOLATED_ENVIRONMENT")
        if install:
            if wheel_root is None:
                raise ValueError("NEEDS_DEPENDENCY")
            self._copy_wheels(spec, wheel_root, folder / "wheels")
            lock = folder / "requirements.lock"
            lock.write_text(
                "\n".join(
                    f"{w.name}=={w.version} --hash=sha256:{w.sha256}"
                    for w in spec.dependencies.wheels
                )
                + "\n"
            )
            self.python.install(
                spec.installer,
                environment,
                lock,
                folder / "wheels",
                cwd=folder,
                timeout=remaining(),
            )
            for wheel in spec.dependencies.wheels:
                copied = folder / "wheels" / wheel.filename
                if copied.stat().st_size != wheel.size_bytes or file_hash(copied) != wheel.sha256:
                    raise ValueError("WHEEL_CHANGED_DURING_INSTALL")
            # Metadata inspection only; never import installed Agent/ML packages.
            from email.parser import BytesParser

            from packaging.utils import canonicalize_name

            site = environment / "lib/python3.12/site-packages"
            actual = {}
            for path in site.glob("*.dist-info/METADATA"):
                data, _ = read_regular(site, path.relative_to(site).as_posix(), 2 * 1024**2)
                msg = BytesParser().parsebytes(data)
                actual[canonicalize_name(msg["Name"])] = msg["Version"]
            if any(
                actual.get(canonicalize_name(w.name)) != w.version for w in spec.dependencies.wheels
            ):
                raise ValueError("INSTALLED_METADATA_MISMATCH")
        observed = self.python.attest(environment, cwd=folder, timeout=remaining())
        if (
            Path(observed["prefix"]) != environment
            or observed["python"] != spec.python_version
            or Path(observed["base_prefix"]).resolve()
            != Path(spec.interpreter).parent.parent.resolve()
        ):
            raise ValueError("ENVIRONMENT_ATTESTATION_MISMATCH")
        for name in observed["paths"]:
            path = Path(name)
            if "site-packages" in path.parts and not path.is_relative_to(environment):
                raise ValueError("EXTERNAL_SITE_PACKAGES_FORBIDDEN")
        exclusive_json(folder / "attestation.json", observed)
        exclusive_json(
            folder / "dependency-manifest.json", spec.dependencies.model_dump(mode="json")
        )
        exclusive_json(folder / "model-manifest.json", spec.model_files)
        (folder / "environment.env.example").write_text(
            "# Variable names only; no inherited credentials.\n"
            + "\n".join(v.name + "=" for v in spec.environment_variables)
            + "\n"
        )
        return {
            "state": "INSTALLED_UNVALIDATED" if install else "CREATED_EMPTY",
            "environment_path": str(environment),
        }

    def _attempt(self, spec, approval, digest, action):
        self._check_root()
        lock_path = self.root / ("approval-" + str(approval.approval_id) + ".lock")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("PROVISION_APPROVAL_ALREADY_IN_USE") from None
            journal = self.root / ("approval-" + str(approval.approval_id) + ".json")
            ledger = (
                json.loads(read_regular(self.root, journal.name, 65536)[0])
                if journal.exists()
                else {
                    "specification_sha256": digest,
                    "approval_sha256": content_hash(approval.model_dump(mode="json")),
                    "attempts": 0,
                    "elapsed": 0.0,
                    "active": False,
                }
            )
            if (
                ledger["specification_sha256"] != digest
                or ledger.get("approval_sha256") != content_hash(approval.model_dump(mode="json"))
                or ledger["active"]
            ):
                raise ValueError("APPROVAL_ACTIVE_OR_INTERRUPTED_UNKNOWN")
            if (
                ledger["attempts"] >= approval.budget.max_runs
                or ledger["elapsed"] >= approval.budget.max_total_seconds
            ):
                raise ValueError("PROVISION_BUDGET_EXHAUSTED")
            attempt = uuid4()
            folder = self.root / ("candidate-" + str(attempt))
            folder.mkdir(mode=0o700)
            start = time.monotonic()
            budget = approval.budget.max_total_seconds - ledger["elapsed"]

            def remaining():
                value = budget - (time.monotonic() - start)
                if value <= 0:
                    raise TimeoutError("PROVISION_BUDGET_EXHAUSTED")
                return value

            def journal_write():
                temporary = self.root / (".ledger-" + str(attempt))
                with temporary.open("x") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    json.dump(ledger, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, journal)

            ledger.update(attempts=ledger["attempts"] + 1, active=True)
            journal_write()
            exclusive_json(
                self.root / (str(attempt) + "-started.json"),
                {
                    "environment_id": str(spec.environment_id),
                    "specification_sha256": digest,
                    "state": "OUTCOME_UNKNOWN_UNTIL_RESULT",
                },
            )
            exclusive_json(folder / "specification.json", spec.model_dump(mode="json"))
            try:
                self._verify_inputs(spec)
                values = action(folder, remaining)
                self._verify_inputs(spec)
            except Exception as error:
                # Cleanup only this exclusively created candidate; earlier environments/results survive.
                code = error.code if isinstance(error, RuntimeFailure) else str(error)
                cleanup_failed = code in (
                    "PROVISION_TERMINATION_UNKNOWN",
                    "PROVISION_CLEANUP_UNKNOWN",
                )
                if not cleanup_failed:
                    try:
                        shutil.rmtree(folder)
                    except OSError:
                        cleanup_failed = True
                if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,100}", code):
                    code = type(error).__name__
                values = {
                    "state": "UNKNOWN"
                    if cleanup_failed
                    else "NEEDS_DEPENDENCY"
                    if str(error) == "NEEDS_DEPENDENCY"
                    else "FAILED",
                    "error_code": "CANDIDATE_CLEANUP_UNKNOWN" if cleanup_failed else code,
                }
            result = ProvisionResult(
                attempt_id=attempt,
                environment_id=spec.environment_id,
                approval_id=approval.approval_id,
                specification_sha256=digest,
                **values,
            )
            # Publish result before releasing the crash reservation. A failed publication remains UNKNOWN.
            exclusive_json(self.root / (str(attempt) + ".json"), result.model_dump(mode="json"))
            ledger.update(
                active=result.state == "UNKNOWN",
                elapsed=ledger["elapsed"] + time.monotonic() - start,
            )
            journal_write()
            return result

    def prepare_container(
        self, specification: EnvironmentSpecification, *, wheel_root: Path
    ) -> Path:
        """Render a wheel-only dependency base image; never call Docker here."""
        spec = EnvironmentSpecification.model_validate_json(specification.model_dump_json())
        self._check_root()
        for protected in (spec.source_root, spec.model_root):
            if protected:
                path = Path(protected)
                no_symlink_ancestors(path)
                if self.root.is_relative_to(path) or path.is_relative_to(self.root):
                    raise ValueError("MANAGED_ROOT_OVERLAPS_PROTECTED_SOURCE")
        if spec.backend.value != "DOCKER":
            raise ValueError("DOCKER_BACKEND_REQUIRED")
        if spec.dependencies.missing or spec.dependencies.unknowns:
            raise ValueError("NEEDS_DEPENDENCY")
        # The small source Builder remains unchanged; large wheels are streamed separately.
        directory = write_package(
            self.root,
            "image-context-" + str(spec.environment_id),
            {
                "Dockerfile": (
                    (
                        f"FROM {spec.image.reference}\nCOPY --chown=0:0 wheels/ /opt/wheels/\nCOPY requirements.lock /opt/requirements.lock\n"
                        + 'RUN ["python", "-m", "pip", "--isolated", "install", "--no-index", "--no-deps", "--only-binary=:all:", "--require-hashes", "--find-links=/opt/wheels", "--requirement=/opt/requirements.lock"]\nUSER 65532:65532\n'
                    ).encode(),
                    0o600,
                ),
                "requirements.lock": (
                    (
                        "\n".join(
                            f"{w.name}=={w.version} --hash=sha256:{w.sha256}"
                            for w in spec.dependencies.wheels
                        )
                        + "\n"
                    ).encode(),
                    0o600,
                ),
                ".dockerignore": (
                    b"*\n!Dockerfile\n!requirements.lock\n!wheels/\n!wheels/**\n",
                    0o600,
                ),
                "specification.json": (canonical_json(spec.model_dump(mode="json")), 0o600),
            },
            private=True,
        )
        try:
            self._copy_wheels(spec, wheel_root, directory / "wheels")
        except Exception:
            shutil.rmtree(directory)
            raise
        return directory

    def build_container(
        self,
        specification: EnvironmentSpecification,
        approval: ProvisionApproval,
        *,
        wheel_root: Path,
        harness: ContainerHarnessSpecification,
        docker: DockerCLI,
    ) -> ProvisionResult:
        spec, approval, digest = self._validate(
            specification, approval, (ProvisionOperation.IMAGE,)
        )
        if harness.agent_source_sha256 != spec.agent_source_sha256 or harness.image != spec.image:
            raise ValueError("ENVIRONMENT_HARNESS_BINDING_MISMATCH")

        def build(folder, remaining):
            context = self.prepare_container(spec, wheel_root=wheel_root)
            tag = "adaptive-environment:" + folder.name.removeprefix("candidate-")
            try:
                # Inspect never pulls. Missing pinned base is a dependency failure, not a download.
                docker.command(
                    ["image", "inspect", spec.image.reference], cwd=context, timeout=remaining()
                )
                image = docker.build(context, tag, harness, remaining(), False)
            except Exception:
                try:
                    docker.remove_image(tag)
                except Exception:
                    raise RuntimeFailure(
                        "PROVISION_CLEANUP_UNKNOWN", "Candidate image removal was not confirmed"
                    ) from None
                raise
            finally:
                try:
                    shutil.rmtree(context)
                except OSError:
                    raise RuntimeFailure(
                        "PROVISION_CLEANUP_UNKNOWN", "Build context cleanup was not confirmed"
                    ) from None
            return {"state": "IMAGE_BUILT_UNVALIDATED", "image_id": image}

        return self._attempt(spec, approval, digest, build)
