"""R7 target bindings fail closed without granting execution or trusting host ABI."""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError
from scripts.prepare_arm64_runtime import verify_snapshot, verify_virtual_binding

from adaptive_agent_harness.contracts.arm64 import Arm64LockPreparation
from adaptive_agent_harness.porting.arm64_closure import (
    ARM64_ROOTS,
    dependency_lock_preparation,
    native_search_requirements,
)
from adaptive_agent_harness.porting.arm64_readiness import binfmt_observation


def reports():
    rows = []
    for name, version in ARM64_ROOTS:
        rows.append(
            {
                "artifact": {
                    "name": name,
                    "version": version,
                    "filename": f"{name.replace('-', '_')}-{version}-cp312-cp312-manylinux_2_17_aarch64.whl",
                    "sha256": "a" * 64,
                    "size_bytes": 10,
                    "metadata_sha256": "b" * 64,
                },
                "record": {"record_valid": True},
                "requirements": [],
                "requires_python": ">=3.9",
                "static_artifact_verified": True,
                "native_files": [
                    {
                        "path": "fixture.so",
                        "elf": {
                            "machine": 183,
                            "status": "STATIC_PARSED",
                            "needed": ["libc.so.6"],
                            "soname": None,
                        },
                    }
                ],
            }
        )
    pandas = next(r for r in rows if r["artifact"]["name"] == "pandas")
    pandas.update(
        artifact_form="PANDAS_RUNTIME_PROJECTION",
        projection_scope={
            "files": 396,
            "source_wheel_sha256": "a" * 64,
            "payload_sha256": "c" * 64,
        },
    )
    return rows


def pure():
    return {
        "name": "fixture",
        "version": "1",
        "architecture": "pure_python",
        "artifact_sha256": "d" * 64,
        "digest_kind": "FILE_INVENTORY_MANIFEST_SHA256",
        "requires_python": None,
        "supplier": "source",
        "source": "inventory.json",
        "metadata_sha256": "e" * 64,
        "content_policy": "BLOCKED",
        "static_scope": "HISTORICAL_ONLY",
    }


def prepare(rows=None, bindings=()):
    return dependency_lock_preparation(
        tuple(reports() if rows is None else rows),
        tuple(bindings),
        {"status": "SATISFIABLE", "reasons": []},
        {"ARM64_base_image_digest": None},
    )


def test_complete_static_inventory_never_inherits_runtime_approval():
    r = prepare(bindings=[pure()])
    assert not r.dependency_lock_verified and not r.runtime_verified
    assert "CONTENT_POLICY_REVIEW_REQUIRED:fixture" in r.blockers
    assert "REQUIRES_PYTHON_UNKNOWN:fixture" in r.blockers
    assert all(p.reuse_approval == "REQUIRED_FOR_ARM64_RUNTIME" for p in r.packages)
    assert (
        next(p for p in r.packages if p.name == "pandas").projection_scope["payload_sha256"]
        == "c" * 64
    )
    assert Arm64LockPreparation.model_validate_json(r.model_dump_json()) == r
    with pytest.raises(ValidationError):
        Arm64LockPreparation.model_validate({**r.model_dump(), "runtime_verified": True})


@pytest.mark.parametrize(
    "mutation",
    ["missing", "duplicate", "unverified", "RECORD", "x86", "cp310", "machine", "projection"],
)
def test_corrupt_or_wrong_target_acquisition_cannot_be_promoted(mutation):
    rows = reports()
    if mutation == "missing":
        rows.pop()
    if mutation == "duplicate":
        rows.append(deepcopy(rows[0]))
    if mutation == "unverified":
        rows[0]["static_artifact_verified"] = False
    if mutation == "RECORD":
        rows[0]["record"]["record_valid"] = False
    if mutation == "x86":
        rows[0]["artifact"]["filename"] = rows[0]["artifact"]["filename"].replace(
            "aarch64", "x86_64"
        )
    if mutation == "machine":
        rows[0]["native_files"][0]["elf"]["machine"] = 62
    if mutation == "cp310":
        rows[0]["artifact"]["filename"] = rows[0]["artifact"]["filename"].replace("cp312", "cp310")
    if mutation == "projection":
        next(r for r in rows if r["artifact"]["name"] == "pandas")["projection_scope"][
            "source_wheel_sha256"
        ] = "f" * 64
    with pytest.raises(ValueError):
        prepare(rows)


def test_python_incompatibility_and_duplicate_bindings_are_explicit():
    row = pure()
    row["requires_python"] = ">=3.13"
    assert "REQUIRES_PYTHON_INCOMPATIBLE:fixture" in prepare(bindings=[row]).blockers
    with pytest.raises(ValueError, match="DUPLICATE"):
        prepare(bindings=[row, row])


def test_soname_catalog_is_not_linker_success_or_glibc_symbol_proof():
    rows = reports()
    rows[0]["native_files"][0]["elf"]["soname"] = "shared.so"
    rows[1]["native_files"][0]["elf"]["soname"] = "shared.so"
    rows[2]["native_files"][0]["elf"]["needed"].append("shared.so")
    result = native_search_requirements(tuple(rows))
    assert result["ambiguous_sonames"] == ["shared.so"]
    assert result["external_sonames"] == ["libc.so.6"]
    assert result["declared_manylinux_minimum_per_wheel"]["numpy"] == [2, 17]
    assert result["actual_loading"] == "NOT_RUN"
    assert any(
        r["status"] == "CATALOG_CANDIDATE_NOT_LOADER_VERIFIED" for r in result["dependencies"]
    )


@pytest.mark.parametrize("mutation", ["hash", "size", "native", "missing"])
def test_virtual_source_inventory_does_not_accept_modified_or_native_files(mutation):
    binding = {"files": {"p.py": {"sha256": "a", "bytes": 1, "elf": None}}}
    entries = {"p.py": {"sha256": "a", "size": 1, "kind": "regular"}}
    checked = {"p.py": {"sha256": "a", "bytes": 1}}
    verify_virtual_binding(binding, entries, checked)
    if mutation == "hash":
        entries["p.py"]["sha256"] = "b"
    if mutation == "size":
        checked["p.py"]["bytes"] = 2
    if mutation == "native":
        binding["files"]["p.py"]["elf"] = {"machine": 62}
    if mutation == "missing":
        entries.clear()
    with pytest.raises(ValueError):
        verify_virtual_binding(binding, entries, checked)


def test_snapshot_index_cannot_escape_output(tmp_path):
    from scripts.vision_dependency_metadata import sha

    p = tmp_path / "live-final-report.json"
    p.write_text(json.dumps({"evidence_sha256": {"../outside": "a" * 64}}))
    with pytest.raises(ValueError, match="SNAPSHOT_PATH"):
        verify_snapshot(tmp_path, sha(p))


def test_generic_binfmt_support_is_not_arm_registration(tmp_path):
    (tmp_path / "status").write_text("enabled")
    (tmp_path / "python").write_text("interpreter /usr/bin/python3.12")
    result = binfmt_observation(tmp_path)
    assert not result["arm64_registration_observed"] and not result["emulator_executed"]
    (tmp_path / "qemu-aarch64").write_text("enabled\ninterpreter /usr/bin/qemu-aarch64-static")
    assert binfmt_observation(tmp_path)["arm64_registration_observed"]


def test_manager_reuses_resolver_for_pure_reports_but_rejects_x86_native(monkeypatch):
    from adaptive_agent_harness.porting.manager import PortingManager

    manager = PortingManager()
    captured = []
    monkeypatch.setattr(
        manager,
        "review_arm64_artifact_closure",
        lambda r: (
            captured.extend(r)
            or {"target_reconciliation": {"status": "UNKNOWN", "reasons": ["fixture"]}}
        ),
    )
    pure_report = deepcopy(reports()[0])
    pure_report["artifact"]["filename"] = "contourpy-1.3.3-py3-none-any.whl"
    pure_report["native_files"] = []
    result = manager.prepare_arm64_dependency_lock(
        tuple(reports()), (), {}, pure_reports=(pure_report,)
    )
    assert len(captured) == 10 and not result["dependency_lock_verified"]
    pure_report["native_files"] = [{"elf": {"machine": 62}}]
    with pytest.raises(ValueError, match="PURE_REPORT"):
        manager.prepare_arm64_dependency_lock(tuple(reports()), (), {}, pure_reports=(pure_report,))
