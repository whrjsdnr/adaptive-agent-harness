"""One scoped plugin build; export and durable evidence precede owned removal."""

import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4InstalledImage,
)
from adaptive_agent_harness.contracts.px4_runtime_bundle import PX4RuntimeBundle, PX4RuntimeFile
from adaptive_agent_harness.porting.px4_plugin_recovery import (
    PLUGIN_FILES,
    SUPPORT_FILE,
    plugin_cleanup_disposition,
    validate_plugin_graph,
    verify_plugin_exports,
)
from adaptive_agent_harness.porting.px4_runtime_bundle import inspect_runtime_bundle
from adaptive_agent_harness.runtime.px4_checkpoint_docker import PX4CheckpointDocker


def plugin_recovery_subject(
    bindings: PX4BuildBindings, image: PX4InstalledImage, bundle_template: PX4RuntimeBundle
) -> str:
    return content_hash(
        {
            "scope": "PLUGIN_ONLY_RECOVERY",
            "bindings": bindings.model_dump(mode="json"),
            "image": image.model_dump(mode="json"),
            "runtime_bundle": bundle_template.model_dump(mode="json"),
        }
    )


def recover_plugin_artifacts(
    *,
    backend: PX4CheckpointDocker,
    bindings: PX4BuildBindings,
    image: PX4InstalledImage,
    approval: IntegrationApproval,
    review_sha256: str,
    audit: Callable[[dict], None],
    deadline: float,
    retention_until: datetime,
    bundle_template: PX4RuntimeBundle,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    subject = plugin_recovery_subject(bindings, image, bundle_template)
    if (
        bundle_template.installed_image_id != image.image_id
        or tuple(bundle_template.required_plugins) != PLUGIN_FILES
    ):
        raise ValueError("PLUGIN_RUNTIME_TEMPLATE_MISMATCH")
    if approval.review_sha256 != review_sha256:
        raise ValueError("PLUGIN_APPROVAL_REVIEW_MISMATCH")
    approval.require(IntegrationAction.BUILD, subject)
    if not 60 < deadline - clock() <= 1800:
        raise ValueError("PLUGIN_FINITE_DEADLINE_REQUIRED")
    if (
        not 0 < (retention_until - datetime.now(UTC)).total_seconds() <= 86400
        or retention_until > approval.expires_at
    ):
        raise ValueError("PLUGIN_STOPPED_RETENTION_EXPIRY_INVALID")
    if any(
        getattr(image, k) != getattr(bindings, k)
        for k in (
            "base_digest",
            "package_lock_sha256",
            "recipe_sha256",
        )
    ):
        raise ValueError("PLUGIN_IMAGE_BINDING_MISMATCH")
    result = {
        "status": "FAILED",
        "first_failure": None,
        "cleanup_failure": None,
        "exports": None,
        "cleanup": None,
        "APT_installations": 0,
        "full_PX4_compilations": 0,
        "SITL_runs": 0,
        "retries": 0,
    }
    exported = persisted = False
    output = backend.output

    def put(name, data):
        fd = os.open(output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())

    try:
        audit({"kind": "PLUGIN_ATTEMPT_RESERVED", "run_id": str(bindings.run_id)})
        backend.reuse_installed_image(image, deadline - 65)
        approval.require(IntegrationAction.BUILD, subject)
        put("checkpoint-binding.json", image.model_dump(mode="json"))
        backend._run("compile", image.image_id, deadline - 65)
        guest = json.loads((output / "compile/evidence/build-receipt.json").read_text())
        if guest["status"] != "PLUGIN_ONLY_COMPLETED_PENDING_EXPORT" or guest["PX4_compiles"] != 0:
            raise ValueError("PLUGIN_GUEST_SCOPE_CHANGED")
        validate_plugin_graph(guest["dependency_graph"])
        records = guest["plugin_files"]
        if set(records) != {*PLUGIN_FILES, SUPPORT_FILE}:
            raise ValueError("PLUGIN_EXPORT_SET_MISMATCH")
        pending = output / "plugins"
        pending.mkdir(mode=0o700)
        for name in (*PLUGIN_FILES, SUPPORT_FILE):
            approval.require(IntegrationAction.BUILD, subject)
            backend._call(
                "plugin-export",
                backend._docker
                + [
                    "cp",
                    backend._name("compile") + ":/opt/aah-build/plugin-export/" + name,
                    str(pending / name),
                ],
                deadline - 5,
            )
        checked = verify_plugin_exports(pending, records)
        exported = True
        preserved_files = tuple(
            f for f in bundle_template.files if f.role not in ("GAZEBO_PLUGIN", "SUPPORT_LIBRARY")
        )
        plugin_files = tuple(
            PX4RuntimeFile(
                role="SUPPORT_LIBRARY" if name == SUPPORT_FILE else "GAZEBO_PLUGIN",
                root=pending,
                relative_path=name,
                sha256=record["sha256"],
                size_bytes=record["bytes"],
            )
            for name, record in records.items()
        )
        runtime_bundle = bundle_template.model_copy(
            update={"files": (*preserved_files, *plugin_files)}
        )
        bundle_validation = inspect_runtime_bundle(runtime_bundle, owner_uid=os.getuid())
        if clock() >= deadline - 5:
            raise TimeoutError("PLUGIN_EXPORT_VALIDATION_DEADLINE")
        put("runtime-manifest.json", runtime_bundle.model_dump(mode="json"))
        put("runtime-bundle-validation.json", bundle_validation)
        put(
            "plugin-export-receipt.json",
            {
                "image_id": image.image_id,
                "records": records,
                "validation": checked,
                "review_sha256": review_sha256,
            },
        )
        audit({"kind": "PLUGIN_EXPORT_VERIFIED", "records": records})
        persisted = True
        result["exports"] = records
    except Exception as error:
        result["first_failure"] = {"type": type(error).__name__, "reason": str(error)}
    finally:
        cleanup_deadline = min(deadline, clock() + 5)
        try:
            if exported and persisted:
                backend.cleanup(cleanup_deadline)
                result["cleanup"] = "OWNED_CONTAINER_REMOVED"
            elif backend.owned:
                # An absent rejected create is not a stopped checkpoint. Only a
                # successful exact-name query may prove that no resource exists.
                rows = backend._call(
                    "cleanup-presence",
                    backend._docker
                    + [
                        "container",
                        "ls",
                        "--all",
                        "--no-trunc",
                        "--filter",
                        "name=^/" + backend._name("compile") + "$",
                        "--format",
                        "{{json .}}",
                    ],
                    cleanup_deadline,
                )
                if not rows.strip():
                    result["cleanup"] = "NO_CONTAINER_EXISTS"
                else:
                    row = backend._inspect("compile", cleanup_deadline)
                    container_id = row["Id"]
                    if row["State"]["Running"]:
                        try:
                            backend._call(
                                "cleanup-stop",
                                backend._docker + ["stop", "--time", "2", container_id],
                                cleanup_deadline,
                            )
                        except Exception:
                            row = backend._inspect("compile", cleanup_deadline)
                            if row["Id"] != container_id:
                                raise ValueError("PLUGIN_CLEANUP_IDENTITY_CHANGED") from None
                            if row["State"]["Running"]:
                                backend._call(
                                    "cleanup-kill",
                                    backend._docker + ["kill", container_id],
                                    cleanup_deadline,
                                )
                        row = backend._inspect("compile", cleanup_deadline)
                        if row["Id"] != container_id:
                            raise ValueError("PLUGIN_CLEANUP_IDENTITY_CHANGED")
                    state = row["State"]
                    disposition = plugin_cleanup_disposition(
                        exported=exported,
                        evidence_persisted=persisted,
                        stopped_owned_verified=not state["Running"] and state["Pid"] == 0,
                        preservation_approved=True,
                    )
                    if disposition != "PRESERVE_STOPPED":
                        raise ValueError(disposition)
                    put(
                        "stopped-plugin-checkpoint.json",
                        {
                            "container_id": row["Id"],
                            "container_name": backend._name("compile"),
                            "run_id": str(bindings.run_id),
                            "image_id": image.image_id,
                            "expires_at": retention_until.isoformat(),
                            "status": "STOPPED_NOT_AN_IMAGE",
                            "execution_authority": False,
                            "review_sha256": review_sha256,
                        },
                    )
                    audit({"kind": "PLUGIN_STOPPED_PRESERVED", "container_id": row["Id"]})
                    result["cleanup"] = "PRESERVED_STOPPED_UNTIL_REVIEWED_EXPIRY"
            else:
                result["cleanup"] = "NO_CREATE_ATTEMPT"
        except Exception as error:
            # Never delete an unconfirmed/failed-export resource to hide this error.
            result["cleanup_failure"] = {"type": type(error).__name__, "reason": str(error)}
    if exported and persisted and not result["first_failure"] and not result["cleanup_failure"]:
        result["status"] = "GAZEBO_PLUGIN_ARTIFACTS_VERIFIED"
    try:
        audit({"kind": "PLUGIN_FINAL", **result})
    except Exception as error:
        result["audit_failure"] = {"type": type(error).__name__, "reason": str(error)}
        result["status"] = "FAILED"
    return result
