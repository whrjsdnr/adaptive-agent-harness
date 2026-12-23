"""Mock generation/export orchestration; no Docker or ROS import is used."""

import json
import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_build_checkpoint import (
    PX4BuildBindings,
    PX4InstalledImage,
)
from adaptive_agent_harness.porting.px4_plugin_recovery import PLUGIN_FILES
from adaptive_agent_harness.porting.px4_runtime_finalization import (
    MESSAGES,
    inspect_finalization_export,
    verify_finalized_runtime_tree,
)
from adaptive_agent_harness.runtime.px4_runtime_finalization import (
    finalization_subject,
    generate_runtime_artifacts,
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
    approval = IntegrationApproval(
        action=IntegrationAction.BUILD,
        subject_sha256=finalization_subject(bindings, image),
        approved_by="unit only",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        status="APPROVED",
        review_sha256="b" * 64,
    )
    tree = tmp_path / "guest-export"
    tree.mkdir()
    package = "px4_ros2/install/px4_msgs/"
    paths = [
        "runtime/bin/px4",
        "runtime/bin/MicroXRCEAgent",
        "runtime/bin/px4-alias.sh",
        "runtime/etc/init.d-posix/rcS",
        "runtime/etc/init.d-posix/airframes/4001_gz_x500",
        "runtime/lib/libOpticalFlow.so",
        package + "share/ament_index/resource_index/packages/px4_msgs",
        package + "share/px4_msgs/package.xml",
    ]
    paths += ["runtime/lib/" + n for n in PLUGIN_FILES]
    paths += [
        package + "lib/libpx4_msgs__rosidl_typesupport_" + n + ".so"
        for n in ("c", "cpp", "fastrtps_c", "fastrtps_cpp")
    ]
    import re

    for name in MESSAGES:
        paths += [
            package + "share/px4_msgs/msg/" + name + ".msg",
            package
            + "lib/python3.12/site-packages/px4_msgs/msg/_"
            + re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
            + ".py",
        ]
    elf = b"\x7fELF\x02\x01" + b"\x00" * 10 + (3).to_bytes(2, "little") + (62).to_bytes(2, "little")
    for n in paths:
        p = tree / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(
            elf
            if n.endswith(".so") or n in ("runtime/bin/px4", "runtime/bin/MicroXRCEAgent")
            else b"fixture"
        )
    (tree / "runtime/bin/px4-param").symlink_to("px4")
    inventory = verify_finalized_runtime_tree(tree, owner_uid=os.getuid())
    control = {
        "build_error": False,
        "tamper": False,
        "audit_error": False,
        "running": False,
        "term_error": False,
        "identity_changed": False,
    }
    output = tmp_path / "host"
    output.mkdir()
    events = []

    class Backend:
        owned = []
        _docker = ["docker"]
        removed = False
        signals = []

        def reuse_installed_image(self, *args):
            pass

        def _name(self, *args):
            return "owned"

        def _run(self, *args):
            self.owned = ["compile"]
            if control["build_error"]:
                raise RuntimeError("first generation failure")
            evidence = output / "compile/evidence"
            evidence.mkdir(parents=True)
            (evidence / "build-receipt.json").write_text(
                json.dumps(
                    {
                        "status": "RUNTIME_DATA_AND_TYPESUPPORT_GENERATED_PENDING_EXPORT",
                        "PX4_compiles": 0,
                        "plugin_compiles": 0,
                        "SITL_runs": 0,
                        "DDS_runs": 0,
                        "type_hashes": {
                            n: {"C": "RIHS01_" + "a" * 64, "CPP": "RIHS01_" + "a" * 64}
                            for n in MESSAGES
                        },
                        "export_inventory": inventory,
                    }
                )
            )

        def _call(self, label, argv, deadline):
            if label == "runtime-export":
                shutil.copytree(tree, output / "runtime-export", symlinks=True)
                if control["tamper"]:
                    (output / "runtime-export/runtime/bin/px4").write_bytes(b"changed")
            if label in ("cleanup-stop", "cleanup-kill"):
                self.signals.append(label)
                if label == "cleanup-stop" and control["term_error"]:
                    raise RuntimeError("TERM failed")
                control["running"] = False
            return b"owned"

        def _inspect(self, *args):
            return {
                "Id": ("d" if control["identity_changed"] and self.signals else "c") * 64,
                "State": {"Running": control["running"], "Pid": 1 if control["running"] else 0},
            }

        def cleanup(self, *args):
            assert (output / "runtime-export-manifest.json").is_file()
            assert any(e["kind"] == "RUNTIME_EXPORT_VERIFIED" for e in events)
            self.removed = True

        def audit(self, event):
            if control["audit_error"] and event["kind"] == "RUNTIME_EXPORT_VERIFIED":
                raise OSError("audit failed")
            events.append(event)

    backend = Backend()
    backend.output = output
    backend.bindings = bindings

    def run(**kw):
        return generate_runtime_artifacts(
            backend=backend,
            image=image,
            approval=kw.pop("approval", approval),
            review_sha256="b" * 64,
            deadline=time.monotonic() + 1800,
            retention_until=datetime.now(UTC) + timedelta(minutes=30),
            **kw,
        )

    return backend, approval, control, run, tree


def test_verified_export_audit_precedes_removal(case):
    backend, _, _, run, _ = case
    assert run()["status"] == "RUNTIME_GENERATED_ARTIFACTS_VERIFIED"
    assert backend.removed


@pytest.mark.parametrize("failure", ["build_error", "tamper", "audit_error"])
def test_failed_outputs_preserved_not_promoted(case, failure):
    backend, _, control, run, _ = case
    control[failure] = True
    result = run()
    assert result["status"] == "FAILED" and result["first_failure"]
    assert not backend.removed
    assert result["cleanup"] == "PRESERVED_STOPPED_UNTIL_REVIEWED_EXPIRY"


@pytest.mark.parametrize("change", ["missing", "expired", "scope"])
def test_unapproved_scope_never_dispatches(case, change):
    backend, approval, _, run, _ = case
    changes = {
        "missing": {"status": "REQUESTED"},
        "expired": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
        "scope": {"subject_sha256": "f" * 64},
    }
    with pytest.raises(ValueError):
        run(approval=approval.model_copy(update=changes[change]))
    assert not backend.owned


def test_term_then_kill_and_identity_change_block(case):
    backend, _, control, run, _ = case
    control.update(build_error=True, running=True, term_error=True, identity_changed=True)
    result = run()
    assert result["first_failure"]["reason"] == "first generation failure"
    assert result["cleanup_failure"]
    assert backend.signals == ["cleanup-stop"]


def test_host_missing_product_or_wrong_architecture_block(case):
    _, _, _, _, tree = case
    p = tree / "runtime/lib/libOpticalFlow.so"
    p.unlink()
    with pytest.raises(ValueError, match="MISSING"):
        verify_finalized_runtime_tree(tree, owner_uid=os.getuid())
    p.write_bytes(b"not ELF")
    with pytest.raises(ValueError, match="ELF"):
        verify_finalized_runtime_tree(tree, owner_uid=os.getuid())


def test_extra_file_changes_export_inventory(case):
    _, _, _, _, tree = case
    before = inspect_finalization_export(tree, owner_uid=os.getuid())
    (tree / "unexpected").write_bytes(b"x")
    after = inspect_finalization_export(tree, owner_uid=os.getuid())
    assert before != after
