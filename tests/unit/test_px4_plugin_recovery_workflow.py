"""The real recovery orchestration with inert Docker I/O and filesystem exports."""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4InstalledImage,
)
from adaptive_agent_harness.contracts.px4_runtime_bundle import PX4RuntimeBundle
from adaptive_agent_harness.porting.px4_plugin_recovery import (
    PLUGIN_FILES,
    PLUGIN_TARGETS,
    SUPPORT_FILE,
)
from adaptive_agent_harness.runtime.px4_plugin_recovery import (
    plugin_recovery_subject,
    recover_plugin_artifacts,
)


@pytest.fixture
def case(tmp_path):
    bindings = PX4BuildBindings(
        run_id=uuid4(),
        base_digest="sha256:" + "1" * 64,
        package_lock_sha256="2" * 64,
        recipe_sha256="3" * 64,
        probe_sha256="4" * 64,
        source_manifest_sha256="5" * 64,
        policy_sha256="6" * 64,
    )
    image = PX4InstalledImage(
        run_id=uuid4(),
        image_id="sha256:" + "7" * 64,
        base_digest=bindings.base_digest,
        package_lock_sha256=bindings.package_lock_sha256,
        recipe_sha256=bindings.recipe_sha256,
        installation_receipt_sha256="8" * 64,
        installed_status_sha256="9" * 64,
        rootfs_diff_ids=("sha256:" + "a" * 64,),
    )
    bundle_template = PX4RuntimeBundle(
        installed_image_id=image.image_id,
        build_receipt_sha256="f" * 64,
        firmware_commit="c" * 40,
        files=(),
        required_plugins=PLUGIN_FILES,
    )
    approval = IntegrationApproval(
        action=IntegrationAction.BUILD,
        subject_sha256=plugin_recovery_subject(bindings, image, bundle_template),
        approved_by="unit fixture",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        status="APPROVED",
        review_sha256="b" * 64,
    )
    raw = bytearray(20)
    raw[:6] = b"\x7fELF\x02\x01"
    raw[16:18] = (3).to_bytes(2, "little")
    raw[18:20] = (62).to_bytes(2, "little")
    raw = bytes(raw)
    controls = {
        "build_error": False,
        "tamper": False,
        "audit_error": False,
        "running": False,
        "stop_error": False,
    }
    records = {
        n: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for n in (*PLUGIN_FILES, SUPPORT_FILE)
    }
    events = []

    class Backend:
        output = tmp_path
        _docker = ["docker"]
        owned = []
        removed = False
        signals = []

        def reuse_installed_image(self, *args):
            pass

        def _name(self, phase):
            return "owned"

        def _run(self, *args):
            self.owned = ["compile"]
            if controls["build_error"]:
                raise RuntimeError("original build error")
            evidence = self.output / "compile/evidence"
            evidence.mkdir(parents=True)
            (evidence / "build-receipt.json").write_text(
                json.dumps(
                    {
                        "status": "PLUGIN_ONLY_COMPLETED_PENDING_EXPORT",
                        "PX4_compiles": 0,
                        "dependency_graph": {n: [] for n in PLUGIN_TARGETS},
                        "plugin_files": records,
                    }
                )
            )

        def _call(self, label, argv, deadline):
            if label == "plugin-export":
                from pathlib import Path

                Path(argv[-1]).write_bytes(b"wrong" if controls["tamper"] else raw)
            if label in ("cleanup-stop", "cleanup-kill"):
                self.signals.append(label)
                if label == "cleanup-stop" and controls["stop_error"]:
                    raise RuntimeError("TERM failed")
                controls["running"] = False
            return b"owned"

        def _inspect(self, *args):
            return {
                "Id": "c" * 64,
                "State": {"Running": controls["running"], "Pid": 1 if controls["running"] else 0},
            }

        def cleanup(self, deadline):
            self.removed = True

    backend = Backend()
    backend.bundle_template = bundle_template

    def audit(value):
        if controls["audit_error"] and value["kind"] == "PLUGIN_EXPORT_VERIFIED":
            raise OSError("audit write failed")
        events.append(value)

    def run(**kwargs):
        return recover_plugin_artifacts(
            backend=backend,
            bindings=bindings,
            image=image,
            approval=kwargs.pop("approval", approval),
            review_sha256="b" * 64,
            audit=audit,
            deadline=time.monotonic() + 1800,
            retention_until=datetime.now(UTC) + timedelta(minutes=30),
            bundle_template=kwargs.pop("bundle_template", bundle_template),
            **kwargs,
        )

    return backend, approval, controls, run


def test_remove_only_after_valid_export_and_audit(case):
    backend, _, _, run = case
    result = run()
    assert result["status"] == "GAZEBO_PLUGIN_ARTIFACTS_VERIFIED"
    assert len(result["exports"]) == 7 and backend.removed
    assert (backend.output / "plugin-export-receipt.json").exists()
    assert (backend.output / "runtime-manifest.json").exists()
    assert result["full_PX4_compilations"] == result["APT_installations"] == 0


@pytest.mark.parametrize("failure", ["build_error", "tamper", "audit_error"])
def test_failed_build_or_export_is_preserved_not_removed(case, failure):
    backend, _, controls, run = case
    controls[failure] = True
    result = run()
    assert result["status"] == "FAILED" and result["first_failure"]
    assert not backend.removed
    assert result["cleanup"] == "PRESERVED_STOPPED_UNTIL_REVIEWED_EXPIRY"
    assert (backend.output / "stopped-plugin-checkpoint.json").exists()


def test_receipt_fsync_failure_preserves_outputs(case, monkeypatch):
    backend, _, _, run = case
    import adaptive_agent_harness.runtime.px4_plugin_recovery as module

    original = module.os.fsync
    calls = 0

    def failing(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("receipt fsync failed")
        original(fd)

    monkeypatch.setattr(module.os, "fsync", failing)
    result = run()
    assert "receipt fsync failed" in result["first_failure"]["reason"]
    assert not backend.removed


def test_running_owned_failure_stopped_before_preservation(case):
    backend, _, controls, run = case
    controls.update(build_error=True, running=True, stop_error=True)
    result = run()
    assert backend.signals == ["cleanup-stop", "cleanup-kill"]
    assert result["cleanup"] == "PRESERVED_STOPPED_UNTIL_REVIEWED_EXPIRY"
    assert not backend.removed


def test_runtime_template_change_requires_a_new_scope(case):
    backend, _, _, run = case
    changed = backend.bundle_template.model_copy(update={"four_message_definitions_verified": True})
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        run(bundle_template=changed)
    assert not backend.owned and not backend.removed


@pytest.mark.parametrize("mutation", ["expired", "missing", "scope", "review"])
def test_approval_failure_dispatches_nothing(case, mutation):
    backend, approval, _, run = case
    updates = {
        "expired": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
        "missing": {"status": "REQUESTED"},
        "scope": {"subject_sha256": "d" * 64},
        "review": {"review_sha256": "e" * 64},
    }[mutation]
    with pytest.raises(ValueError):
        run(approval=approval.model_copy(update=updates))
    assert not backend.owned and not backend.removed
