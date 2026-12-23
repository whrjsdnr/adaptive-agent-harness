"""No Docker: independent grants, retained image lineage and failure boundaries."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4CompilationEvidence,
    PX4InstallationEvidence,
    PX4InstalledImage,
)
from adaptive_agent_harness.porting.cmake_probe import render_zeromq_probe
from adaptive_agent_harness.runtime.px4_build import run_staged_px4_build


@pytest.fixture
def scenario():
    now = datetime.now(UTC)
    bindings = PX4BuildBindings(
        run_id=uuid4(),
        base_digest="sha256:" + "1" * 64,
        package_lock_sha256="2" * 64,
        recipe_sha256="3" * 64,
        probe_sha256=hashlib.sha256(render_zeromq_probe().encode()).hexdigest(),
        source_manifest_sha256="4" * 64,
        policy_sha256="5" * 64,
    )
    modules = {
        "FindZeroMQ.cmake": b'ZeroMQ_FIND_VERSION\ngz_pkg_check_modules(ZeroMQ "libzmq >= ${ZeroMQ_FIND_VERSION}")\nset(ZeroMQ_TARGET ZeroMQ::ZeroMQ)',
        "FindCPPZMQ.cmake": b"find_path(CPPZMQ_INCLUDE_DIRS zmq.hpp\ngz_import_target(CPPZMQ INTERFACE)",
        "gz-transport13-config.cmake": b"find_package(CPPZMQ REQUIRED)",
    }
    approvals = {
        scope: IntegrationApproval(
            action=IntegrationAction.INSTALL if scope == "INSTALL" else IntegrationAction.BUILD,
            subject_sha256=bindings.scope_subject(scope),
            status="APPROVED",
            approved_by="MOCK FIXTURE ONLY",
            review_sha256="a" * 64,
            expires_at=now + timedelta(minutes=30),
        )
        for scope in ["INSTALL", "IMAGE", "COMPILE"]
    }
    ticks = [0.0]

    class Backend:
        calls = None
        failed = None

        def __init__(self):
            self.calls = []
            self.image_updates = {}
            self.cleanup_error = False

        def install(self, given, deadline):
            self.calls.append(("INSTALL", deadline))
            if self.failed == "INSTALL":
                raise RuntimeError("APT failure exit100")
            return PX4InstallationEvidence(
                exit_code=0,
                packages_verified=646,
                dpkg_audit_passed=True,
                apt_check_passed=True,
                package_lock_sha256=given.package_lock_sha256,
                installed_status_sha256="6" * 64,
                receipt_sha256="7" * 64,
            )

        def retain_image(self, given, installed, deadline):
            self.calls.append(("IMAGE", deadline))
            if self.failed == "IMAGE":
                raise RuntimeError("image preservation failed")
            image = PX4InstalledImage(
                run_id=given.run_id,
                image_id="sha256:" + "8" * 64,
                base_digest=given.base_digest,
                package_lock_sha256=given.package_lock_sha256,
                recipe_sha256=given.recipe_sha256,
                installation_receipt_sha256=installed.receipt_sha256,
                installed_status_sha256=installed.installed_status_sha256,
                rootfs_diff_ids=("sha256:" + "9" * 64,),
            )
            return image.model_copy(update=self.image_updates)

        def compile(self, image, deadline):
            self.calls.append(("COMPILE", deadline))
            if self.failed == "COMPILE":
                raise RuntimeError("CPPZMQ Configure exit1")
            return PX4CompilationEvidence(
                image_id=image.image_id,
                probe_exit_code=0,
                configure_exit_code=0,
                compile_exit_code=0,
                shared_libraries_resolved=True,
                elf_machine=62,
                binary_bytes=42,
                binary_sha256="b" * 64,
                receipt_sha256="c" * 64,
            )

        def cleanup(self, deadline):
            self.calls.append(("CLEANUP", deadline))
            if self.cleanup_error:
                raise RuntimeError("cleanup failed")

    backend = Backend()
    audit = []
    args = dict(
        bindings=bindings,
        probe_source=render_zeromq_probe(),
        modules=modules,
        module_hashes={k: hashlib.sha256(v).hexdigest() for k, v in modules.items()},
        approvals=approvals,
        review_sha256="a" * 64,
        backend=backend,
        audit=audit.append,
        now=now,
        deadline=1800,
        clock=lambda: ticks[0],
    )
    return args, backend, ticks, audit


def test_install_image_compile_have_separate_scopes(scenario):
    args, backend, _, audit = scenario
    result = run_staged_px4_build(**args)
    assert [x[0] for x in backend.calls] == ["INSTALL", "IMAGE", "COMPILE", "CLEANUP"]
    assert all(deadline == 1755 for scope, deadline in backend.calls[:-1])
    assert backend.calls[-1][1] == 5
    assert result["status"] == "BUILD_EVIDENCE_VALIDATED"
    assert result["installed_image"]["qualification"] == "INSTALLATION_ONLY"
    assert result["installed_image"]["registry_manifest_digest"] is None
    assert result["SITL_executions"] == 0
    assert len([x for x in audit if x["kind"] == "ATTEMPT_RESERVED"]) == 3


@pytest.mark.parametrize("scope", ["INSTALL", "IMAGE", "COMPILE"])
def test_missing_grant_denied_before_any_install(scenario, scope):
    args, backend, _, _ = scenario
    args["approvals"].pop(scope)
    with pytest.raises(ValueError, match="APPROVAL_MISSING"):
        run_staged_px4_build(**args)
    assert backend.calls == []


@pytest.mark.parametrize("scope", ["INSTALL", "IMAGE", "COMPILE"])
def test_requested_grant_is_not_authority(scenario, scope):
    args, backend, _, _ = scenario
    args["approvals"][scope] = args["approvals"][scope].model_copy(update={"status": "REQUESTED"})
    with pytest.raises(ValueError, match="NOT_GRANTED"):
        run_staged_px4_build(**args)
    assert backend.calls == []


@pytest.mark.parametrize("stage", ["INSTALL", "IMAGE", "COMPILE"])
def test_failure_stops_later_stages_and_preserves_good_image(scenario, stage):
    args, backend, _, _ = scenario
    backend.failed = stage
    result = run_staged_px4_build(**args)
    assert result["first_failure"]["stage"] == stage
    assert backend.calls[-1][0] == "CLEANUP"
    assert [x[0] for x in backend.calls].count(stage) == 1
    assert bool(result["installed_image"]) == (stage == "COMPILE")
    if stage == "INSTALL":
        assert not any(x[0] == "IMAGE" for x in backend.calls)
    if stage == "IMAGE":
        assert not any(x[0] == "COMPILE" for x in backend.calls)


def test_cleanup_cannot_overwrite_first_failure(scenario):
    args, backend, _, _ = scenario
    backend.failed = "COMPILE"
    backend.cleanup_error = True
    result = run_staged_px4_build(**args)
    assert result["first_failure"]["reason"] == "CPPZMQ Configure exit1"
    assert result["cleanup_failure"]["reason"] == "cleanup failed"
    assert result["installed_image"] and result["binary"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("base_digest", "sha256:" + "0" * 64),
        ("package_lock_sha256", "0" * 64),
        ("recipe_sha256", "0" * 64),
        ("installation_receipt_sha256", "0" * 64),
        ("installed_status_sha256", "0" * 64),
        ("run_id", uuid4()),
    ],
)
def test_image_mismatch_never_reaches_compile(scenario, field, value):
    args, backend, _, _ = scenario
    backend.image_updates[field] = value
    result = run_staged_px4_build(**args)
    assert "BINDING_MISMATCH" in result["first_failure"]["reason"]
    assert result["installed_image"] is None
    assert not any(x[0] == "COMPILE" for x in backend.calls)


def test_probe_error_blocks_before_install(scenario):
    args, backend, _, _ = scenario
    args["probe_source"] = args["probe_source"].replace("ZeroMQ 4 REQUIRED", "ZeroMQ REQUIRED")
    with pytest.raises(ValueError, match="MISSING_VERSION"):
        run_staged_px4_build(**args)
    assert backend.calls == []


def test_expiry_between_install_and_image_stops_preservation(scenario):
    args, backend, ticks, _ = scenario
    args["approvals"]["IMAGE"] = args["approvals"]["IMAGE"].model_copy(
        update={"expires_at": args["now"] + timedelta(seconds=10)}
    )
    original = backend.install

    def slow_install(given, deadline):
        result = original(given, deadline)
        ticks[0] = 11
        return result

    backend.install = slow_install
    result = run_staged_px4_build(**args)
    assert "EXPIRED" in result["first_failure"]["reason"]
    assert not any(x[0] == "IMAGE" for x in backend.calls)


def test_review_hash_mismatch_denied(scenario):
    args, backend, _, _ = scenario
    args["review_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="REVIEW_MISMATCH"):
        run_staged_px4_build(**args)
    assert backend.calls == []


def test_unbounded_deadline_rejected(scenario):
    args, backend, _, _ = scenario
    args["deadline"] = 1801
    with pytest.raises(ValueError, match="FINITE_BUDGET"):
        run_staged_px4_build(**args)
    assert backend.calls == []


def test_new_run_can_reuse_install_image_without_install_or_capture(scenario):
    from adaptive_agent_harness.runtime.px4_build import (
        compile_retained_px4_image,
        retained_compile_subject,
    )

    args, backend, _, _ = scenario
    first = run_staged_px4_build(**args)
    image = PX4InstalledImage.model_validate(first["installed_image"])
    new_bindings = args["bindings"].model_copy(update={"run_id": uuid4()})
    calls = []
    backend.reuse_installed_image = lambda given, deadline: calls.append(given.image_id)
    backend.calls.clear()
    approval = IntegrationApproval(
        action=IntegrationAction.BUILD,
        subject_sha256=retained_compile_subject(new_bindings, image),
        approved_by="MOCK fresh build only",
        expires_at=args["now"] + timedelta(minutes=30),
        status="APPROVED",
        review_sha256="d" * 64,
    )
    result = compile_retained_px4_image(
        bindings=new_bindings,
        image=image,
        probe_source=args["probe_source"],
        modules=args["modules"],
        module_hashes=args["module_hashes"],
        approval=approval,
        review_sha256="d" * 64,
        backend=backend,
        audit=lambda event: None,
        now=args["now"],
        deadline=1800,
        clock=lambda: 0,
    )
    assert result["status"] == "BUILD_EVIDENCE_VALIDATED"
    assert result["installations"] == 0 and result["image_creations"] == 0
    assert [scope for scope, _ in backend.calls] == ["COMPILE", "CLEANUP"]
    assert calls == [image.image_id]


def test_old_compile_grant_cannot_authorize_retained_image_run(scenario):
    from adaptive_agent_harness.runtime.px4_build import compile_retained_px4_image

    args, backend, _, _ = scenario
    first = run_staged_px4_build(**args)
    image = PX4InstalledImage.model_validate(first["installed_image"])
    backend.calls.clear()
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        compile_retained_px4_image(
            bindings=args["bindings"],
            image=image,
            probe_source=args["probe_source"],
            modules=args["modules"],
            module_hashes=args["module_hashes"],
            approval=args["approvals"]["COMPILE"],
            review_sha256="a" * 64,
            backend=backend,
            audit=lambda event: None,
            now=args["now"],
            deadline=1800,
            clock=lambda: 0,
        )
    assert not backend.calls
