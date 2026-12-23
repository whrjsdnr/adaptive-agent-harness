"""Docker argv adapter for the scoped PX4 workflow; caller supplies bounded I/O."""

import hashlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4CompilationEvidence,
    PX4InstallationEvidence,
    PX4InstalledImage,
    PX4RetentionPolicy,
    PX4StoppedInstallCheckpoint,
)
from adaptive_agent_harness.contracts.px4_compile import PX4CompilePaths
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.px4_compile_paths import verify_compile_create
from adaptive_agent_harness.runtime.build_cleanup import cleanup_owned_build


def retention_command_cap(label: str, policy: PX4RetentionPolicy) -> float:
    """A new review's exact phase caps; the caller also enforces the total deadline."""
    phase = label.split("-", 1)[1] if label[:4].isdigit() else label
    return float(
        {
            "install-start": policy.budget.install_seconds,
            "compile-start": policy.budget.compile_seconds,
            "image-capture": policy.budget.image_export_seconds,
            "image-inspect": policy.budget.image_validation_seconds,
        }.get(phase, 20)
    )


class PX4CheckpointDocker:
    """No subprocess or implicit authority: commands use an injected approved runner."""

    def __init__(
        self,
        *,
        bindings: PX4BuildBindings,
        base_image: str,
        output: Path,
        argv: dict[str, list[str]],
        package_lock: list[dict[str, object]],
        command: Callable[[str, list[str], float], bytes],
        audit: Callable[[dict[str, object]], None],
        evidence_deadline: float,
        retention_policy: PX4RetentionPolicy | None = None,
        compile_paths: PX4CompilePaths | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        no_symlink_ancestors(output)
        self.evidence_deadline = evidence_deadline
        self.sequence = 0
        self.bindings = bindings
        self.base_image = base_image
        self.output = output
        self.argv = argv
        self.compile_paths = compile_paths
        if compile_paths and (
            compile_paths.run_id != bindings.run_id
            or compile_paths.artifact_root != output
            or set(argv) != {"compile_create"}
        ):
            raise ValueError("PX4_COMPILE_PATH_BINDING_MISMATCH")
        self.package_lock = package_lock
        self.command = command
        self.audit = audit
        self.owned: list[str] = []
        self.base_layers: list[str] = []
        self.retained_image: str | None = None
        if retention_policy and retention_policy.sha256 != bindings.policy_sha256:
            raise ValueError("PX4_RETENTION_POLICY_BINDING_MISMATCH")
        self.retention_policy, self.clock = retention_policy, clock
        self.installation_verified: PX4InstallationEvidence | None = None
        self.install_container_id: str | None = None
        self.last_install_state: dict | None = None
        self.image_capture_started = False
        self.image_sizes: dict = {}
        self.stopped_checkpoint: PX4StoppedInstallCheckpoint | None = None

    @staticmethod
    def _sha(path: Path) -> str:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def _call(self, label: str, argv: list[str], deadline: float) -> bytes:
        self.sequence += 1
        started = self.clock()
        try:
            raw = self.command(f"{self.sequence:04d}-{label}", argv, deadline)
        except Exception as error:
            try:
                self.audit(
                    {
                        "kind": "COMMAND_TIMING",
                        "label": label,
                        "start_monotonic": started,
                        "elapsed_seconds": max(0, self.clock() - started),
                        "status": "FAILED",
                        "error": type(error).__name__,
                        "reason": str(error),
                    }
                )
            except Exception:
                pass  # Secondary audit failure cannot replace the first command error.
            raise
        self.audit(
            {
                "kind": "COMMAND_TIMING",
                "label": label,
                "start_monotonic": started,
                "elapsed_seconds": max(0, self.clock() - started),
                "status": "COMPLETED",
            }
        )
        return raw

    @property
    def _docker(self) -> list[str]:
        return ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]

    def _name(self, phase: str) -> str:
        return f"aah-px4-{phase}-{self.bindings.run_id}"

    def _inspect(self, phase: str, deadline: float) -> dict:
        name = self._name(phase)
        row = json.loads(
            self._call(phase + "-inspect", self._docker + ["inspect", name], deadline)
        )[0]
        if row["Name"] != "/" + name or row["Config"]["Labels"].get(
            "org.adaptive-harness.phase13-build"
        ) != str(self.bindings.run_id):
            raise ValueError("PX4_CONTAINER_OWNERSHIP_MISMATCH")
        return row

    def _collect(self, phase: str, deadline: float) -> dict:
        """Collection also runs after nonzero exit, before raising the first error."""
        directory = self.output / phase
        directory.mkdir(mode=0o700, exist_ok=True)
        container_path = "/opt/aah-build/" + (
            "evidence" if phase == "install" else "build-evidence"
        )
        self._call(
            phase + "-evidence",
            self._docker
            + ["cp", self._name(phase) + ":" + container_path, str(directory / "evidence")],
            deadline,
        )
        evidence = directory / "evidence"
        total = 0
        for path in evidence.rglob("*"):
            if path.is_symlink():
                raise ValueError("PX4_EVIDENCE_SYMLINK")
            if path.is_file():
                total += path.stat().st_size
                if path.stat().st_nlink != 1 or path.stat().st_size > 16 * 1024**2:
                    raise ValueError("PX4_EVIDENCE_FILE_LIMIT")
        if total > 64 * 1024**2:
            raise ValueError("PX4_EVIDENCE_TOTAL_LIMIT")
        if not (evidence / "guest-receipt.json").is_file():
            # A hard termination may prevent Python atexit; try fixed raw evidence paths.
            for source, filename in (
                ("/var/lib/dpkg/status", "raw-dpkg-status"),
                ("/var/log/dpkg.log", "raw-dpkg.log"),
                ("/opt/aah-build/apt-state/log/term.log", "raw-apt-term.log"),
            ):
                try:
                    self._call(
                        phase + "-raw-evidence",
                        self._docker
                        + ["cp", self._name(phase) + ":" + source, str(directory / filename)],
                        deadline,
                    )
                except Exception as error:
                    self.audit(
                        {"kind": "RAW_EVIDENCE_UNAVAILABLE", "path": source, "reason": str(error)}
                    )
            raise ValueError("PX4_GUEST_RECEIPT_MISSING")
        guest = json.loads((evidence / "guest-receipt.json").read_text())
        for name, record in guest["files"].items():
            if name != Path(name).name or self._sha(evidence / name) != record["sha256"]:
                raise ValueError("PX4_EVIDENCE_HASH_MISMATCH")
        if guest["evidence_errors"]:
            raise ValueError("PX4_GUEST_EVIDENCE_INCOMPLETE")
        self.audit({"kind": "EVIDENCE_EXPORTED", "phase": phase, "guest": guest})
        return guest

    def _run(self, phase: str, image_id: str, deadline: float) -> dict:
        name = self._name(phase)
        create = [
            part.replace("@INSTALL_IMAGE_ID@", image_id) for part in self.argv[phase + "_create"]
        ]
        if self.compile_paths:
            if phase != "compile" or image_id != self.compile_paths.image_id:
                raise ValueError("PX4_COMPILE_ONLY_SCOPE_REQUIRED")
            verify_compile_create(self.compile_paths, create)
        # Track a requested name before dispatch: a timed-out create may still succeed.
        self.owned.append(phase)
        self._call(phase + "-create", create, deadline)
        original = None
        try:
            self._call(phase + "-start", self._docker + ["start", "--attach", name], deadline)
        except Exception as error:
            original = error
        try:
            row = self._inspect(phase, self.evidence_deadline)
            self.audit({"kind": "CONTAINER_STATE", "phase": phase, "metadata": row})
            if row["State"]["Running"]:
                original = original or ValueError("PX4_WORKER_EXIT_UNCONFIRMED")
                try:
                    self._call(
                        phase + "-stop",
                        self._docker + ["stop", "--time", "2", name],
                        self.evidence_deadline,
                    )
                except Exception:
                    self._call(
                        phase + "-kill", self._docker + ["kill", name], self.evidence_deadline
                    )
                row = self._inspect(phase, self.evidence_deadline)
            if row["State"]["Running"] or row["State"]["Pid"] != 0:
                raise ValueError("PX4_WORKER_EXIT_UNCONFIRMED")
            guest = self._collect(phase, self.evidence_deadline)
        except Exception as error:
            if original is not None:
                self.audit({"kind": "SECONDARY_EVIDENCE_FAILURE", "reason": str(error)})
                raise original from error
            raise
        if original is not None:
            raise original
        if row["State"]["ExitCode"] != 0 or row["State"].get("OOMKilled"):
            raise ValueError("PX4_CONTAINER_FAILED")
        if phase == "install":
            self.last_install_state = row
        return guest

    def install(self, bindings: PX4BuildBindings, deadline: float) -> PX4InstallationEvidence:
        base = json.loads(
            self._call(
                "base-inspect", self._docker + ["image", "inspect", self.base_image], deadline
            )
        )[0]
        if not any(item.endswith("@" + bindings.base_digest) for item in base["RepoDigests"]):
            raise ValueError("PX4_BASE_DIGEST_CHANGED")
        self.base_layers = base["RootFS"]["Layers"]
        guest = self._run("install", self.base_image, deadline)
        directory = self.output / "install/evidence"
        receipt_path = directory / "build-receipt.json"
        receipt = json.loads(receipt_path.read_text())
        if receipt["status"] != "INSTALL_ENVIRONMENT_READY_PENDING_HOST_VALIDATION":
            raise ValueError("PX4_INSTALLATION_NOT_READY")
        if self._sha(directory / "after-dpkg-status") != receipt["installed_status_sha256"]:
            raise ValueError("PX4_INSTALLED_STATUS_CHANGED")
        if set(receipt["installed_packages"]) != {row["package"] for row in self.package_lock}:
            raise ValueError("PX4_INSTALLED_PACKAGE_SET_CHANGED")
        for row in self.package_lock:
            value = receipt["installed_packages"][row["package"]]
            if value[:2] != [row["version"], row["architecture"]] or value[2].strip() != "ii":
                raise ValueError("PX4_INSTALLED_VERSION_CHANGED")
        stages = {row["stage"]: row for row in guest["stages"]}
        for stage in ("OFFLINE_IMAGE_DEPENDENCY_INSTALL", "DPKG_AUDIT", "APT_DEPENDENCY_CHECK"):
            if stages[stage].get("returncode") != 0:
                raise ValueError("PX4_INSTALL_CHECK_FAILED")
        installed = PX4InstallationEvidence(
            exit_code=0,
            packages_verified=len(self.package_lock),
            dpkg_audit_passed=True,
            apt_check_passed=True,
            package_lock_sha256=receipt["package_lock_sha256"],
            installed_status_sha256=receipt["installed_status_sha256"],
            receipt_sha256=self._sha(receipt_path),
        )
        self.installation_verified = installed
        self.install_container_id = self.last_install_state["Id"]
        return installed

    def retain_image(
        self, bindings: PX4BuildBindings, installed: PX4InstallationEvidence, deadline: float
    ) -> PX4InstalledImage:
        tag = f"aah-px4-installed:{bindings.run_id}"
        tags = (
            self._call(
                "image-tag-preflight",
                self._docker + ["image", "ls", "--format", "{{.Repository}}:{{.Tag}}"],
                deadline,
            )
            .decode()
            .splitlines()
        )
        if tag in tags:
            raise ValueError("PX4_CHECKPOINT_TAG_ALREADY_EXISTS")
        if self.retention_policy:
            row = json.loads(
                self._call(
                    "image-size-inspect",
                    self._docker + ["inspect", "--size", self._name("install")],
                    deadline,
                )
            )[0]
            if row["Id"] != self.install_container_id:
                raise ValueError("PX4_INSTALL_CONTAINER_CHANGED")
            self.image_sizes = {k: row.get(k) for k in ("SizeRw", "SizeRootFs")}
            self.audit(
                {
                    "kind": "IMAGE_EXPORT_INPUT",
                    "container_id": row["Id"],
                    "sizes": self.image_sizes,
                    "method": "COMMIT",
                    "verified_image": False,
                }
            )
        command = self._docker + ["commit"]
        for key, value in {
            "lock": bindings.package_lock_sha256,
            "base": bindings.base_digest,
            "recipe": bindings.recipe_sha256,
            "receipt": installed.receipt_sha256,
            "run": str(bindings.run_id),
        }.items():
            command += ["--change", f"LABEL org.adaptive-harness.install.{key}={value}"]
        command += [self._name("install"), tag]
        self.image_capture_started = True
        export_end = (
            min(deadline, self.clock() + self.retention_policy.budget.image_export_seconds)
            if self.retention_policy
            else deadline
        )
        self._call("image-capture", command, export_end)
        validation_end = (
            min(deadline, self.clock() + self.retention_policy.budget.image_validation_seconds)
            if self.retention_policy
            else deadline
        )
        row = json.loads(
            self._call("image-inspect", self._docker + ["image", "inspect", tag], validation_end)
        )[0]
        if row["RootFS"]["Layers"][: len(self.base_layers)] != self.base_layers:
            raise ValueError("PX4_IMAGE_LINEAGE_MISMATCH")
        labels = row["Config"]["Labels"]
        for key, value in {
            "lock": bindings.package_lock_sha256,
            "base": bindings.base_digest,
            "recipe": bindings.recipe_sha256,
            "receipt": installed.receipt_sha256,
            "run": str(bindings.run_id),
        }.items():
            if labels.get("org.adaptive-harness.install." + key) != value:
                raise ValueError("PX4_IMAGE_PROVENANCE_MISMATCH")
        if tag not in row["RepoTags"]:
            raise ValueError("PX4_IMAGE_TAG_MISMATCH")
        checkpoint = PX4InstalledImage(
            run_id=bindings.run_id,
            image_id=row["Id"],
            base_digest=bindings.base_digest,
            package_lock_sha256=bindings.package_lock_sha256,
            recipe_sha256=bindings.recipe_sha256,
            installation_receipt_sha256=installed.receipt_sha256,
            installed_status_sha256=installed.installed_status_sha256,
            rootfs_diff_ids=tuple(row["RootFS"]["Layers"]),
        )
        path = self.output / "installed-image-checkpoint.json"
        with path.open("x") as stream:
            stream.write(checkpoint.model_dump_json(indent=2))
        path.chmod(0o600)
        self.retained_image = checkpoint.image_id
        return checkpoint

    def compile(self, image: PX4InstalledImage, deadline: float) -> PX4CompilationEvidence:
        if image.image_id != self.retained_image:
            raise ValueError("PX4_BUILD_UNVERIFIED_IMAGE")
        binding = self.output / "checkpoint-binding.json"
        with binding.open("x") as stream:
            stream.write(image.model_dump_json(indent=2))
        binding.chmod(0o600)
        guest = self._run("compile", image.image_id, deadline)
        for stage in (
            "CPPZMQ_TARGET_CONFIGURE",
            "CPPZMQ_COMPILE_LINK",
            "CPPZMQ_SHARED_LIBRARY_CHECK",
            "CMAKE_CONFIGURE",
            "PX4_AND_GAZEBO_PLUGIN_BUILD",
            "PX4_SHARED_LIBRARY_CHECK",
        ):
            if not any(
                row["stage"] == stage and row.get("returncode") == 0 for row in guest["stages"]
            ):
                raise ValueError("PX4_BUILD_STAGE_NOT_VERIFIED")
        receipt = json.loads((self.output / "compile/evidence/build-receipt.json").read_text())
        fixed = "/opt/aah-build/px4_sitl_default/bin/px4"
        if receipt["px4_binary_path"] != fixed:
            raise ValueError("PX4_BINARY_PATH_CHANGED")
        binary = self.output / "px4"
        self._call(
            "binary-export",
            self._docker + ["cp", self._name("compile") + ":" + fixed, str(binary)],
            deadline,
        )
        if binary.is_symlink() or binary.stat().st_nlink != 1:
            raise ValueError("PX4_BINARY_FILE_INVALID")
        if (
            binary.stat().st_size != receipt["px4_binary_bytes"]
            or self._sha(binary) != receipt["px4_binary_sha256"]
        ):
            raise ValueError("PX4_BINARY_HASH_CHANGED")
        with binary.open("rb") as stream:
            header = stream.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != 62:
            raise ValueError("PX4_BINARY_ELF_CHANGED")
        return PX4CompilationEvidence(
            image_id=image.image_id,
            probe_exit_code=0,
            configure_exit_code=0,
            compile_exit_code=0,
            shared_libraries_resolved=True,
            elf_machine=62,
            binary_bytes=binary.stat().st_size,
            binary_sha256=self._sha(binary),
            receipt_sha256=self._sha(self.output / "compile/evidence/build-receipt.json"),
        )

    def reuse_installed_image(self, image: PX4InstalledImage, deadline: float) -> None:
        """Recheck an old image by immutable ID; never recreate or reapprove it."""
        row = json.loads(
            self._call(
                "reuse-image-inspect", self._docker + ["image", "inspect", image.image_id], deadline
            )
        )[0]
        if row["Id"] != image.image_id or tuple(row["RootFS"]["Layers"]) != image.rootfs_diff_ids:
            raise ValueError("PX4_RETAINED_IMAGE_CHANGED")
        for key, value in {
            "lock": image.package_lock_sha256,
            "base": image.base_digest,
            "recipe": image.recipe_sha256,
            "receipt": image.installation_receipt_sha256,
            "run": str(image.run_id),
        }.items():
            if row["Config"]["Labels"].get("org.adaptive-harness.install." + key) != value:
                raise ValueError("PX4_RETAINED_IMAGE_PROVENANCE_CHANGED")
        self.retained_image = image.image_id

    def cleanup(self, deadline: float) -> None:
        errors = []
        for phase in reversed(self.owned):
            try:
                if self.compile_paths:
                    # A rejected create can leave no resource. Prove absence through
                    # a successful exact-name query; daemon/access errors still fail.
                    rows = self._call(
                        "cleanup-presence",
                        self._docker
                        + [
                            "container",
                            "ls",
                            "--all",
                            "--no-trunc",
                            "--filter",
                            "name=^/" + self._name(phase) + "$",
                            "--format",
                            "{{json .}}",
                        ],
                        deadline,
                    )
                    if not rows.strip():
                        self.audit({"kind": "CLEANUP_ABSENCE_CONFIRMED", "phase": phase})
                        continue
                if phase == "install" and self._preserve_stopped_install(deadline):
                    continue
                cleanup_owned_build(
                    container_name=self._name(phase),
                    run_id=str(self.bindings.run_id),
                    inspect=lambda name, left: json.loads(
                        self._call("cleanup-inspect", self._docker + ["inspect", name], deadline)
                    )[0],
                    stop=lambda name, left: self._call(
                        "cleanup-stop", self._docker + ["stop", "--time", "2", name], deadline
                    ),
                    kill=lambda name, left: self._call(
                        "cleanup-kill", self._docker + ["kill", name], deadline
                    ),
                    remove=lambda name, left: self._call(
                        "cleanup-remove", self._docker + ["rm", name], deadline
                    ),
                    deadline=deadline,
                )
                self.audit({"kind": "CLEANUP_COMPLETE", "phase": phase})
            except Exception as error:
                errors.append(str(error))
        if errors:
            raise RuntimeError("PX4_CLEANUP_FAILED:" + ";".join(errors))

    def _preserve_stopped_install(self, deadline: float) -> bool:
        policy = self.retention_policy
        if not (
            policy
            and policy.retain_stopped_install_on_capture_failure
            and self.installation_verified
            and self.image_capture_started
            and self.retained_image is None
        ):
            return False
        row = self._inspect("install", deadline)
        state = row["State"]
        if (
            row["Id"] != self.install_container_id
            or state["Running"]
            or state["Pid"] != 0
            or state["ExitCode"] != 0
            or state.get("OOMKilled")
            or state.get("Dead")
            or state.get("Paused")
        ):
            raise ValueError("PX4_STOPPED_CHECKPOINT_UNSAFE")
        if self.stopped_checkpoint is None:
            checkpoint = PX4StoppedInstallCheckpoint(
                run_id=self.bindings.run_id,
                container_id=row["Id"],
                container_name=self._name("install"),
                base_digest=self.bindings.base_digest,
                package_lock_sha256=self.installation_verified.package_lock_sha256,
                installed_status_sha256=self.installation_verified.installed_status_sha256,
                installation_receipt_sha256=self.installation_verified.receipt_sha256,
                policy_sha256=policy.sha256,
                expires_at=datetime.now(UTC)
                + timedelta(seconds=policy.retained_checkpoint_lifetime_seconds),
                size_rw_bytes=self.image_sizes.get("SizeRw"),
                size_rootfs_bytes=self.image_sizes.get("SizeRootFs"),
            )
            path = self.output / "stopped-install-checkpoint.json"
            with path.open("x") as stream:
                stream.write(checkpoint.model_dump_json(indent=2))
            path.chmod(0o600)
            self.stopped_checkpoint = checkpoint
        else:
            from adaptive_agent_harness.harness._utils import read_regular

            raw, _ = read_regular(
                self.output, "stopped-install-checkpoint.json", 8192, reject_hardlinks=True
            )
            if PX4StoppedInstallCheckpoint.model_validate_json(raw) != self.stopped_checkpoint:
                raise ValueError("PX4_STOPPED_CHECKPOINT_CHANGED")
        self.audit(
            {
                "kind": "STOPPED_INSTALL_CHECKPOINT_RETAINED",
                "checkpoint": self.stopped_checkpoint.model_dump(mode="json"),
                "automatic_retry": False,
                "verified_image": False,
            }
        )
        return True
