"""Safe-path loader and guest mount/identity gates, without Docker or commands."""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from scripts import bridge_runtime_guest as guest
from scripts import run_bridge_runtime_review as controller


@pytest.fixture
def support(tmp_path, monkeypatch):
    directory = tmp_path / "support"
    directory.mkdir()
    module = directory / "bridge_guest_helpers.py"
    module.write_bytes(b"VALUE = 42\n")
    module.chmod(0o444)
    contract = directory / "bridge-loader-contract.json"
    contract.write_text(
        json.dumps(
            {
                "helper_sha256": hashlib.sha256(module.read_bytes()).hexdigest(),
                "intent": "IMPORT_PREFLIGHT",
            }
        )
    )
    contract.chmod(0o444)
    directory.chmod(0o555)
    monkeypatch.setattr(guest, "__file__", str(directory / "bridge_stage.py"))
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    yield directory
    directory.chmod(0o755)


def test_loader_uses_verified_bytes_not_cwd_or_search_path(support, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = list(sys.path)
    assert str(support) not in sys.path
    module = guest.load_guest_helpers()
    assert module.VALUE == 42 and module.__file__ == str(support / "bridge_guest_helpers.py")
    assert sys.path == original and os.environ["PYTHONSAFEPATH"] == "1"


@pytest.mark.parametrize(
    "mutation", ["missing", "symlink", "hardlink", "mode", "hash", "directory"]
)
def test_helper_file_contract_failures(support, mutation, tmp_path):
    p = support / "bridge_guest_helpers.py"
    support.chmod(0o755)
    if mutation == "missing":
        p.unlink()
    elif mutation == "symlink":
        target = tmp_path / "outside.py"
        target.write_bytes(p.read_bytes())
        p.unlink()
        p.symlink_to(target)
    elif mutation == "hardlink":
        os.link(p, tmp_path / "hardlink.py")
    elif mutation == "mode":
        p.chmod(0o644)
    elif mutation == "hash":
        p.chmod(0o644)
        p.write_bytes(b"VALUE = 99\n")
        p.chmod(0o444)
    support.chmod(0o700 if mutation == "directory" else 0o555)
    with pytest.raises((ValueError, OSError)):
        guest.load_guest_helpers()


def mounts(*, root="rw", support="ro", repository="ro", support_path="/opt/harness"):
    return f"1 0 0:1 / / {root} - overlay overlay rw\n2 1 0:2 / {support_path} {support} - ext4 disk rw\n3 1 0:2 / /opt/bridge-repository {repository} - ext4 disk rw\n"


def test_same_install_rootfs_and_readonly_mount_contract():
    guest.validate_mount_contract(mounts(), "install")
    guest.validate_mount_contract(mounts(root="ro"), "abi")


@pytest.mark.parametrize(
    "kwargs", [{"root": "ro"}, {"support": "rw"}, {"repository": "rw"}, {"support_path": "/wrong"}]
)
def test_mount_or_rootfs_mismatch_blocks_install(kwargs):
    with pytest.raises(ValueError):
        guest.validate_mount_contract(mounts(**kwargs), "install")


@pytest.mark.parametrize("uid,gid,safe", [(65532, 65532, "1"), (0, 65532, "1"), (0, 0, "0")])
def test_preflight_rejects_wrong_identity_or_disabled_safe_path(monkeypatch, uid, gid, safe):
    from types import SimpleNamespace

    monkeypatch.setattr(guest, "sys", SimpleNamespace(flags=SimpleNamespace(safe_path=True)))
    monkeypatch.setattr(os, "geteuid", lambda: uid)
    monkeypatch.setattr(os, "getegid", lambda: gid)
    monkeypatch.setenv("PYTHONSAFEPATH", safe)
    with pytest.raises(ValueError):
        guest.import_preflight("install", {})


def test_execution_controller_has_no_dispatch_on_import():
    assert callable(controller.main)


def test_requested_grants_fail_before_docker_or_new_execution(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationApproval

    scope = {
        "execution_root": str(tmp_path / "execution"),
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "acquisition": {"requests_maximum": 0},
    }
    review = {"scope": scope, "scope_sha256": content_hash(scope)}
    grants = [
        IntegrationApproval(
            action=action,
            subject_sha256=review["scope_sha256"],
            approved_by="fixture",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
            review_sha256="a" * 64,
        ).model_dump(mode="json")
        for action in [
            "SESSION_OPEN",
            "INSTALL_ENVIRONMENT",
            "BUILD_IMAGE",
            "INVOKE_TOOL",
            "TERMINATE_AGENT",
        ]
    ]
    monkeypatch.setattr(controller, "validate_review", lambda *args: review)
    path = tmp_path / "grants.json"
    path.write_text(json.dumps({"review_sha256": "a" * 64, "grants": grants}))
    with pytest.raises(ValueError):
        controller.main(tmp_path / "review.json", "a" * 64, path)
    assert not Path(scope["execution_root"]).exists()


def test_cwd_shadow_module_is_not_executed(support, tmp_path, monkeypatch):
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    (shadow / "bridge_guest_helpers.py").write_text('raise RuntimeError("unreviewed shadow")\n')
    monkeypatch.syspath_prepend(str(shadow))
    monkeypatch.chdir(shadow)
    before = list(sys.path)
    assert guest.load_guest_helpers().VALUE == 42
    assert sys.path == before


def test_permission_failure_never_falls_back_to_search_path(support, monkeypatch):
    original = os.open

    def denied(path, *args, **kwargs):
        if str(path).endswith("bridge_guest_helpers.py"):
            raise PermissionError("fixture DAC denial")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", denied)
    with pytest.raises(PermissionError):
        guest.load_guest_helpers()


def test_approved_but_wrong_recovery_scope_cannot_query_docker(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationApproval

    expiry = datetime.now(UTC) + timedelta(hours=1)
    scope = {
        "execution_root": str(tmp_path / "execution"),
        "expires_at": expiry.isoformat(),
        "acquisition": {"requests_maximum": 0, "download_bytes_maximum": 0},
        "operation": "UNREVIEWED_MODE",
        "reuse": {"source_dir": str(tmp_path)},
    }
    review = {"scope": scope, "scope_sha256": content_hash(scope)}
    grants = [
        IntegrationApproval(
            action=action,
            subject_sha256=review["scope_sha256"],
            approved_by="fixture",
            expires_at=expiry,
            status="APPROVED",
            review_sha256="a" * 64,
        ).model_dump(mode="json")
        for action in [
            "SESSION_OPEN",
            "INSTALL_ENVIRONMENT",
            "BUILD_IMAGE",
            "INVOKE_TOOL",
            "TERMINATE_AGENT",
        ]
    ]
    monkeypatch.setattr(controller, "validate_review", lambda *args: review)
    path = tmp_path / "grants.json"
    path.write_text(json.dumps({"review_sha256": "a" * 64, "grants": grants}))
    with pytest.raises(ValueError, match="ZERO_NETWORK_RECOVERY_SCOPE_REQUIRED"):
        controller.main(tmp_path / "review.json", "a" * 64, path)
    assert not Path(scope["execution_root"]).exists()
