"""Offline execution-input boundaries; no Docker, Agent or payload imports."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts import vision_standalone_guest as guest

from adaptive_agent_harness.porting.vision_standalone_review import (
    IMAGE,
    LOCK_SHA256,
    SEALED_LIBRARY_PATH,
    acceptance_gate,
    digest,
    execution_command,
    save_once,
    seal_tree,
    stage_member,
    validate_review,
    verify_tree,
)


def test_sealed_loader_paths_are_exact_and_never_change_mount_permissions():
    scope = {
        "session_id": "fixture",
        "mounts": {},
        "sealed_standalone_execution": True,
        "native_library_path": SEALED_LIBRARY_PATH,
    }
    argv = execution_command(scope, "probe")
    assert "LD_LIBRARY_PATH=" + SEALED_LIBRARY_PATH in argv
    assert "none" == argv[argv.index("--network") + 1]
    assert "noexec" in argv[argv.index("--tmpfs") + 1]
    for unsafe in ("/tmp", SEALED_LIBRARY_PATH + ":", ".:" + SEALED_LIBRARY_PATH):
        with pytest.raises(ValueError, match="SEALED_LIBRARY_PATH_CHANGED"):
            execution_command({**scope, "native_library_path": unsafe}, "probe")


def test_byte_preserving_staging_and_readonly(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    raw = b"opaque unexecuted native bytes"
    row = stage_member(root, "pkg/native.so", raw, digest(raw))
    seal_tree(root)
    assert verify_tree(root, {"pkg/native.so": row})["bytes"] == len(raw)
    assert (root / "pkg/native.so").read_bytes() == raw
    with pytest.raises(FileExistsError):
        stage_member(root, "pkg/native.so", raw, digest(raw))


@pytest.mark.parametrize("name", ["../x", "/x", "a/../x", "a//b", "a\\b", "startup.pth"])
def test_staging_path_escape_and_startup_forbidden(tmp_path, name):
    with pytest.raises(ValueError, match="MEMBER_INVALID"):
        stage_member(tmp_path, name, b"abc", digest(b"abc"))


def test_hash_mismatch(tmp_path):
    with pytest.raises(ValueError, match="MEMBER_INVALID"):
        stage_member(tmp_path, "x", b"abc", "0" * 64)
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("attack", ["hardlink", "symlink", "replace", "chmod", "extra"])
def test_inventory_identity_and_links(tmp_path, attack):
    root = tmp_path / "runtime"
    root.mkdir()
    row = stage_member(root, "x", b"abc", digest(b"abc"))
    seal_tree(root)
    root.chmod(0o755)
    if attack == "hardlink":
        os.link(root / "x", tmp_path / "hardlink")
    elif attack == "symlink":
        (root / "x").unlink()
        (root / "x").symlink_to(tmp_path / "outside")
    elif attack == "replace":
        (root / "x").unlink()
        stage_member(root, "x", b"abc", digest(b"abc"))
    elif attack == "chmod":
        (root / "x").chmod(0o400)
    else:
        (root / "extra").write_bytes(b"extra")
    root.chmod(0o555)
    try:
        with pytest.raises((ValueError, OSError)):
            verify_tree(root, {"x": row})
    finally:
        # Only this newly created inert fixture directory: a dangling symlink
        # inside a sealed directory defeats pytest's read-only cleanup handler.
        # Production payload permissions and historical garbage stay untouched.
        root.chmod(0o755)


def scope(tmp_path):
    return {
        "session_id": "new-unused-id",
        "mounts": {str(tmp_path): "/opt/vision-runtime"},
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "execution_root": str(tmp_path / "execution"),
        "runtime_root": str(tmp_path / "runtime"),
        "support_root": str(tmp_path / "support"),
        "image_id": IMAGE,
        "static_lock_sha256": LOCK_SHA256,
    }


def test_command_retains_noexec_safe_path_and_readonly(tmp_path):
    argv = execution_command(scope(tmp_path), "agent")
    assert "--read-only" in argv
    assert "PYTHONSAFEPATH=1" in argv
    assert argv[argv.index("--entrypoint") + 1] == "/usr/bin/python3"
    assert "noexec" in argv[argv.index("--tmpfs") + 1]
    assert "readonly" in argv[argv.index("--mount") + 1]
    assert "--privileged" not in argv
    with pytest.raises(ValueError, match="PHASE_INVALID"):
        execution_command(scope(tmp_path), "camera")


def test_exact_review_expiry_and_spent_session(tmp_path):
    value = scope(tmp_path)
    for name in ("runtime", "support"):
        (tmp_path / name).mkdir()
        seal_tree(tmp_path / name)
    review = {
        "scope": value,
        "bound_files": {},
        "runtime_manifest": {},
        "support_manifest": {},
        "commands": {p: execution_command(value, p) for p in ("agent", "probe")},
    }
    path = tmp_path / "review.json"
    save_once(path, review)
    sha = digest(path.read_bytes())
    assert validate_review(path, sha)["scope"]["session_id"] == value["session_id"]
    with pytest.raises(ValueError, match="EXPIRED"):
        validate_review(path, sha, now=datetime.now(UTC) + timedelta(days=1))
    Path(value["execution_root"]).mkdir()
    with pytest.raises(ValueError, match="ALREADY_CLAIMED"):
        validate_review(path, sha)
    with pytest.raises(ValueError, match="SHA_CHANGED"):
        validate_review(path, "0" * 64)


def test_independent_stage_evidence_survives_later_failure(capsys):
    guest.record("import", ["import"], lambda: {"success": True})
    with pytest.raises(ValueError):
        guest.record("later", ["later"], lambda: (_ for _ in ()).throw(ValueError("failed")))
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["status"] == "PASS" and rows[0]["output_sha256"]
    assert rows[1]["status"] == "FAILED"


def test_collector_or_mock_alone_never_proves_execution():
    assert not acceptance_gate({"output_schema_valid": True, "processed_frames": 120})
    keys = (
        "runtime_dependencies_verified original_agent_verified input_accepted output_schema_valid "
        "real_process_exit_zero resource_limits_verified audit_committed queue_drained "
        "checkpoint_verified receipt_ledger_match separate_process_restore cleanup_verified "
        "output_hashes_verified"
    ).split()
    evidence = dict.fromkeys(keys, True) | {"processed_frames": 120, "mock_detection": False}
    assert acceptance_gate(evidence)
    for key in keys:
        assert not acceptance_gate(evidence | {key: False})
    assert not acceptance_gate(evidence | {"mock_detection": True})


def test_bounded_output_transfer_requires_host_collection(tmp_path):
    import base64

    from adaptive_agent_harness.porting.vision_standalone_review import restore_outputs

    raw = b'{"status":"completed"}'
    row = {
        "path": "runs/one/status.json",
        "base64": base64.b64encode(raw).decode(),
        "bytes": len(raw),
        "sha256": digest(raw),
    }
    result = restore_outputs(tmp_path / "restored", [row])
    assert result["files"][row["path"]] == row["sha256"]
    assert result["execution_verified"] is False
    for change in ({"path": "../escape"}, {"sha256": "0" * 64}, {"bytes": 0}):
        with pytest.raises(ValueError):
            restore_outputs(tmp_path / "rejected", [row | change])
    with pytest.raises(ValueError, match="OUTPUT_PATH"):
        restore_outputs(tmp_path / "duplicate", [row, row])
    assert not (tmp_path / "rejected").exists()


def test_explicit_support_loader_does_not_require_cwd_or_sys_path(tmp_path, monkeypatch):
    helper = tmp_path / "support.py"
    helper.write_bytes(b"value = 42\n")
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    monkeypatch.chdir(tmp_path.parent)
    module = guest.load_helper(helper, digest(helper.read_bytes()))
    assert module.value == 42
    with pytest.raises(ValueError, match="HELPER_CHANGED"):
        guest.load_helper(helper, "0" * 64)


def test_vision_authority_reuses_chain_preserves_pending_and_halt(tmp_path):
    from adaptive_agent_harness.runtime.vision_standalone import (
        VisionStandaloneAuthority,
        VisionStandaloneSessionPolicy,
    )

    now = datetime.now(UTC)
    policy = VisionStandaloneSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(seconds=1800),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
    )
    path = tmp_path / "session.sqlite"
    authority = VisionStandaloneAuthority(path, policy, create=True)
    with pytest.raises(ValueError, match="ACCEPTED_PROBE"):
        authority.reserve_phase("agent", rationale="initial", revision_sha256="c" * 64)
    run = authority.reserve_phase("probe", rationale="initial", revision_sha256="c" * 64)
    authority.close()
    authority = VisionStandaloneAuthority(path, policy)
    assert authority.snapshot()["used"] == 1
    with pytest.raises(ValueError, match="PENDING"):
        authority.reserve_phase("probe", rationale="again", revision_sha256="c" * 64)
    authority.settle_phase(run, "d" * 64, accepted=True)
    with pytest.raises(ValueError, match="ACCEPTED_PROBE"):
        authority.reserve_phase("agent", rationale="changed code", revision_sha256="e" * 64)
    run = authority.reserve_phase("agent", rationale="same code", revision_sha256="c" * 64)
    authority.settle_phase(run, "f" * 64, accepted=False, safety_failure="AUDIT")
    head = authority.snapshot()["head"]
    authority.close()
    authority = VisionStandaloneAuthority(path, policy)
    assert authority.snapshot()["head"] == head and authority.snapshot()["halted"]
    with pytest.raises(ValueError, match="STOPPED"):
        authority.reserve_phase("probe", rationale="forbidden", revision_sha256="c" * 64)
    authority.close()


def test_failed_attempts_consume_persistent_phase_budget(tmp_path):
    from adaptive_agent_harness.runtime.vision_standalone import (
        VisionStandaloneAuthority,
        VisionStandaloneSessionPolicy,
    )

    now = datetime.now(UTC)
    policy = VisionStandaloneSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(seconds=1800),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
    )
    authority = VisionStandaloneAuthority(tmp_path / "session.sqlite", policy, create=True)
    for _ in range(3):
        run = authority.reserve_phase(
            "probe", rationale="offline fixture", revision_sha256="c" * 64
        )
        authority.settle_phase(run, "d" * 64, accepted=False)
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        authority.reserve_phase("probe", rationale="no budget reset", revision_sha256="c" * 64)
    assert authority.snapshot()["chain_verified"]
    authority.close()


def test_requested_grants_are_not_execution_authority(tmp_path):
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.runtime.vision_standalone import approval_subjects, require_grants

    value = scope(tmp_path) | {"protocol": "VISION_STANDALONE_INTEGRATED_DEV_TEST_V1"}
    rows = [
        IntegrationApproval(
            action=action,
            subject_sha256=subject,
            approved_by="offline-fixture",
            review_sha256="a" * 64,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ).model_dump(mode="json")
        for action, subject in approval_subjects(value).items()
    ]
    with pytest.raises(ValueError, match="NOT_AUTHORIZED"):
        require_grants(value, "a" * 64, rows)
    approved = [row | {"status": "APPROVED"} for row in rows]
    require_grants(value, "a" * 64, approved)
    with pytest.raises(ValueError, match="NOT_AUTHORIZED"):
        require_grants(value, "b" * 64, approved)


def test_native_loader_records_actual_mapping_contract_without_fixture_execution(
    tmp_path, monkeypatch, capsys
):
    import ctypes
    from types import SimpleNamespace

    path = tmp_path / "native.so"
    path.write_bytes(b"inert test bytes")
    calls = []

    def command(argv, **kwargs):
        assert kwargs["timeout"] == 10
        return SimpleNamespace(
            returncode=0,
            stdout="ELF64 X86-64" if "readelf" in argv[0] else "libc => /lib/libc.so",
            stderr="",
        )

    monkeypatch.setattr(guest.subprocess, "run", command)
    monkeypatch.setattr(
        ctypes, "CDLL", lambda name, mode: calls.append((name, mode)) or SimpleNamespace(_handle=1)
    )
    result = guest.native_loader([str(path)])
    assert calls[0][0] == str(path)
    assert result[0]["dlopen"]["mapped"] is True
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1]["stage"] == "native-dlopen" and rows[-1]["output_sha256"]
