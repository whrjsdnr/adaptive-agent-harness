"""Inert static-contract fixtures; no real LLVM policy exception is activated."""

import copy
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from adaptive_agent_harness.porting.arm64_debs import compare_native_symbols, parse_readelf_symbols
from adaptive_agent_harness.porting.arm64_rpath import (
    LLVM_DEB_SHA,
    LLVM_ELF_SHA,
    LLVM_MEMBER,
    accept_llvm_runpath,
    llvm_runpath_subject,
)


@pytest.fixture
def llvm():
    dynamic = {
        "status": "STATIC_PARSED",
        "machine": 183,
        "rpath": [],
        "runpath": ["$ORIGIN/../lib"],
        "soname": "libLLVM.so.19.1",
        "needed": [
            "libffi.so.8",
            "libedit.so.2",
            "libm.so.6",
            "libz3.so.4",
            "libz.so.1",
            "libzstd.so.1",
            "libxml2.so.2",
            "libstdc++.so.6",
            "libgcc_s.so.1",
            "libc.so.6",
            "ld-linux-aarch64.so.1",
        ],
    }
    directory = {"kind": "directory", "uid": 0, "gid": 0, "mode": 0o755}
    regular = {"kind": "regular", "uid": 0, "gid": 0, "mode": 0o644}
    entries = {p: dict(directory) for p in ("usr", "usr/lib", "usr/lib/aarch64-linux-gnu")}
    entries[LLVM_MEMBER] = {**regular, "sha256": LLVM_ELF_SHA}
    entries["usr/lib/aarch64-linux-gnu/libLLVM-19.so"] = {
        "kind": "symlink",
        "uid": 0,
        "gid": 0,
        "mode": 0o777,
        "target": "libLLVM.so.19.1",
    }
    for name in dynamic["needed"]:
        entries["usr/lib/aarch64-linux-gnu/" + name] = {
            **regular,
            "sha256": "1" * 64,
            "elf": {"machine": 183, "soname": name},
        }
    return dynamic, entries


def subject(llvm):
    return llvm_runpath_subject(LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA, *llvm)


def test_exact_virtual_exception_does_not_grant_loader_or_mount(llvm):
    review = subject(llvm)
    assert review["resolved_relative_directory"] == "usr/lib/lib"
    assert len(review["providers"]) == 11 and len(review["aliases"]) == 1
    assert review["runtime_loading_authorized"] is False
    assert review["mount_authorized"] is False
    parsed = accept_llvm_runpath(LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA, *llvm, review)
    assert parsed["runpath"] == ["$ORIGIN/../lib"]


@pytest.mark.parametrize("value", ["$ORIGIN", "$ORIGIN/../../..", "/tmp", "$ORIGIN/../lib:/tmp"])
def test_other_search_paths_cannot_inherit_exception(llvm, value):
    llvm[0]["runpath"] = [value]
    with pytest.raises(ValueError, match="DYNAMIC_SCOPE"):
        subject(llvm)


@pytest.mark.parametrize("field", ["deb", "elf", "path"])
def test_wrong_archive_file_or_member_rejected(llvm, field):
    args = [LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA]
    args[{"deb": 0, "path": 1, "elf": 2}[field]] = "unexpected"
    with pytest.raises(ValueError, match="ARTIFACT_SCOPE"):
        llvm_runpath_subject(*args, *llvm)


@pytest.mark.parametrize(
    "change",
    [
        "writable",
        "owner",
        "symlink_parent",
        "present_search_dir",
        "hardlink_alias",
        "missing_provider",
        "x86_provider",
    ],
)
def test_unsafe_virtual_layout_or_missing_supplier_blocks_review(llvm, change):
    entries = llvm[1]
    parent = entries["usr/lib"]
    if change == "writable":
        parent["mode"] = 0o777
    elif change == "owner":
        parent["uid"] = 1000
    elif change == "symlink_parent":
        parent.update(kind="symlink", target="/tmp")
    elif change == "present_search_dir":
        entries["usr/lib/lib"] = dict(parent)
    elif change == "hardlink_alias":
        entries["usr/lib/other"] = {"kind": "hardlink", "target": LLVM_MEMBER}
    elif change == "missing_provider":
        del entries["usr/lib/aarch64-linux-gnu/libm.so.6"]
    elif change == "x86_provider":
        entries["usr/lib/aarch64-linux-gnu/libm.so.6"]["elf"]["machine"] = 62
    with pytest.raises(ValueError):
        subject(llvm)


def test_approval_is_bound_to_entire_inventory_environment_and_purpose(llvm):
    approval = subject(llvm)
    for key, value in (
        ("environment", "x86"),
        ("runtime_loading_authorized", True),
        ("rootfs_inventory_sha256", "0" * 64),
    ):
        bad = {**approval, key: value}
        with pytest.raises(ValueError, match="APPROVAL_SCOPE"):
            accept_llvm_runpath(LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA, *llvm, bad)
    modified = copy.deepcopy(llvm)
    modified[1]["usr/lib"]["mode"] = 0o750  # Safe, but different exact approved bytes/metadata.
    with pytest.raises(ValueError, match="APPROVAL_SCOPE"):
        accept_llvm_runpath(LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA, *modified, approval)


def test_version_definitions_requirements_and_weak_symbols_are_distinct():
    text = """Symbol table '.dynsym' contains 3 entries:
 1: 0000000000000000 0 FUNC GLOBAL DEFAULT UND memcpy@GLIBC_2.17 (2)
 2: 0000000000000010 4 FUNC GLOBAL DEFAULT 12 exported@@LIB_1.0
 3: 0000000000000000 0 NOTYPE WEAK DEFAULT UND optional
Version definition section '.gnu.version_d':
 0x0000: Rev: 1 Flags: none Index: 2 Cnt: 1 Name: LIB_1.0
Version needs section '.gnu.version_r':
 0x0000: Version: 1 File: libc.so.6 Cnt: 1
 0x0010: Name: GLIBC_2.17 Flags: none Version: 2
"""
    proof = parse_readelf_symbols(text)
    assert proof["version_definitions"] == ["LIB_1.0"]
    assert proof["version_requirements"] == {"libc.so.6": ["GLIBC_2.17"]}
    assert proof["exported_symbols"] == ["exported@LIB_1.0"]
    assert proof["undefined_symbols"][-1] == {"name": "optional", "weak": True}
    assert proof["runtime_loading_verified"] is False


def test_version_requirement_without_supplier_is_not_accepted():
    with pytest.raises(ValueError, match="PROVIDER_MISSING"):
        parse_readelf_symbols(
            "Version needs section '.gnu.version_r':\n Name: GLIBC_2.17 Flags: none Version: 2"
        )


def test_versioned_symbol_must_match_declared_provider_not_unrelated_export():
    consumer = {
        "undefined_symbols": [{"name": "f@V1", "weak": False, "version_index": "2"}],
        "exported_symbols": [],
        "default_exported_symbols": [],
        "version_index_providers": {"2": "declared.so"},
    }
    other = {
        "undefined_symbols": [],
        "exported_symbols": ["f@V1"],
        "default_exported_symbols": ["f"],
        "version_index_providers": {},
    }
    empty = {**other, "exported_symbols": [], "default_exported_symbols": []}
    proofs = {"app": consumer, "declared": empty, "unrelated": other}
    edges = [{"consumer": "app", "needed": "declared.so", "candidates": ["declared"]}]
    result = compare_native_symbols(proofs, edges)
    assert next(r for r in result if r["consumer"] == "app")["missing_export_candidates"] == [
        "f@V1"
    ]
    proofs["declared"] = other
    assert not next(r for r in compare_native_symbols(proofs, edges) if r["consumer"] == "app")[
        "missing_export_candidates"
    ]


@pytest.mark.parametrize(
    "change", ["requested", "expired", "other_review", "missing_action", "network_action"]
)
def test_static_review_requires_exact_external_grants(change):
    from scripts.verify_arm64_system_recovery import verify_grants

    from adaptive_agent_harness.contracts.integration import IntegrationApproval

    expiry = datetime.now(UTC) + timedelta(hours=1)
    review = {"scope": {"expires_at": expiry.isoformat()}, "scope_sha256": "a" * 64}
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256="a" * 64,
            approved_by="OFFLINE_FIXTURE_ONLY",
            expires_at=expiry,
            status="APPROVED",
            review_sha256="b" * 64,
        ).model_dump(mode="json")
        for a in ("SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT")
    ]
    if change == "requested":
        grants[0]["status"] = "REQUESTED"
    elif change == "expired":
        grants[0]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    elif change == "other_review":
        grants[0]["review_sha256"] = "c" * 64
    elif change == "missing_action":
        grants.pop()
    elif change == "network_action":
        grants[0]["action"] = "CONNECT_NETWORK"
    with pytest.raises(ValueError):
        verify_grants(review, "b" * 64, grants)


def test_static_receipt_detects_tampered_ledger_after_checkpoint(tmp_path):
    from scripts import vision_dependency_metadata as session
    from scripts.verify_arm64_system_recovery import restore

    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit

    identity = {"session_id": str(uuid4()), "run_id": str(uuid4()), "review_sha256": "a" * 64}
    sink = PersistentAttemptAudit(tmp_path / "audit.sqlite3")
    sink([{"kind": "OFFLINE_FIXTURE", "audit_event_id": "fixture-1"}])
    checkpoint = sink.finish_storage()
    session.save(tmp_path, "claim.json", identity)
    session.save(
        tmp_path, "ledger.json", {**identity, "static_attempts_used": 1, "status": "HALTED"}
    )
    evidence = {
        p.name: session.sha(p)
        for p in tmp_path.iterdir()
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))
    }
    session.save(
        tmp_path,
        "receipt.json",
        {
            **identity,
            "checkpoint": checkpoint,
            "pending_queue": 0,
            "audit_events": 1,
            "evidence_sha256": evidence,
        },
    )
    assert restore(tmp_path)["audit"]["events"] == 1
    ledger = json.loads((tmp_path / "ledger.json").read_text())
    ledger["static_attempts_used"] = 0
    (tmp_path / "ledger.json").write_text(json.dumps(ledger))
    with pytest.raises(ValueError, match="EVIDENCE_CHANGED"):
        restore(tmp_path)


@pytest.mark.parametrize("failure_stage", ["missing_input", "early_resource"])
def test_static_first_failure_consumes_attempt_and_preserves_halt(
    tmp_path, monkeypatch, failure_stage
):
    from types import SimpleNamespace

    from scripts import verify_arm64_system_recovery as runner

    root = tmp_path / "execution"
    scope = {
        "execution_root": str(root),
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "artifacts": [{"package": "fixture"}],
    }
    review = {"scope": scope, "scope_sha256": "a" * 64}
    monkeypatch.setattr(runner, "validate", lambda *_args: review)
    metadata_calls = []
    monkeypatch.setattr(
        runner.acquisition, "recheck_metadata", lambda *_args: metadata_calls.append(True)
    )

    class Observer:
        samples = []

        def __init__(self, *_args):
            pass

        def check(self):
            if failure_stage == "early_resource":
                raise ValueError("FIXTURE_EARLY_RESOURCE_PROTECTION")

    monkeypatch.setattr(runner.acquisition, "Transport", Observer)
    # Fail after the durable reservation but before any native/policy inspection.
    original_read = runner.read_json

    def missing(path):
        if path.name == "rootfs-static-inventory.json":
            raise ValueError("FIXTURE_MISSING_STATIC_INPUT")
        return original_read(path)

    monkeypatch.setattr(runner, "read_json", missing)

    def restore_child(argv, **_kwargs):
        return SimpleNamespace(returncode=0, stdout=json.dumps(runner.restore(root)), stderr="")

    monkeypatch.setattr(runner.subprocess, "run", restore_child)
    result = runner.execute(tmp_path / "review.json", "b" * 64, [])
    assert result["status"] == "HALTED" and result["static_attempts"] == 1
    assert result["requests"] == 0
    if failure_stage == "early_resource":
        assert "FIXTURE_EARLY_RESOURCE" in result["failure"]["reason"]
        assert metadata_calls == []
    else:
        assert "FIXTURE_MISSING" in result["failure"]["reason"]
        assert metadata_calls == [True]
    assert runner.restore(root)["audit"]["events"] == 2
    assert json.loads((root / "reservation.json").read_text())["static_attempts_used"] == 1
    with pytest.raises(FileExistsError):
        runner.execute(tmp_path / "review.json", "b" * 64, [])
