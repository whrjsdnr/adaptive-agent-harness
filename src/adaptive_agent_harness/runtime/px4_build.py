"""Caller-driven staged PX4 build; no Docker dispatch or automatic approvals."""

import re
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Protocol

from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4CompilationEvidence,
    PX4InstallationEvidence,
    PX4InstalledImage,
)
from adaptive_agent_harness.porting.cmake_probe import validate_zeromq_probe


class PX4BuildBackend(Protocol):
    def install(self, bindings: PX4BuildBindings, deadline: float) -> PX4InstallationEvidence: ...

    def retain_image(
        self, bindings: PX4BuildBindings, installed: PX4InstallationEvidence, deadline: float
    ) -> PX4InstalledImage: ...

    def compile(self, image: PX4InstalledImage, deadline: float) -> PX4CompilationEvidence: ...

    def cleanup(self, deadline: float) -> None: ...


class PX4RetainedBuildBackend(PX4BuildBackend, Protocol):
    def reuse_installed_image(self, image: PX4InstalledImage, deadline: float) -> None: ...


def run_staged_px4_build(
    *,
    bindings: PX4BuildBindings,
    probe_source: str,
    modules: dict[str, bytes],
    module_hashes: dict[str, str],
    approvals: Mapping[str, IntegrationApproval],
    review_sha256: str,
    backend: PX4BuildBackend,
    audit: Callable[[dict[str, object]], None],
    now: datetime,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """One attempt per stage; a verified install image survives later build failure.

    The backend must enforce the shared remaining deadline and kernel resource
    limits. This service never changes Managed Runtime or grants permission.
    """
    started = clock()
    if not re.fullmatch(r"[0-9a-f]{64}", review_sha256):
        raise ValueError("PX4_BUILD_REVIEW_HASH_REQUIRED")
    if not 5 < deadline - started <= 1800:
        raise ValueError("PX4_BUILD_FINITE_BUDGET_REQUIRED")
    static = validate_zeromq_probe(probe_source, modules=modules, expected_hashes=module_hashes)
    if static["source_sha256"] != bindings.probe_sha256:
        raise ValueError("PX4_BUILD_PROBE_BINDING_MISMATCH")
    for scope, action in (
        ("INSTALL", IntegrationAction.INSTALL),
        ("IMAGE", IntegrationAction.BUILD),
        ("COMPILE", IntegrationAction.BUILD),
    ):
        if scope not in approvals:
            raise ValueError("PX4_BUILD_APPROVAL_MISSING:" + scope)
        if approvals[scope].review_sha256 != review_sha256:
            raise ValueError("PX4_BUILD_APPROVAL_REVIEW_MISMATCH")
        approvals[scope].require(action, bindings.scope_subject(scope), now=now)
    stage = "INSTALL"
    image = None
    binary = None
    failure = None
    cleanup_failure = None

    def remaining_work() -> float:
        action = IntegrationAction.INSTALL if stage == "INSTALL" else IntegrationAction.BUILD
        approvals[stage].require(
            action,
            bindings.scope_subject(stage),
            now=now + timedelta(seconds=max(0, clock() - started)),
        )
        if clock() >= deadline - 45:
            raise TimeoutError("PX4_BUILD_WORK_DEADLINE")
        return deadline - 45  # Reserve evidence collection and bounded cleanup.

    try:
        audit({"kind": "ATTEMPT_RESERVED", "scope": stage})
        installed = backend.install(bindings, remaining_work())
        if installed.package_lock_sha256 != bindings.package_lock_sha256:
            raise ValueError("PX4_INSTALLED_PACKAGE_LOCK_MISMATCH")
        stage = "IMAGE"
        audit({"kind": "ATTEMPT_RESERVED", "scope": stage})
        image = backend.retain_image(bindings, installed, remaining_work())
        image.require_binding(bindings, installed)
        audit({"kind": "INSTALL_IMAGE_RETAINED", "image_id": image.image_id})
        stage = "COMPILE"
        audit({"kind": "ATTEMPT_RESERVED", "scope": stage})
        binary = backend.compile(image, remaining_work())
        if binary.image_id != image.image_id:
            raise ValueError("PX4_BUILD_IMAGE_CHANGED")
    except Exception as error:
        failure = {"stage": stage, "type": type(error).__name__, "reason": str(error)}
    finally:
        try:
            backend.cleanup(min(deadline, clock() + 5))
        except Exception as error:
            cleanup_failure = {"type": type(error).__name__, "reason": str(error)}
    result = {
        "status": "FAILED" if failure or cleanup_failure else "BUILD_EVIDENCE_VALIDATED",
        "first_failure": failure,
        "cleanup_failure": cleanup_failure,
        "installed_image": image.model_dump(mode="json")
        if image and not (failure and failure["stage"] == "IMAGE")
        else None,
        "binary": binary.model_dump(mode="json")
        if binary and not failure and not cleanup_failure
        else None,
        "SITL_executions": 0,
    }
    audit({"kind": "FINAL", **result})
    return result


def retained_compile_subject(bindings: PX4BuildBindings, image: PX4InstalledImage) -> str:
    """A fresh build scope binds the retained image, new probe/source and new run ID."""
    from adaptive_agent_harness.contracts.base import content_hash

    return content_hash(
        {
            "scope": "REUSE_COMPILE",
            "bindings": bindings.model_dump(mode="json"),
            "image": image.model_dump(mode="json"),
        }
    )


def compile_retained_px4_image(
    *,
    bindings: PX4BuildBindings,
    image: PX4InstalledImage,
    probe_source: str,
    modules: dict[str, bytes],
    module_hashes: dict[str, str],
    approval: IntegrationApproval,
    review_sha256: str,
    backend: PX4RetainedBuildBackend,
    audit: Callable[[dict[str, object]], None],
    now: datetime,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """No INSTALL or IMAGE calls; a previous execution approval is never reused."""
    started = clock()
    if not re.fullmatch(r"[0-9a-f]{64}", review_sha256):
        raise ValueError("PX4_BUILD_REVIEW_HASH_REQUIRED")
    if not 45 < deadline - started <= 1800:
        raise ValueError("PX4_BUILD_FINITE_BUDGET_REQUIRED")
    static = validate_zeromq_probe(probe_source, modules=modules, expected_hashes=module_hashes)
    if static["source_sha256"] != bindings.probe_sha256:
        raise ValueError("PX4_BUILD_PROBE_BINDING_MISMATCH")
    if (
        image.base_digest != bindings.base_digest
        or image.package_lock_sha256 != bindings.package_lock_sha256
        or image.recipe_sha256 != bindings.recipe_sha256
    ):
        raise ValueError("PX4_RETAINED_IMAGE_BINDING_MISMATCH")
    if approval.review_sha256 != review_sha256:
        raise ValueError("PX4_BUILD_APPROVAL_REVIEW_MISMATCH")
    approval.require(IntegrationAction.BUILD, retained_compile_subject(bindings, image), now=now)
    failure = None
    cleanup_failure = None
    binary = None
    try:
        audit(
            {
                "kind": "REUSE_COMPILE_ATTEMPT_RESERVED",
                "image_id": image.image_id,
                "run_id": str(bindings.run_id),
            }
        )
        backend.reuse_installed_image(image, deadline - 45)
        approval.require(
            IntegrationAction.BUILD,
            retained_compile_subject(bindings, image),
            now=now + timedelta(seconds=max(0, clock() - started)),
        )
        if clock() >= deadline - 45:
            raise TimeoutError("PX4_BUILD_WORK_DEADLINE")
        binary = backend.compile(image, deadline - 45)
        if binary.image_id != image.image_id:
            raise ValueError("PX4_BUILD_IMAGE_CHANGED")
    except Exception as error:
        failure = {"stage": "REUSE_COMPILE", "type": type(error).__name__, "reason": str(error)}
    finally:
        try:
            backend.cleanup(min(deadline, clock() + 5))
        except Exception as error:
            cleanup_failure = {"type": type(error).__name__, "reason": str(error)}
    result = {
        "status": "FAILED" if failure or cleanup_failure else "BUILD_EVIDENCE_VALIDATED",
        "first_failure": failure,
        "cleanup_failure": cleanup_failure,
        "installed_image": image.model_dump(mode="json"),
        "binary": binary.model_dump(mode="json")
        if binary and not failure and not cleanup_failure
        else None,
        "installations": 0,
        "image_creations": 0,
        "SITL_executions": 0,
    }
    audit({"kind": "FINAL", **result})
    return result
