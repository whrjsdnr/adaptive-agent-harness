"""Single-use approved source execution; the original snapshot is never executed on host."""

import base64
import hashlib
import os
import shutil
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.harness import (
    reject_credentials,
    reject_packaging_content,
    relative_source_path,
)
from adaptive_agent_harness.contracts.secure_build import (
    BuildSandbox,
    PthTrialApproval,
    PthTrialPlan,
    SecureBuildResult,
    SecureSourceBuildPlan,
)
from adaptive_agent_harness.contracts.wheel_build import (
    SourceBuildApproval,
    SourceBuildPlan,
    SourceBuildResult,
)
from adaptive_agent_harness.contracts.wheel_policy import PthExceptionApproval, PthStartupValidation
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.runtime.build_sandbox import (
    DockerBuildSandbox,
    create_staging_directory,
    implementation_hash,
)
from adaptive_agent_harness.runtime.docker import RuntimeFailure

from .provisioning import exclusive_json
from .wheel_build import SourceWheelBuilder


def execution_implementation_hash() -> str:
    package = Path(__file__).parent.parent
    modules = (
        "porting/secure_build.py",
        "porting/wheel_build.py",
        "porting/build_backends.py",
        "porting/trusted_product.py",
        "porting/dependencies.py",
        "porting/wheel_policy.py",
        "contracts/secure_build.py",
        "contracts/wheel_build.py",
        "contracts/wheel_policy.py",
        "contracts/environment.py",
        "contracts/harness.py",
        "contracts/base.py",
        "data/local.py",
        "harness/_utils.py",
    )
    return content_hash(
        {
            "runtime": implementation_hash(),
            "modules": {p: hashlib.sha256((package / p).read_bytes()).hexdigest() for p in modules},
        }
    )


def _clean_log(value: str, limit: int) -> str:
    value = value[:limit]
    try:
        reject_credentials(value)
    except ValueError:
        return "[SENSITIVE_BUILD_OUTPUT_WITHHELD]"
    return value


class SecureSourceBuildExecutor:
    def __init__(self, *, runtime: DockerBuildSandbox | None = None):
        self.runtime = runtime or DockerBuildSandbox()
        self.builder = SourceWheelBuilder()

    def prepare(self, build: SourceBuildPlan, sandbox: BuildSandbox) -> SecureSourceBuildPlan:
        build = SourceBuildPlan.model_validate_json(build.model_dump_json())
        sandbox = BuildSandbox.model_validate_json(sandbox.model_dump_json())
        if (
            build.request.target.sys_platform != "linux"
            or build.request.target.architecture != "x86_64"
        ):
            raise ValueError("SECURE_BUILD_TARGET_UNSUPPORTED")
        # Reuse all source/backend/tool checks; do not execute legacy uv/pip commands.
        self.builder.plan(build.request)
        if content_hash(
            self.builder._assemble(build.request, build.plan_id).model_dump(mode="json")
        ) != content_hash(build.model_dump(mode="json")):
            raise ValueError("SOURCE_BUILD_PLAN_TAMPERED")
        budget = build.request.budget
        if (
            sandbox.timeout_seconds > budget.timeout_seconds
            or sandbox.pids > budget.max_processes
            or sandbox.output_bytes > budget.output_bytes
            or sandbox.cpu_seconds > budget.cpu_seconds
            or sandbox.address_space_bytes > budget.address_space_bytes
        ):
            raise ValueError("SECURE_BUILD_BUDGET_EXCEEDED")
        if build.request.backend_identifier == "hatchling.build":
            from adaptive_agent_harness.runtime.build_sandbox import PEP517_ARGV

            if sandbox.python_version != build.request.target.python_version:
                raise ValueError("HATCHLING_RUNTIME_VERSION_MISMATCH")
            return SecureSourceBuildPlan(
                build=build,
                sandbox=sandbox,
                backend_member="hatchling.build:build_wheel",
                backend_sha256=content_hash(
                    [
                        w.model_dump(mode="json")
                        for w in (build.request.backend, *build.request.backend_dependencies)
                    ]
                ),
                runtime_implementation_sha256=execution_implementation_hash(),
                mode="HATCHLING_PEP517_NO_INSTALL",
                argv=PEP517_ARGV,
            )
        member = "uv_build-" + build.request.backend.version + ".data/scripts/uv-build"
        with regular_file(
            Path(build.request.backend_root), build.request.backend.filename
        ) as stream:
            with zipfile.ZipFile(stream) as archive:
                item = archive.getinfo(member)
                if item.file_size > 32 * 1024**2:
                    raise ValueError("BACKEND_EXECUTABLE_SIZE_LIMIT")
                body = archive.read(item)
        return SecureSourceBuildPlan(
            build=build,
            sandbox=sandbox,
            backend_member=member,
            backend_sha256=hashlib.sha256(body).hexdigest(),
            runtime_implementation_sha256=execution_implementation_hash(),
        )

    def prepare_product(
        self, build: SourceBuildPlan, sandbox: BuildSandbox
    ) -> SecureSourceBuildPlan:
        from .trusted_product import validate_product

        policy_hash = validate_product(build, sandbox)
        return self.prepare(build, sandbox).model_copy(
            update={"product_policy_sha256": policy_hash}
        )

    def _stage(self, plan: SecureSourceBuildPlan, root: Path) -> None:
        source = create_staging_directory(root, Path("source"))
        backend = create_staging_directory(root, Path("backend"))
        for name, expected in plan.build.request.source.files.items():
            data, _ = read_regular(
                Path(plan.build.request.source.root),
                name,
                plan.build.request.budget.max_source_bytes,
            )
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("SOURCE_CHANGED_DURING_STAGING")
            reject_packaging_content(name, data)
            target = source / name
            create_staging_directory(root, target.parent.relative_to(root))
            with target.open("xb") as f:
                f.write(data)
            target.chmod(0o444)
        if plan.build.request.backend_identifier == "hatchling.build":
            import tomllib

            from .build_backends import validate_hatchling

            raw, _ = read_regular(
                Path(plan.build.request.source.root), "pyproject.toml", 2 * 1024**2
            )
            members = validate_hatchling(
                plan.build.request, tomllib.loads(raw.decode())["build-system"]
            )
            for name, data in members.items():
                target = backend / name
                create_staging_directory(root, target.parent.relative_to(root))
                with target.open("xb") as stream:
                    stream.write(data)
                target.chmod(0o444)
            return
        with regular_file(
            Path(plan.build.request.backend_root), plan.build.request.backend.filename
        ) as stream:
            if (
                hashlib.file_digest(stream, "sha256").hexdigest()
                != plan.build.request.backend.sha256
            ):
                raise ValueError("BACKEND_CHANGED_DURING_STAGING")
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                data = archive.read(plan.backend_member)
        if hashlib.sha256(data).hexdigest() != plan.backend_sha256:
            raise ValueError("BACKEND_EXECUTABLE_CHANGED")
        with (backend / "uv-build").open("xb") as f:
            f.write(data)
        (backend / "uv-build").chmod(0o555)

    def execute(
        self, plan: SecureSourceBuildPlan, approval: SourceBuildApproval | None
    ) -> SecureBuildResult:
        if approval is None:
            raise ValueError("SOURCE_BUILD_APPROVAL_REQUIRED")
        plan = SecureSourceBuildPlan.model_validate_json(plan.model_dump_json())
        approval = SourceBuildApproval.model_validate_json(approval.model_dump_json())
        digest = content_hash(plan.model_dump(mode="json"))
        if approval.plan_sha256 != digest or approval.expires_at <= datetime.now(UTC):
            raise ValueError("SECURE_BUILD_APPROVAL_MISMATCH_OR_EXPIRED")
        if plan.product_policy_sha256 is not None:
            from .trusted_product import validate_authority

            validate_authority(plan, approval)
        if os.geteuid() == 0:
            raise ValueError("ROOT_BUILD_FORBIDDEN")
        managed = Path(plan.build.request.output_root)
        no_symlink_ancestors(managed)
        info = managed.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("PRIVATE_BUILD_ROOT_REQUIRED")
        for protected in (
            plan.build.request.source.root,
            plan.build.request.backend_root,
            plan.build.request.interpreter,
            plan.build.request.installer,
        ):
            p = Path(protected)
            if managed.is_relative_to(p) or p.is_relative_to(managed):
                raise ValueError("BUILD_OUTPUT_OVERLAPS_PROTECTED_INPUT")
        # EXCL is a durable one-attempt reservation, including crashes and concurrent requests.
        exclusive_json(
            managed / ("approval-" + str(approval.approval_id) + ".started.json"),
            {
                "plan_sha256": digest,
                "approval_sha256": content_hash(approval.model_dump(mode="json")),
                "state": "STARTED_OR_INTERRUPTED_UNKNOWN",
            },
        )
        attempt = uuid4()
        root = managed / ("secure-" + str(attempt))
        root.mkdir(mode=0o700)
        report = {}
        failure_evidence = None
        validation_body = None
        result = None
        artifact_path = None
        error = None
        original = False
        started = time.monotonic()
        try:
            expected = (self.prepare_product if plan.product_policy_sha256 else self.prepare)(
                plan.build, plan.sandbox
            )
            if content_hash(expected.model_dump(mode="json")) != digest:
                raise ValueError("SECURE_BUILD_PLAN_TAMPERED")
            self._stage(plan, root)
            self.builder.verify_source(plan.build.request)
            remaining = plan.sandbox.timeout_seconds - (time.monotonic() - started)
            if remaining < 1:
                raise TimeoutError("SOURCE_BUILD_TIMEOUT")
            product_scope = (
                {"product_plan": plan, "product_approval": approval}
                if plan.product_policy_sha256
                else {}
            )
            report = self.runtime.run(
                root,
                plan.sandbox.model_copy(update={"timeout_seconds": max(1, int(remaining))}),
                "hatchling"
                if plan.build.request.backend_identifier == "hatchling.build"
                else "build",
                **product_scope,
            )
            if not report.get("cleanup_verified"):
                raise ValueError("SANDBOX_CLEANUP_UNKNOWN")
            if report.get("timeout"):
                raise TimeoutError("SOURCE_BUILD_TIMEOUT")
            if report.get("oom_killed"):
                raise ValueError("SOURCE_BUILD_OOM")
            if not report.get("probe_passed") or not all(report.get("probe", {}).values()):
                raise ValueError("SANDBOX_ENFORCEMENT_NOT_VERIFIED")
            if (
                plan.build.request.backend_identifier == "hatchling.build"
                and report.get("probe", {}).get(
                    "product_user_namespace_policy"
                    if plan.product_policy_sha256
                    else "separate_user_namespace"
                )
                is not True
            ):
                raise ValueError("SANDBOX_ENFORCEMENT_NOT_VERIFIED")
            if report.get("container_exit_code") != 0 or report.get("backend_exit_code") != 0:
                raise ValueError("SOURCE_BACKEND_FAILED")
            if time.monotonic() - started > plan.sandbox.timeout_seconds:
                raise TimeoutError("SOURCE_BUILD_TIMEOUT")
            filename = report.get("filename", "")
            relative_source_path(filename)
            if Path(filename).name != filename or not filename.endswith(".whl"):
                raise ValueError("INVALID_BUILT_WHEEL_NAME")
            raw = report.pop("wheel_base64", "")
            if len(raw) > plan.sandbox.output_bytes * 2:
                raise ValueError("BUILT_WHEEL_OUTPUT_LIMIT")
            body = base64.b64decode(raw, validate=True)
            if not body or len(body) > plan.sandbox.output_bytes:
                raise ValueError("BUILT_WHEEL_OUTPUT_LIMIT")
            wheels = root / "verified"
            wheels.mkdir(mode=0o700)
            with (wheels / filename).open("xb") as f:
                f.write(body)
            validation_body = body
            result = self.builder.verify_artifact(plan.build, wheels, filename)
            artifact_path = str(wheels / filename)
        except (ValueError, OSError, KeyError, zipfile.BadZipFile, RuntimeFailure) as exc:
            if validation_body is not None:
                from adaptive_agent_harness.contracts.secure_build import WheelFailureEvidence

                from .wheel_build import WheelMetadataMismatch

                summary = exc.summary if isinstance(exc, WheelMetadataMismatch) else {}
                failure_evidence = WheelFailureEvidence(
                    wheel_sha256=hashlib.sha256(validation_body).hexdigest(),
                    size_bytes=len(validation_body),
                    validator_sha256=execution_implementation_hash(),
                    **({"stage": "ARTIFACT_VALIDATION"} | summary),
                )
            # Error text may come from an untrusted archive. Store only known safe classes/codes.
            allowed = {
                "SECURE_BUILD_PLAN_TAMPERED",
                "SOURCE_BUILD_OOM",
                "SOURCE_BACKEND_FAILED",
                "SANDBOX_ENFORCEMENT_NOT_VERIFIED",
                "SANDBOX_CLEANUP_UNKNOWN",
                "SOURCE_BUILD_TIMEOUT",
                "BUILT_WHEEL_IDENTITY_MISMATCH",
                "BUILT_WHEEL_TARGET_TAG_MISMATCH",
                "BUILT_WHEEL_INVENTORY_MISMATCH",
                "BUILT_WHEEL_SOURCE_MISMATCH",
                "UNREVIEWED_GENERATED_WHEEL_FILE",
                "BUILT_WHEEL_ENTRY_POINTS_SIZE_LIMIT",
                "BUILT_WHEEL_ENTRY_POINTS_MISMATCH",
                "BUILT_WHEEL_PROJECT_METADATA_MISMATCH",
                "BUILT_WHEEL_CHANGED_DURING_VALIDATION",
                "BUILT_WHEEL_OUTPUT_LIMIT",
                "BACKEND_CHANGED_DURING_STAGING",
                "BACKEND_EXECUTABLE_CHANGED",
                "SOURCE_CHANGED_DURING_STAGING",
                "UNSAFE_STAGING_DIRECTORY",
                "PRIVATE_STAGING_ROOT_REQUIRED",
                "STAGING_PERMISSIONS_NOT_ENFORCED",
                "DOCKER_TOOL_HASH_CHANGED",
                "BUILD_RESOURCES_EXCEED_DAEMON_CAPACITY",
                "CGROUP_ENFORCEMENT_NOT_CONFIRMED",
                "UNTRUSTED_BUILD_IMAGE",
                "UNREVIEWED_IMAGE_ENVIRONMENT",
                "SANDBOX_POLICY_NOT_ENFORCED",
                "DOCKER_UNAVAILABLE",
                "DOCKER_COMMAND_FAILED",
            }
            error = (
                exc.code
                if isinstance(exc, RuntimeFailure) and exc.code in allowed
                else str(exc)
                if str(exc) in allowed
                else type(exc).__name__
            )
        finally:
            try:
                self.builder.plan(plan.build.request)
                original = True
            except (ValueError, OSError):
                error = "ORIGINAL_BUILD_INPUT_CHANGED"
            # Host staging has no guest-created files: guest writes were tmpfs only.
            for name in ("source", "backend", "driver"):
                if (root / name).exists():
                    try:
                        shutil.rmtree(root / name)
                    except OSError:
                        error = "SANDBOX_CLEANUP_UNKNOWN"
        if result is None or error:
            if (root / "verified").exists():
                shutil.rmtree(root / "verified")
            artifact_path = None
            result = SourceBuildResult(
                plan_sha256=content_hash(plan.build.model_dump(mode="json")),
                state="UNKNOWN" if not original or error == "SANDBOX_CLEANUP_UNKNOWN" else "FAILED",
                error_code=error or "BUILD_FAILED",
                original_integrity_verified=original,
            )
        receipt = SecureBuildResult(
            attempt_id=attempt,
            approval_id=approval.approval_id,
            execution_plan_sha256=digest,
            result=result,
            backend_exit_code=report.get("backend_exit_code"),
            container_exit_code=report.get("container_exit_code"),
            timeout=bool(report.get("timeout")) or error == "SOURCE_BUILD_TIMEOUT",
            oom_killed=report.get("oom_killed"),
            cleanup_verified=report.get("cleanup_verified"),
            separate_user_namespace_observed=report.get("separate_user_namespace_observed"),
            probe_checks=report.get("probe", {}),
            artifact_path=artifact_path,
            failure_evidence=failure_evidence,
            stdout=_clean_log(report.get("stdout", ""), plan.sandbox.log_bytes),
            stderr=_clean_log(report.get("stderr", ""), plan.sandbox.log_bytes),
            logs_truncated=bool(report.get("logs_truncated")),
        )
        try:
            exclusive_json(
                managed / ("attempt-" + str(attempt) + ".json"), receipt.model_dump(mode="json")
            )
        except OSError:
            if (root / "verified").exists():
                shutil.rmtree(root / "verified")
            # Durable started marker remains UNKNOWN; never retry automatically.
            raise
        return receipt


def pth_trial_runtime_hash(wheel_sha256: str, sandbox: BuildSandbox) -> str:
    """One-wheel Docker trial scope, deliberately different from a Native environment."""
    return content_hash(
        {
            "sandbox": sandbox.model_dump(mode="json"),
            "wheel_sha256": wheel_sha256,
            "scope": "ONE_WHEEL_DOCKER_SITE_ADDSITEDIR",
        }
    )


class PthStartupValidator:
    """Explicit approved first execution in a probed sandbox; never implicit installation."""

    def __init__(self, *, runtime: DockerBuildSandbox | None = None):
        self.runtime = runtime or DockerBuildSandbox()

    def prepare(
        self,
        wheel_root: Path,
        wheel: WheelArtifact,
        exception: PthExceptionApproval,
        sandbox: BuildSandbox,
        *,
        expected_meta_path_added: tuple[str, ...],
        expected_meta_path_removed: tuple[str, ...] = (),
    ) -> PthTrialPlan:
        from adaptive_agent_harness.contracts.secure_build import PthTrialPlan
        from adaptive_agent_harness.porting.wheel_policy import analyze_wheel_pth

        analyses = analyze_wheel_pth(wheel_root, wheel)
        matches = [
            a
            for a in analyses
            if a.path == exception.path
            and a.sha256 == exception.pth_sha256
            and content_hash(a.model_dump(mode="json")) == exception.analysis_sha256
        ]
        if (
            len(matches) != 1
            or matches[0].unsafe_paths
            or matches[0].syntax_errors
            or exception.decision != "APPROVE"
            or exception.expires_at <= datetime.now(UTC)
            or exception.wheel_sha256 != wheel.sha256
            or exception.distribution != wheel.name
            or exception.version != wheel.version
            or exception.runtime_sha256 != pth_trial_runtime_hash(wheel.sha256, sandbox)
        ):
            raise ValueError("PTH_TRIAL_EXACT_APPROVAL_REQUIRED")
        return PthTrialPlan(
            exception=exception,
            sandbox=sandbox,
            wheel_filename=wheel.filename,
            wheel_size_bytes=wheel.size_bytes,
            expected_meta_path_added=expected_meta_path_added,
            expected_meta_path_removed=expected_meta_path_removed,
            runtime_implementation_sha256=execution_implementation_hash(),
        )

    def execute(
        self,
        plan: PthTrialPlan,
        approval: PthTrialApproval | None,
        *,
        wheel_root: Path,
        output_root: Path,
    ) -> PthStartupValidation:
        from adaptive_agent_harness.contracts.secure_build import PthTrialApproval, PthTrialPlan
        from adaptive_agent_harness.contracts.wheel_policy import PthStartupValidation

        plan = PthTrialPlan.model_validate_json(plan.model_dump_json())
        if approval is None:
            raise ValueError("PTH_TRIAL_APPROVAL_REQUIRED")
        if os.geteuid() == 0:
            raise ValueError("ROOT_TRIAL_FORBIDDEN")
        approval = PthTrialApproval.model_validate_json(approval.model_dump_json())
        digest = content_hash(plan.model_dump(mode="json"))
        if (
            approval.plan_sha256 != digest
            or approval.expires_at <= datetime.now(UTC)
            or plan.exception.expires_at <= datetime.now(UTC)
            or plan.exception.decision != "APPROVE"
            or plan.runtime_implementation_sha256 != execution_implementation_hash()
        ):
            raise ValueError("PTH_TRIAL_APPROVAL_MISMATCH")
        no_symlink_ancestors(output_root.absolute())
        if output_root.stat().st_uid != os.geteuid() or output_root.stat().st_mode & 0o077:
            raise ValueError("PRIVATE_TRIAL_ROOT_REQUIRED")
        if output_root.absolute().is_relative_to(
            wheel_root.absolute()
        ) or wheel_root.absolute().is_relative_to(output_root.absolute()):
            raise ValueError("TRIAL_ROOT_OVERLAPS_WHEEL_INPUT")
        if plan.exception.runtime_sha256 != pth_trial_runtime_hash(
            plan.exception.wheel_sha256, plan.sandbox
        ):
            raise ValueError("PTH_TRIAL_RUNTIME_MISMATCH")
        exclusive_json(
            output_root / ("trial-approval-" + str(approval.approval_id) + ".json"),
            {"state": "STARTED_OR_INTERRUPTED_UNKNOWN", "plan_sha256": digest},
        )
        run_id = uuid4()
        root = output_root / ("trial-" + str(run_id))
        root.mkdir(mode=0o700)
        report = {}
        status = "UNKNOWN"
        try:
            create_staging_directory(root, Path("source"))
            backend = create_staging_directory(root, Path("backend"))
            with regular_file(wheel_root.absolute(), plan.wheel_filename) as stream:
                if stream.seek(0, 2) != plan.wheel_size_bytes:
                    raise ValueError("PTH_TRIAL_WHEEL_SIZE_MISMATCH")
                stream.seek(0)
                if hashlib.file_digest(stream, "sha256").hexdigest() != plan.exception.wheel_sha256:
                    raise ValueError("PTH_TRIAL_WHEEL_CHANGED")
                stream.seek(0)
                with zipfile.ZipFile(stream) as archive:
                    if len(archive.infolist()) > 100000:
                        raise ValueError("PTH_TRIAL_ZIP_LIMIT")
                    total = 0
                    for item in archive.infolist():
                        relative_source_path(item.filename.rstrip("/"))
                        if item.filename.endswith(".py") or item.filename == plan.exception.path:
                            if item.file_size > 16 * 1024**2:
                                raise ValueError("PTH_TRIAL_FILE_LIMIT")
                            body = archive.read(item)
                            total += len(body)
                            if total > plan.sandbox.output_bytes:
                                raise ValueError("PTH_TRIAL_TOTAL_LIMIT")
                            reject_packaging_content(item.filename, body)
                            if (
                                item.filename == plan.exception.path
                                and hashlib.sha256(body).hexdigest() != plan.exception.pth_sha256
                            ):
                                raise ValueError("PTH_TRIAL_CONTENT_CHANGED")
                            if item.filename == plan.exception.path:
                                from .wheel_policy import analyze_pth

                                analysis = analyze_pth(item.filename, body)
                                if (
                                    analysis.unsafe_paths
                                    or analysis.syntax_errors
                                    or content_hash(analysis.model_dump(mode="json"))
                                    != plan.exception.analysis_sha256
                                ):
                                    raise ValueError("PTH_TRIAL_ANALYSIS_CHANGED")
                            target = backend / item.filename
                            create_staging_directory(root, target.parent.relative_to(root))
                            with target.open("xb") as f:
                                f.write(body)
                            target.chmod(0o444)
            if not (backend / plan.exception.path).is_file():
                raise ValueError("PTH_TRIAL_FILE_MISSING")
            report = self.runtime.run(root, plan.sandbox, "trial")
            if (
                report.get("cleanup_verified")
                and report.get("probe_passed")
                and report.get("container_exit_code") == 0
            ):
                status = (
                    "PASS"
                    if (
                        tuple(report.get("meta_path_added", ())) == plan.expected_meta_path_added
                        and tuple(report.get("meta_path_removed", ()))
                        == plan.expected_meta_path_removed
                        and not report.get("stderr")
                    )
                    else "FAIL"
                )
        except (ValueError, OSError, KeyError, RuntimeFailure, zipfile.BadZipFile) as exc:
            report = {"error_type": type(exc).__name__}
        finally:
            try:
                shutil.rmtree(root)
            except OSError:
                status = "UNKNOWN"
        report.pop("wheel_base64", None)
        report["stdout"] = _clean_log(report.get("stdout", ""), plan.sandbox.log_bytes)
        report["stderr"] = _clean_log(report.get("stderr", ""), plan.sandbox.log_bytes)
        report_path = output_root / ("trial-" + str(run_id) + ".report.json")
        exclusive_json(report_path, report)
        result = PthStartupValidation(
            approval_id=plan.exception.approval_id,
            wheel_sha256=plan.exception.wheel_sha256,
            pth_sha256=plan.exception.pth_sha256,
            runtime_sha256=plan.exception.runtime_sha256,
            run_id=run_id,
            report_sha256=content_hash(report),
            evidence_reference=str(report_path),
            status=status,
        )
        exclusive_json(
            output_root / ("trial-" + str(run_id) + ".validation.json"),
            result.model_dump(mode="json"),
        )
        return result
