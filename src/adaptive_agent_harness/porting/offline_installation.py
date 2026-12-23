"""One-shot offline installer. Historical plans and originals remain immutable.

Only a receipt/inventory survives: tmpfs environments are never promoted or deployed.
A caller must provide an explicit, exact, unexpired approval through the trusted
operator boundary. These contracts do not authenticate actors themselves.
"""

import hashlib
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.installation import OfflineInstallationPlan
from adaptive_agent_harness.contracts.offline_execution import (
    OfflineInstallationApproval,
    OfflineInstallationResult,
    SecureOfflineInstallationPlan,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.runtime import installation_driver
from adaptive_agent_harness.runtime.build_sandbox import DRIVER, create_staging_directory
from adaptive_agent_harness.runtime.docker import RuntimeFailure
from adaptive_agent_harness.runtime.installation_sandbox import (
    DockerOfflineInstallationSandbox,
    installation_mounts,
)

from .installation_layout import derive_layouts, layout_hash, validate_batches
from .provisioning import EnvironmentBuilder, exclusive_json, file_hash

# uv's generated startup code is NOT allowed to execute, even inside a fixture.
UV_HOOK_SHA256 = hashlib.sha256(b"import _virtualenv").hexdigest()
INFRASTRUCTURE_BLOCKERS = {
    "INSTALLATION_SANDBOX_ADAPTER_NOT_IMPLEMENTED",
    "PERSISTENT_OUTPUT_UID_AND_CLEANUP_NOT_VERIFIED",
    "OUTPUT_DISK_QUOTA_NOT_VERIFIED",
    "UV_GENERATED_STARTUP_FILES_NOT_REVIEWED",
    "INSTALL_EXECUTION_APPROVAL_REQUIRED",
    "STARTUP_DIAGNOSTIC_NOT_BOUND",  # No .pth is processed by this executor.
}


def executor_hash():
    digest = hashlib.sha256()
    paths = [
        Path(__file__),
        Path(__file__).with_name("provisioning.py"),
        Path(__file__).with_name("dependencies.py"),
        Path(__file__).with_name("installation_layout.py"),
        Path(installation_driver.__file__).with_name("installation_files.py"),
        Path(__file__).with_name("wheel_policy.py"),
        Path(__file__).with_name("cli_installation_checks.py"),
        Path(installation_driver.__file__),
        Path(installation_driver.__file__).with_name("installation_sandbox.py"),
        Path(installation_driver.__file__).with_name("build_sandbox.py"),
        Path(installation_driver.__file__).with_name("docker.py"),
    ]
    paths += list(sorted((Path(__file__).parent.parent / "contracts").glob("*.py")))
    for p in paths:
        digest.update(p.name.encode() + b"\0" + p.read_bytes())
    return digest.hexdigest()


def _read_json(path, expected, limit=2 * 1024**2):
    path = Path(path)
    raw, _ = read_regular(path.parent, path.name, limit)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("INSTALL_MANIFEST_CHANGED")
    return json.loads(raw)


def _private_copy(source, target, digest, *, executable=False):
    raw, _ = read_regular(Path(source).parent, Path(source).name, 256 * 1024**2)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("INSTALL_INPUT_CHANGED")
    # All ancestors below candidate are created descriptor-safely and guest searchable.
    root = next(p for p in target.parents if p.name.startswith("candidate-"))
    create_staging_directory(root, target.parent.relative_to(root))
    with target.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o555 if executable else 0o444)
        stream.write(raw)


class SecureOfflineInstallationExecutor:
    def __init__(self, runtime=None):
        self.runtime = runtime or DockerOfflineInstallationSandbox()

    def prepare(
        self,
        installation: OfflineInstallationPlan,
        *,
        output_bytes=64 * 1024**2,
        verify_disk_exhaustion=False,
        wheel_roots=None,
        batches=(),
        cli_validation=False,
    ) -> SecureOfflineInstallationPlan:
        p = OfflineInstallationPlan.model_validate_json(installation.model_dump_json())
        layouts = derive_layouts(p.specification, wheel_roots) if wheel_roots is not None else ()
        if batches:
            validate_batches(p, layouts, batches)
        if cli_validation:
            from .cli_installation_checks import validate_product_install_scope

            validate_product_install_scope(p)
        blockers = set(p.readiness.blockers) - INFRASTRUCTURE_BLOCKERS
        if p.require_distinct_user_namespace:
            blockers.add("DISTINCT_USER_NAMESPACE_NOT_VERIFIED")
        if p.dependency_status != "SATISFIABLE":
            blockers.add("DEPENDENCIES_NOT_SATISFIABLE")
        # Resource-consuming large environments need an appropriately approved backend.
        if p.declared_unpacked_bytes + 4 * 1024**2 > output_bytes:
            blockers.add("TMPFS_INSTALL_CAPACITY_INSUFFICIENT")
        # This executor never processes package .pth, even if a separate historical
        # diagnostic exists. No diagnostic grants installation/startup authority.
        if p.specification.pth_exceptions:
            blockers.add("PACKAGE_PTH_NOT_SUPPORTED_BY_THIS_EXECUTOR")
        return SecureOfflineInstallationPlan(
            installation=p,
            cli_validation=cli_validation,
            layouts=layouts,
            batches=batches,
            executor_sha256=executor_hash(),
            output_bytes=output_bytes,
            mounts=installation_mounts(p, batches),
            environment=p.environment
            | {
                "LC_ALL": "C",
                "UV_CONCURRENT_INSTALLS": "1",
                "UV_CONCURRENT_BUILDS": "1",
                "UV_CONCURRENT_DOWNLOADS": "1",
                "RAYON_NUM_THREADS": "1",
            },
            uv_hook_sha256=UV_HOOK_SHA256,
            verify_disk_exhaustion=verify_disk_exhaustion,
            blockers=tuple(sorted(blockers)),
        )

    def _verify(self, p, wheel_roots):
        # Reuse the full source/model/metadata/marker/extra/policy/ABI validator.
        verified = EnvironmentBuilder(Path(p.managed_root)).prepare_offline_installation(
            p.specification,
            wheel_roots,
            sandbox=p.sandbox,
            runtime_manifest=Path(p.runtime_manifest),
            libraries_manifest=Path(p.libraries_manifest),
            require_distinct_user_namespace=p.require_distinct_user_namespace,
            startup_diagnostic=p.startup_diagnostic,
            disk_budget_bytes=p.disk_budget_bytes,
            _revalidating=True,
            installer_resource_limits=p.installer_resource_limits,
        )
        if (
            verified.runtime_manifest_sha256 != p.runtime_manifest_sha256
            or verified.libraries_manifest_sha256 != p.libraries_manifest_sha256
            or verified.dependency_status != p.dependency_status
            or verified.declared_unpacked_bytes != p.declared_unpacked_bytes
            or verified.archive_verified_wheels != p.archive_verified_wheels
            or verified.readiness.verified_wheels != len(p.specification.dependencies.wheels)
            or set(verified.readiness.blockers) - INFRASTRUCTURE_BLOCKERS
        ):
            raise ValueError("INSTALL_INPUT_OR_POLICY_CHANGED")
        return verified

    def execute(
        self,
        plan: SecureOfflineInstallationPlan,
        approval: OfflineInstallationApproval,
        *,
        wheel_roots: dict[str, Path],
    ) -> OfflineInstallationResult:
        plan = SecureOfflineInstallationPlan.model_validate_json(plan.model_dump_json())
        if approval is None:
            raise ValueError("INSTALL_APPROVAL_REQUIRED")
        approval = OfflineInstallationApproval.model_validate_json(approval.model_dump_json())
        digest = content_hash(plan.model_dump(mode="json"))
        p = plan.installation
        if (
            approval.decision != "APPROVE"
            or approval.expires_at <= datetime.now(UTC)
            or approval.plan_sha256 != digest
            or plan.executor_sha256 != executor_hash()
        ):
            raise ValueError("INSTALL_APPROVAL_MISMATCH_OR_EXPIRED")
        if [(m.source, m.destination, m.readonly) for m in plan.mounts] != [
            (m.source, m.destination, m.readonly) for m in installation_mounts(p, plan.batches)
        ] or plan.uv_hook_sha256 != UV_HOOK_SHA256:
            raise ValueError("INSTALL_EXECUTION_CONTRACT_CHANGED")
        if (
            plan.blockers
            or self.prepare(
                p,
                output_bytes=plan.output_bytes,
                wheel_roots=wheel_roots,
                batches=plan.batches,
                cli_validation=plan.cli_validation,
            ).blockers
        ):
            raise ValueError("INSTALLATION_BLOCKED")
        self._verify(p, wheel_roots)
        if plan.layouts and layout_hash(
            derive_layouts(p.specification, wheel_roots)
        ) != layout_hash(plan.layouts):
            raise ValueError("INSTALL_LAYOUT_CHANGED")
        builder = EnvironmentBuilder(Path(p.managed_root))
        builder._check_root()
        root = builder.root
        candidate = Path(p.candidate_root)
        if candidate.parent != root or candidate.name != "candidate-" + str(
            p.specification.environment_id
        ):
            raise ValueError("INSTALL_CANDIDATE_PATH_MISMATCH")
        no_symlink_ancestors(candidate)
        start = datetime.now(UTC)
        attempt = uuid4()
        ledger = root / ("installation-" + str(p.specification.environment_id))
        # Atomic exclusive start persists across crashes; never infer success or retry.
        exclusive_json(
            ledger.with_suffix(".started.json"),
            {
                "attempt_id": str(attempt),
                "approval_id": str(approval.approval_id),
                "plan_sha256": digest,
                "started_at": start.isoformat(),
                "state": "UNKNOWN",
            },
        )
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        report = {}
        state, error, clean, removed, integrity = "FAILED", None, True, False, False
        identity = None
        try:
            candidate.mkdir(mode=0o700)
            info = candidate.stat()
            identity = (info.st_dev, info.st_ino)
            self._stage(plan, wheel_roots)
            # Source policies and expiry are checked again immediately before execution.
            self._verify(p, wheel_roots)
            if approval.expires_at <= datetime.now(UTC) or executor_hash() != plan.executor_sha256:
                raise ValueError("INSTALL_APPROVAL_EXPIRED_OR_IMPLEMENTATION_CHANGED")
            clean = False
            report = self.runtime.run(candidate, plan)
            clean = report.get("cleanup_verified") is True
            passed = (
                report.get("host_policy_verified") is True
                and report.get("probe_passed") is True
                and report.get("installation_passed") is True
                and (not plan.cli_validation or report.get("cli_validation_passed") is True)
                and report.get("container_exit_code") == 0
                and not report.get("timeout")
                and not report.get("oom_killed")
                and clean
            )
            state = "VALIDATED_EPHEMERAL" if passed else "FAILED"
            error = None if passed else report.get("error_code", "INSTALLATION_NOT_VERIFIED")
        except Exception as exc:
            # Never copy arbitrary exception text or credentials into the result.
            if isinstance(exc, RuntimeFailure):
                error = exc.code
            else:
                error = (
                    str(exc)
                    if isinstance(exc, ValueError) and str(exc).isupper()
                    else "INSTALL_EXECUTION_FAILED"
                )
        finally:
            try:
                self._verify(p, wheel_roots)
                integrity = True
            except Exception:
                state, error = "UNKNOWN", "INPUT_INTEGRITY_NOT_VERIFIED"
            try:
                if clean and identity is not None:
                    no_symlink_ancestors(candidate)
                    info = candidate.stat()
                    if (info.st_dev, info.st_ino) == identity:
                        shutil.rmtree(candidate)
                        removed = not candidate.exists()
            except Exception:
                removed = False
            if not clean or not removed:
                if error:
                    report["executor_failure_code"] = error
                state, error = "UNKNOWN", "INSTALL_CLEANUP_NOT_VERIFIED"
        result = OfflineInstallationResult(
            attempt_id=attempt,
            approval_id=approval.approval_id,
            plan_sha256=digest,
            started_at=start,
            finished_at=datetime.now(UTC),
            state=state,
            error_code=error,
            container_exit_code=report.get("container_exit_code"),
            timeout=report.get("timeout", False),
            oom_killed=report.get("oom_killed"),
            cleanup_verified=clean,
            staging_removed=removed,
            input_integrity_verified=integrity,
            report=report,
        )
        exclusive_json(ledger.with_suffix(".result.json"), result.model_dump(mode="json"))
        return result

    def _stage(self, plan, wheel_roots):
        p, s = plan.installation, plan.installation.specification
        root = Path(p.candidate_root)
        readonly = root / "readonly"
        for name in ("source", "backend", "driver", "readonly"):
            create_staging_directory(root, Path(name))
        runtime = _read_json(p.runtime_manifest, p.runtime_manifest_sha256)
        libraries = _read_json(p.libraries_manifest, p.libraries_manifest_sha256)
        hashes = {}
        for relative, item in runtime["files"].items():
            if "site-packages" in Path(relative).parts and Path(relative).name != "README.txt":
                raise ValueError("BASE_RUNTIME_SITE_PACKAGES_FORBIDDEN")
            _private_copy(
                item["source"],
                readonly / "runtime" / relative,
                item["sha256"],
                executable=relative == str(Path(s.interpreter).relative_to(runtime["base_prefix"])),
            )
            hashes[str(Path(runtime["base_prefix"]) / relative)] = item["sha256"]
        for name, item in libraries.items():
            if Path(name).name != name:
                raise ValueError("LIBRARY_MANIFEST_ESCAPE")
            _private_copy(
                item["source"], readonly / "libraries" / name, item["sha256"], executable=True
            )
            hashes["/runtime-libs/" + name] = item["sha256"]
        _private_copy(s.installer, readonly / "uv", s.installer_sha256, executable=True)
        hashes[s.installer] = s.installer_sha256
        create_staging_directory(root, Path("readonly/wheels"))
        layouts = derive_layouts(s, wheel_roots)
        if plan.layouts and layout_hash(layouts) != layout_hash(plan.layouts):
            raise ValueError("INSTALL_LAYOUT_CHANGED")
        if plan.batches:
            validate_batches(p, layouts, plan.batches)
        for layout in layouts:
            if any(f.member.lower().endswith(".pth") for f in layout.files):
                raise ValueError("UNSUPPORTED_WHEEL_INSTALL_LAYOUT_OR_PTH")
        for wheel in s.dependencies.wheels:
            path = readonly / "wheels" / wheel.filename
            _private_copy(wheel_roots[wheel.filename] / wheel.filename, path, wheel.sha256)
            hashes[str(path)] = wheel.sha256
        for batch in plan.batches:
            path = readonly / f"batch-{batch.index}.lock"
            path.write_text(batch.requirements_lock)
            path.chmod(0o444)
            hashes[str(path)] = file_hash(path)
        lock = readonly / "requirements.lock"
        lock.write_text(p.requirements_lock)
        lock.chmod(0o444)
        hashes[str(lock)] = file_hash(lock)
        output = str(root / "output")
        params = dict(
            cli_validation=plan.cli_validation,
            output=output,
            output_bytes=plan.output_bytes,
            interpreter=s.interpreter,
            runtime_prefix=runtime["base_prefix"],
            input_hashes=hashes,
            environment=plan.environment,
            commands=[list(c.argv) for c in p.commands],
            require_distinct_user_namespace=p.require_distinct_user_namespace,
            protected_paths=tuple(x for x in (s.source_root, s.model_root) if x),
            wheelhouse=str(readonly / "wheels"),
            host_user_namespace=os.readlink("/proc/self/ns/user"),
            host_namespaces={
                n: os.readlink("/proc/self/ns/" + n)
                for n in ("user", "pid", "net", "mnt", "ipc", "uts")
            },
            layouts=[layout.model_dump(mode="json") for layout in layouts],
            batches=[
                dict(index=b.index, names=list(b.names), argv=list(b.argv)) for b in plan.batches
            ],
            verify_disk_exhaustion=plan.verify_disk_exhaustion,
            uv_hook_sha256=plan.uv_hook_sha256,
        )
        (root / "backend/config.json").write_text(json.dumps(params))
        helper = Path(installation_driver.__file__).with_name("installation_files.py")
        (root / "driver/files.py").write_bytes(helper.read_bytes())
        params["input_hashes"]["/driver/files.py"] = file_hash(helper)
        cli_helper = Path(__file__).with_name("cli_installation_checks.py")
        (root / "driver/cli_checks.py").write_bytes(cli_helper.read_bytes())
        params["input_hashes"]["/driver/cli_checks.py"] = file_hash(cli_helper)
        (root / "backend/config.json").write_text(json.dumps(params))
        (root / "driver/install.py").write_bytes(Path(installation_driver.__file__).read_bytes())
        prelude = (
            DRIVER.split("if mode == 'build':")[0]
            .replace("/output", output)
            .replace("/driver/runner.py", "/driver/install.py")
        )
        (root / "driver/probe.py").write_text(prelude)
        for path in (
            root / "backend/config.json",
            root / "driver/install.py",
            root / "driver/files.py",
            root / "driver/cli_checks.py",
            root / "driver/probe.py",
        ):
            path.chmod(0o444)
