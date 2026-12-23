"""Prepare exact offline reviews and validate artifacts, never run a build backend."""

import configparser
import hashlib
import os
import stat
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts.base import EvidenceKind, Fact, content_hash
from adaptive_agent_harness.contracts.environment import EnvironmentSpecification
from adaptive_agent_harness.contracts.harness import reject_packaging_content
from adaptive_agent_harness.contracts.wheel_build import (
    BuildCommand,
    InstallationReadiness,
    SourceBuildApproval,
    SourceBuildPlan,
    SourceBuildRequest,
    SourceBuildResult,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

from .dependencies import inspect_wheel, project_metadata
from .provisioning import EnvironmentBuilder, exclusive_json


def _hash(path: Path) -> str:
    from adaptive_agent_harness.data.local import regular_file

    with regular_file(path.parent.absolute(), path.name) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _runtime_hash(spec: EnvironmentSpecification) -> str:
    from .wheel_policy import environment_policy_hash

    return environment_policy_hash(spec)


class WheelMetadataMismatch(ValueError):
    """Safe comparison evidence only; never retain arbitrary METADATA text."""

    def __init__(self, expected: dict, actual: dict, checks: dict):
        super().__init__("BUILT_WHEEL_PROJECT_METADATA_MISMATCH")
        self.summary = {
            "stage": "PROJECT_METADATA",
            "field_matches": checks,
            "expected_sha256": {k: content_hash(v) for k, v in expected.items()},
            "actual_sha256": {k: content_hash(v) for k, v in actual.items()},
        }


def python_constraint_equal(actual: str | None, expected: str | None) -> bool:
    # Preserve missing-vs-present distinction. Normalize syntax, not supported-version samples.
    if actual is None or expected is None:
        return actual == expected
    return str(SpecifierSet(actual)) == str(SpecifierSet(expected))


class SourceWheelBuilder:
    """No execute method: sandboxed execution needs a future separate approval/adapter."""

    def verify_source(self, request: SourceBuildRequest) -> None:
        request = SourceBuildRequest.model_validate_json(request.model_dump_json())
        root = Path(request.source.root)
        no_symlink_ancestors(root)
        before = root.stat()
        actual, count, total = set(), 0, 0

        def fail(error):
            raise ValueError("SOURCE_UNREADABLE") from error

        for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
            count += len(dirs) + len(files)
            if count > request.budget.max_files * 2:
                raise ValueError("SOURCE_FILE_BUDGET")
            for name in (*dirs, *files):
                if (Path(directory) / name).is_symlink():
                    raise ValueError("SOURCE_SYMLINK")
            for name in files:
                path = Path(directory) / name
                relative = path.relative_to(root).as_posix()
                if relative not in request.source.files:
                    raise ValueError("SOURCE_INVENTORY_CHANGED")
                data, mode = read_regular(
                    root,
                    relative,
                    request.budget.max_source_bytes,
                    reject_hardlinks=True,
                    expected_owner=os.geteuid(),
                )
                if mode & 0o022:
                    raise ValueError("SOURCE_OWNERSHIP_OR_PERMISSIONS")
                reject_packaging_content(relative, data)
                total += len(data)
                if (
                    total > request.budget.max_source_bytes
                    or len(actual) >= request.budget.max_files
                ):
                    raise ValueError("SOURCE_SIZE_OR_FILE_BUDGET")
                if hashlib.sha256(data).hexdigest() != request.source.files[relative]:
                    raise ValueError("SOURCE_HASH_CHANGED")
                actual.add(relative)
        if actual != set(request.source.files) or (root.stat().st_dev, root.stat().st_ino) != (
            before.st_dev,
            before.st_ino,
        ):
            raise ValueError("SOURCE_INVENTORY_CHANGED")

    def _assemble(self, request: SourceBuildRequest, plan_id: UUID) -> SourceBuildPlan:
        payload = {n[4:]: h for n, h in request.source.files.items() if n.startswith("src/")}
        if not payload:
            raise ValueError("SRC_LAYOUT_REQUIRED")
        candidate = Path(request.output_root) / ("source-build-" + str(plan_id))
        env, source, wheels = candidate / "venv", candidate / "source", candidate / "wheels"
        commands = (
            [
                request.installer,
                "venv",
                "--offline",
                "--no-config",
                "--no-project",
                "--no-python-downloads",
                "--python",
                request.interpreter,
                str(env),
            ],
            [
                request.installer,
                "pip",
                "install",
                "--offline",
                "--no-config",
                "--no-index",
                "--no-build",
                "--no-deps",
                "--require-hashes",
                "--python",
                str(env / "bin/python"),
                "--find-links",
                str(candidate / "backend"),
                "--requirement",
                str(candidate / "backend.txt"),
            ],
            [
                str(env / "bin/python"),
                "-I",
                "-B",
                "-c",
                "import "
                + request.backend_identifier
                + "; print("
                + request.backend_identifier
                + ".build_wheel("
                + repr(str(wheels))
                + "))",
            ],
        )
        return SourceBuildPlan(
            plan_id=plan_id,
            request=request,
            request_sha256=content_hash(request.model_dump(mode="json")),
            expected_payload=payload,
            commands=tuple(
                BuildCommand(
                    argv=tuple(c), cwd=str(source), timeout_seconds=request.budget.timeout_seconds
                )
                for c in commands
            ),
            environment={
                "PATH": str(env / "bin") + ":/usr/bin:/bin",
                "HOME": str(candidate / "home"),
                "TMPDIR": str(candidate / "tmp"),
                "UV_CACHE_DIR": str(candidate / "cache"),
                "UV_OFFLINE": "1",
                "UV_NO_CONFIG": "1",
                "UV_PYTHON_DOWNLOADS": "never",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            blockers=("BUILD_EXECUTION_ADAPTER_NOT_IMPLEMENTED",)
            + (
                ()
                if request.sandbox_verification.value is True
                and request.sandbox_verification.evidence == EvidenceKind.MEASURED
                else ("BUILD_SANDBOX_NETWORK_RESOURCE_ENFORCEMENT_UNKNOWN",)
            ),
        )

    def plan(self, request: SourceBuildRequest) -> SourceBuildPlan:
        request = SourceBuildRequest.model_validate_json(request.model_dump_json())
        self.verify_source(request)
        for binary, expected in (
            (request.interpreter, request.interpreter_sha256),
            (request.installer, request.installer_sha256),
        ):
            if any(p in (".venv", "venv", "site-packages") for p in Path(binary).parts):
                raise ValueError("EXISTING_ENVIRONMENT_FORBIDDEN")
            if _hash(Path(binary)) != expected:
                raise ValueError("BUILD_TOOL_HASH_MISMATCH")
        output = Path(request.output_root)
        no_symlink_ancestors(output)
        for protected in (Path(request.source.root), Path(request.backend_root)):
            if output.is_relative_to(protected) or protected.is_relative_to(output):
                raise ValueError("BUILD_OUTPUT_OVERLAPS_INPUT")
        if output.exists() and (
            output.stat().st_uid != os.geteuid() or output.stat().st_mode & 0o077
        ):
            raise ValueError("PRIVATE_BUILD_ROOT_REQUIRED")
        raw, _ = read_regular(Path(request.source.root), "pyproject.toml", 2 * 1024**2)
        project = tomllib.loads(raw.decode())
        build = project.get("build-system", {})
        if (
            set(build) != {"requires", "build-backend"}
            or build["build-backend"] != request.backend_identifier
        ):
            raise ValueError("BUILD_BACKEND_NOT_SUPPORTED")
        if request.backend_identifier == "hatchling.build":
            from .build_backends import validate_hatchling

            validate_hatchling(request, build)
        else:
            if request.backend_dependencies:
                raise ValueError("UV_BUILD_DEPENDENCIES_FORBIDDEN")
            reqs = [Requirement(r) for r in build["requires"]]
            if (
                len(reqs) != 1
                or canonicalize_name(reqs[0].name) != "uv-build"
                or reqs[0].url
                or reqs[0].marker
                or reqs[0].extras
                or Version(request.backend.version) not in reqs[0].specifier
                or canonicalize_name(request.backend.name) != "uv-build"
            ):
                raise ValueError("BUILD_BACKEND_PIN_MISMATCH")
        metadata = project_metadata(raw, "pyproject.toml")
        if (
            metadata.name != canonicalize_name(request.source.name)
            or metadata.version != request.source.version
            or (
                metadata.requires_python
                and Version(request.target.python_version)
                not in SpecifierSet(metadata.requires_python)
            )
        ):
            raise ValueError("SOURCE_PROJECT_IDENTITY_OR_PYTHON_MISMATCH")
        backend = inspect_wheel(
            Path(request.backend_root), request.backend.filename, expected=request.backend
        )
        if (request.backend_identifier == "uv_build" and backend.requirements) or (
            backend.requires_python
            and Version(request.target.python_version) not in SpecifierSet(backend.requires_python)
        ):
            raise ValueError("BUILD_BACKEND_DEPENDENCIES_UNREVIEWED")
        if not any(
            str(t) in request.target.compatible_tags
            for t in parse_wheel_filename(request.backend.filename)[3]
        ):
            raise ValueError("BUILD_BACKEND_TAG_INCOMPATIBLE")
        plan = self._assemble(request, uuid4())
        self.verify_source(request)
        return plan

    def validate_approval(
        self, plan: SourceBuildPlan, approval: SourceBuildApproval, *, elapsed_seconds: float = 0
    ) -> None:
        plan = SourceBuildPlan.model_validate_json(plan.model_dump_json())
        approval = SourceBuildApproval.model_validate_json(approval.model_dump_json())
        if approval.plan_sha256 != content_hash(
            plan.model_dump(mode="json")
        ) or approval.expires_at <= datetime.now(UTC):
            raise ValueError("SOURCE_BUILD_APPROVAL_MISMATCH_OR_EXPIRED")
        if not 0 <= elapsed_seconds <= plan.request.budget.timeout_seconds:
            raise ValueError("SOURCE_BUILD_BUDGET_EXCEEDED")
        if content_hash(
            self._assemble(plan.request, plan.plan_id).model_dump(mode="json")
        ) != content_hash(plan.model_dump(mode="json")):
            raise ValueError("SOURCE_BUILD_PLAN_TAMPERED")
        self.verify_source(plan.request)

    def verify_result(
        self,
        plan: SourceBuildPlan,
        approval: SourceBuildApproval,
        wheel_root: Path,
        filename: str,
        *,
        elapsed_seconds: float,
    ) -> SourceBuildResult:
        self.validate_approval(plan, approval, elapsed_seconds=elapsed_seconds)
        return self.verify_artifact(plan, wheel_root, filename)

    def verify_artifact(
        self, plan: SourceBuildPlan, wheel_root: Path, filename: str
    ) -> SourceBuildResult:
        """Read-only payload validation; does not grant build or installation authority."""
        plan = SourceBuildPlan.model_validate_json(plan.model_dump_json())
        self.verify_source(plan.request)
        no_symlink_ancestors(wheel_root.absolute())
        if not wheel_root.absolute().is_relative_to(Path(plan.request.output_root)):
            raise ValueError("BUILT_WHEEL_OUTSIDE_MANAGED_ROOT")
        wheel = inspect_wheel(wheel_root, filename, max_bytes=plan.request.budget.output_bytes)
        if (
            wheel.artifact.name != canonicalize_name(plan.request.source.name)
            or wheel.artifact.version != plan.request.source.version
        ):
            raise ValueError("BUILT_WHEEL_IDENTITY_MISMATCH")
        # Strict generated artifacts require WHEEL, even though historical inspection allows its absence.
        inspect_wheel(wheel_root, filename, expected=wheel.artifact)
        if not any(
            str(t) in plan.request.target.compatible_tags for t in parse_wheel_filename(filename)[3]
        ):
            raise ValueError("BUILT_WHEEL_TARGET_TAG_MISMATCH")
        from adaptive_agent_harness.data.local import regular_file

        with (
            regular_file(wheel_root.absolute(), filename) as stream,
            zipfile.ZipFile(stream) as archive,
        ):
            payload = {
                n for n in archive.namelist() if not n.endswith("/") and ".dist-info/" not in n
            }
            if payload != set(plan.expected_payload):
                raise ValueError("BUILT_WHEEL_INVENTORY_MISMATCH")
            for n, expected in plan.expected_payload.items():
                entry = archive.getinfo(n)
                if (
                    entry.file_size > plan.request.budget.max_source_bytes
                    or hashlib.sha256(archive.read(entry)).hexdigest() != expected
                ):
                    raise ValueError("BUILT_WHEEL_SOURCE_MISMATCH")
            allowed = {"METADATA", "WHEEL", "RECORD", "entry_points.txt"}
            for n in archive.namelist():
                if (
                    ".dist-info/" in n
                    and not n.endswith("/")
                    and n.split(".dist-info/", 1)[1] not in allowed
                ):
                    raise ValueError("UNREVIEWED_GENERATED_WHEEL_FILE")
            entry_points = [
                n for n in archive.namelist() if n.endswith(".dist-info/entry_points.txt")
            ]
            raw, _ = read_regular(Path(plan.request.source.root), "pyproject.toml", 2 * 1024**2)
            project = tomllib.loads(raw.decode())["project"]
            expected_entries = dict(project.get("entry-points", {}))
            for source, group in (("scripts", "console_scripts"), ("gui-scripts", "gui_scripts")):
                if project.get(source):
                    expected_entries[group] = project[source]
            actual_entries = configparser.ConfigParser(interpolation=None)
            actual_entries.optionxform = str
            if entry_points:
                if archive.getinfo(entry_points[0]).file_size > 65536:
                    raise ValueError("BUILT_WHEEL_ENTRY_POINTS_SIZE_LIMIT")
                actual_entries.read_string(archive.read(entry_points[0]).decode())
            if {s: dict(actual_entries[s]) for s in actual_entries.sections()} != expected_entries:
                raise ValueError("BUILT_WHEEL_ENTRY_POINTS_MISMATCH")
            expected_metadata = project_metadata(raw, "pyproject.toml")
            expected_fields = {
                "Requires-Dist": sorted(map(str, map(Requirement, expected_metadata.requirements))),
                "Requires-Python": expected_metadata.requires_python,
                "Provides-Extra": sorted(set(expected_metadata.provides_extras)),
            }
            actual_fields = {
                "Requires-Dist": sorted(map(str, map(Requirement, wheel.requirements))),
                "Requires-Python": wheel.requires_python,
                "Provides-Extra": sorted(set(wheel.provides_extras)),
            }
            checks = {k: actual_fields[k] == v for k, v in expected_fields.items()}
            checks["Requires-Python"] = python_constraint_equal(
                wheel.requires_python, expected_metadata.requires_python
            )
            if not all(checks.values()):
                raise WheelMetadataMismatch(expected_fields, actual_fields, checks)
        if plan.request.backend_identifier == "hatchling.build":
            from .build_backends import verified_members

            verified_members(wheel_root, wheel.artifact, limit=plan.request.budget.output_bytes)
        self.verify_source(plan.request)
        if _hash(wheel_root / filename) != wheel.artifact.sha256:
            raise ValueError("BUILT_WHEEL_CHANGED_DURING_VALIDATION")
        return SourceBuildResult(
            plan_sha256=content_hash(plan.model_dump(mode="json")),
            state="VERIFIED_ARTIFACT",
            artifact=wheel.artifact,
            original_integrity_verified=True,
        )

    def record_failure(
        self, plan: SourceBuildPlan, directory: Path, code: str
    ) -> SourceBuildResult:
        if code not in (
            "BUILD_FAILED",
            "BUILD_TIMEOUT",
            "BUILD_RESOURCE_LIMIT",
            "BUILD_INTERRUPTED",
        ):
            raise ValueError("UNREVIEWED_BUILD_ERROR_CODE")
        no_symlink_ancestors(directory.absolute())
        if not directory.absolute().is_relative_to(Path(plan.request.output_root)):
            raise ValueError("BUILD_RECORD_OUTSIDE_MANAGED_ROOT")
        root = Path(plan.request.output_root)
        no_symlink_ancestors(root)
        if root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077:
            raise ValueError("PRIVATE_BUILD_ROOT_REQUIRED")
        if root.is_relative_to(Path(plan.request.source.root)) or Path(
            plan.request.source.root
        ).is_relative_to(root):
            raise ValueError("BUILD_OUTPUT_OVERLAPS_INPUT")
        unchanged = True
        try:
            self.verify_source(plan.request)
        except (ValueError, OSError):
            unchanged = False
        result = SourceBuildResult(
            plan_sha256=content_hash(plan.model_dump(mode="json")),
            state="UNKNOWN" if not unchanged or code == "BUILD_INTERRUPTED" else "FAILED",
            error_code=code,
            original_integrity_verified=unchanged,
        )
        exclusive_json(
            directory / ("failed-build-" + str(uuid4()) + ".json"), result.model_dump(mode="json")
        )
        return result


def installation_readiness(
    spec: EnvironmentSpecification,
    wheel_roots: dict[str, Path],
    *,
    required_versions: dict[str, str],
    source_plans: tuple[SourceBuildPlan, ...] | None = None,
    source_results: tuple[SourceBuildResult, ...] = (),
    native_compatibility: Fact[bool] | None = None,
    managed_root: Path,
) -> InstallationReadiness:
    """Static, read-only gate. READY is preparation only, never install/runtime success."""
    spec = EnvironmentSpecification.model_validate_json(spec.model_dump_json())
    native_compatibility = Fact[bool].model_validate_json(
        (native_compatibility or Fact()).model_dump_json()
    )
    source_results = tuple(
        SourceBuildResult.model_validate_json(r.model_dump_json()) for r in source_results
    )
    if source_plans is not None:
        source_plans = tuple(
            SourceBuildPlan.model_validate_json(p.model_dump_json()) for p in source_plans
        )
    blockers, unknowns, inspected = [], [], []
    if spec.dependencies.missing:
        blockers.append("DEPENDENCY_WHEELS_MISSING")
    if spec.dependencies.unknowns:
        unknowns.append("DEPENDENCY_DECLARATIONS_UNKNOWN")
    versions = {canonicalize_name(w.name): w.version for w in spec.dependencies.wheels}
    if not required_versions:
        unknowns.append("REQUIRED_DISTRIBUTIONS_UNKNOWN")
    if versions != {canonicalize_name(n): v for n, v in required_versions.items()}:
        blockers.append("REQUIRED_DISTRIBUTIONS_NOT_COMPLETE")
    if sum(w.size_bytes for w in spec.dependencies.wheels) > spec.max_total_wheel_bytes:
        blockers.append("WHEEL_TOTAL_SIZE_LIMIT")
    for wheel in spec.dependencies.wheels:
        root = wheel_roots.get(wheel.filename)
        if root is None:
            blockers.append("WHEEL_NOT_AVAILABLE:" + wheel.name)
            continue
        try:
            item = inspect_wheel(
                root,
                wheel.filename,
                expected=wheel,
                max_bytes=spec.max_wheel_bytes,
                pth_approvals=spec.pth_exceptions,
                startup_validations=spec.pth_startup_validations,
                runtime_sha256=_runtime_hash(spec),
                credential_reviews=spec.credential_reviews,
                credential_approvals=spec.credential_approvals,
            )
            if not any(
                str(t) in spec.compatible_tags for t in parse_wheel_filename(wheel.filename)[3]
            ):
                raise ValueError("WHEEL_TARGET_TAG_MISMATCH")
            if item.requires_python and Version(spec.python_version) not in SpecifierSet(
                item.requires_python
            ):
                raise ValueError("WHEEL_PYTHON_INCOMPATIBLE")
            inspected.append(item)
        except (ValueError, OSError, zipfile.BadZipFile):
            blockers.append("WHEEL_OR_STARTUP_POLICY_REJECTED:" + wheel.name)
    env = default_environment() | {
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_machine": "x86_64",
        "python_version": "3.12",
        "python_full_version": spec.python_version,
    }
    for wheel in inspected:
        extras = ("", *spec.dependencies.selected_extras.get(wheel.artifact.name, ()))
        for text in wheel.requirements:
            req = Requirement(text)
            if req.marker and not any(req.marker.evaluate(env | {"extra": e}) for e in extras):
                continue
            n = canonicalize_name(req.name)
            if (
                req.url
                or n not in versions
                or Version(versions[n]) not in req.specifier
                or not set(req.extras).issubset(spec.dependencies.selected_extras.get(n, ()))
            ):
                blockers.append("ACTUAL_METADATA_DEPENDENCY_UNSATISFIED:" + wheel.artifact.name)
    if source_plans is None:
        unknowns.append("SOURCE_BUILD_REQUIREMENTS_NOT_DECLARED")
    else:
        for plan in source_plans:
            matching = [
                r
                for r in source_results
                if r.plan_sha256 == content_hash(plan.model_dump(mode="json"))
            ]
            if len(matching) != 1 or matching[0].state != "VERIFIED_ARTIFACT":
                blockers.append("SOURCE_WHEEL_NOT_VERIFIED:" + plan.request.source.name)
            elif not matching[0].artifact or not any(
                content_hash(w.model_dump(mode="json"))
                == content_hash(matching[0].artifact.model_dump(mode="json"))
                for w in spec.dependencies.wheels
            ):
                blockers.append("SOURCE_WHEEL_NOT_BOUND_TO_ENVIRONMENT")
            else:
                try:
                    artifact = matching[0].artifact
                    root = wheel_roots.get(artifact.filename)
                    if root is None:
                        raise ValueError("BUILT_WHEEL_UNAVAILABLE")
                    observed = SourceWheelBuilder().verify_artifact(plan, root, artifact.filename)
                    if observed.artifact.sha256 != artifact.sha256:
                        raise ValueError("BUILT_WHEEL_CHANGED")
                except (ValueError, OSError):
                    blockers.append("SOURCE_OR_BUILT_WHEEL_CHANGED_AFTER_BUILD")
    if native_compatibility.value is False:
        blockers.append("NATIVE_COMPATIBILITY_FAILED")
    elif (
        native_compatibility.value is not True
        or native_compatibility.evidence != EvidenceKind.MEASURED
    ):
        unknowns.append("NATIVE_ABI_COMPATIBILITY_NOT_VERIFIED")
    try:
        managed_root = managed_root.absolute()
        no_symlink_ancestors(managed_root)
        info = managed_root.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            blockers.append("PRIVATE_MANAGED_ROOT_REQUIRED")
        for path in (spec.source_root, spec.model_root, spec.interpreter, spec.installer):
            if path and (
                managed_root.is_relative_to(Path(path)) or Path(path).is_relative_to(managed_root)
            ):
                blockers.append("MANAGED_ROOT_OVERLAPS_PROTECTED_INPUT")
        for path, expected in (
            (spec.interpreter, spec.interpreter_sha256),
            (spec.installer, spec.installer_sha256),
        ):
            if _hash(Path(path)) != expected:
                blockers.append("INSTALL_TOOL_HASH_MISMATCH")
        EnvironmentBuilder(managed_root)._verify_inputs(spec)
    except (ValueError, OSError):
        blockers.append("INSTALL_PATH_UNSAFE_OR_UNAVAILABLE")
    return InstallationReadiness(
        state="BLOCKED" if blockers else "UNKNOWN" if unknowns else "READY",
        specification_sha256=content_hash(spec.model_dump(mode="json")),
        verified_wheels=len(inspected),
        blockers=tuple(sorted(set(blockers))),
        unknowns=tuple(sorted(set(unknowns))),
    )
