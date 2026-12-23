"""Scoped runtime-data generation: use existing Docker/evidence/cleanup adapter."""

import json
import os
import time
from datetime import UTC, datetime

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4InstalledImage,
)
from adaptive_agent_harness.porting.px4_runtime_finalization import (
    validate_ros_type_hashes,
    verify_finalized_runtime_tree,
)
from adaptive_agent_harness.runtime.px4_checkpoint_docker import PX4CheckpointDocker


def finalization_subject(bindings: PX4BuildBindings, image: PX4InstalledImage) -> str:
    return content_hash(
        {
            "scope": "ROS_TYPESUPPORT_AND_PX4_RUNTIME_DATA_ONLY",
            "bindings": bindings.model_dump(mode="json"),
            "image": image.model_dump(mode="json"),
        }
    )


def generate_runtime_artifacts(
    *,
    backend: PX4CheckpointDocker,
    image: PX4InstalledImage,
    approval: IntegrationApproval,
    review_sha256: str,
    deadline: float,
    retention_until: datetime,
) -> dict:
    subject = finalization_subject(backend.bindings, image)
    approval.require(IntegrationAction.BUILD, subject)
    if approval.review_sha256 != review_sha256:
        raise ValueError("RUNTIME_FINALIZATION_REVIEW_MISMATCH")
    if not 60 < deadline - time.monotonic() <= 1800:
        raise ValueError("RUNTIME_FINALIZATION_DEADLINE_INVALID")
    if (
        not 0 < (retention_until - datetime.now(UTC)).total_seconds() <= 86400
        or retention_until > approval.expires_at
    ):
        raise ValueError("RUNTIME_FINALIZATION_RETENTION_INVALID")
    if any(
        getattr(image, k) != getattr(backend.bindings, k)
        for k in ("base_digest", "package_lock_sha256", "recipe_sha256")
    ):
        raise ValueError("RUNTIME_FINALIZATION_IMAGE_BINDING_MISMATCH")
    result = {
        "status": "FAILED",
        "first_failure": None,
        "cleanup_failure": None,
        "export_verified": False,
        "cleanup": None,
        "PX4_compiles": 0,
        "plugin_compiles": 0,
        "SITL_runs": 0,
        "DDS_runs": 0,
        "retries": 0,
    }

    def put(name, data):
        fd = os.open(backend.output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())

    try:
        backend.audit(
            {"kind": "RUNTIME_GENERATION_ATTEMPT_RESERVED", "run_id": str(backend.bindings.run_id)}
        )
        backend.reuse_installed_image(image, deadline - 65)
        put("checkpoint-binding.json", image.model_dump(mode="json"))
        backend._run("compile", image.image_id, deadline - 65)
        guest = json.loads((backend.output / "compile/evidence/build-receipt.json").read_text())
        if guest["status"] != "RUNTIME_DATA_AND_TYPESUPPORT_GENERATED_PENDING_EXPORT" or any(
            guest[k] != 0 for k in ("PX4_compiles", "plugin_compiles", "SITL_runs", "DDS_runs")
        ):
            raise ValueError("RUNTIME_GENERATION_SCOPE_CHANGED")
        hashes = guest["type_hashes"]
        if any(set(v) != {"C", "CPP"} or v["C"] != v["CPP"] for v in hashes.values()):
            raise ValueError("RUNTIME_TYPE_HASH_DISAGREEMENT")
        validate_ros_type_hashes({k: v["C"] for k, v in hashes.items()})
        exported = backend.output / "runtime-export"
        backend._call(
            "runtime-export",
            backend._docker
            + [
                "cp",
                backend._name("compile") + ":/opt/aah-build/finalization-export",
                str(exported),
            ],
            deadline - 5,
        )
        observed = verify_finalized_runtime_tree(exported, owner_uid=os.getuid())
        if observed != guest["export_inventory"]:
            raise ValueError("RUNTIME_EXPORT_HASH_OR_LINK_MISMATCH")
        put(
            "runtime-export-manifest.json",
            {
                "image_id": image.image_id,
                "records": observed,
                "type_hashes": hashes,
                "review_sha256": review_sha256,
            },
        )
        backend.audit(
            {"kind": "RUNTIME_EXPORT_VERIFIED", "files": len(observed), "type_hashes": hashes}
        )
        result["export_verified"] = True
    except Exception as error:
        result["first_failure"] = {"type": type(error).__name__, "reason": str(error)}
    finally:
        cleanup_deadline = min(deadline, time.monotonic() + 5)
        try:
            if result["export_verified"]:
                backend.cleanup(cleanup_deadline)
                result["cleanup"] = "OWNED_CONTAINER_REMOVED"
            elif backend.owned:
                # Preserve failed/unexported outputs only with verified ownership,
                # stopped state and an explicitly approved finite retention.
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
                if rows.strip():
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
                                raise ValueError("RUNTIME_CLEANUP_IDENTITY_CHANGED") from None
                            if row["State"]["Running"]:
                                backend._call(
                                    "cleanup-kill",
                                    backend._docker + ["kill", container_id],
                                    cleanup_deadline,
                                )
                        row = backend._inspect("compile", cleanup_deadline)
                    if (
                        row["Id"] != container_id
                        or row["State"]["Running"]
                        or row["State"]["Pid"] != 0
                    ):
                        raise ValueError("RUNTIME_CLEANUP_STOP_UNCONFIRMED")
                    put(
                        "stopped-runtime-generation.json",
                        {
                            "container_id": container_id,
                            "run_id": str(backend.bindings.run_id),
                            "status": "STOPPED_NOT_AN_IMAGE",
                            "expires_at": retention_until.isoformat(),
                            "execution_authority": False,
                        },
                    )
                    result["cleanup"] = "PRESERVED_STOPPED_UNTIL_REVIEWED_EXPIRY"
                else:
                    result["cleanup"] = "NO_CONTAINER_EXISTS"
            else:
                result["cleanup"] = "NO_CREATE_ATTEMPT"
        except Exception as error:
            result["cleanup_failure"] = {"type": type(error).__name__, "reason": str(error)}
    if result["export_verified"] and not result["first_failure"] and not result["cleanup_failure"]:
        result["status"] = "RUNTIME_GENERATED_ARTIFACTS_VERIFIED"
    try:
        backend.audit({"kind": "RUNTIME_GENERATION_FINAL", **result})
    except Exception as error:
        result["audit_failure"] = {"type": type(error).__name__, "reason": str(error)}
        result["status"] = "FAILED"
    return result
