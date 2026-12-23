"""Static SONAME joins must not grant loader success or foreign-architecture reuse."""

from copy import deepcopy

import pytest

from adaptive_agent_harness.porting.arm64_closure import (
    native_base_inventory,
    native_root_requirements,
)


def inputs():
    elf = {"status": "STATIC_PARSED", "machine": 183, "needed": [], "soname": "libc.so.6"}
    entries = {
        "usr": {"kind": "directory", "mode": 0o755},
        "usr/lib": {"kind": "directory", "mode": 0o755},
        "usr/lib/libc.so.6": {
            "kind": "regular",
            "mode": 0o644,
            "sha256": "a" * 64,
            "elf": elf,
        },
        "lib": {"kind": "symlink", "target": "usr/lib"},
    }
    report = {
        "artifact": {"name": "fixture", "sha256": "b" * 64},
        "native_files": [
            {
                "path": "fixture/native.so",
                "sha256": "c" * 64,
                "elf": {**elf, "soname": None, "needed": ["libc.so.6", "libxcb.so.1"]},
            }
        ],
    }
    return (report,), entries


def test_exact_soname_join_is_not_loader_symbol_or_mount_verification():
    reports, entries = inputs()
    proof = native_base_inventory(reports, entries)
    assert proof["missing_sonames"] == ["libxcb.so.1"]
    assert proof["dependencies"][0]["candidates"][0]["sha256"] == "a" * 64
    assert not proof["runtime_verified"] and not proof["execution_authority"]
    assert proof["symbol_versions"] == "UNKNOWN"


def test_renamed_vendored_library_is_not_system_soname_provider():
    reports, entries = inputs()
    native = deepcopy(reports[0]["native_files"][0])
    native["path"] = "fixture.libs/libxcb-renamed.so.1"
    native["elf"]["soname"] = "libxcb-renamed.so.1"
    native["elf"]["needed"] = ["libc.so.6"]
    reports[0]["native_files"].append(native)
    assert native_base_inventory(reports, entries)["missing_sonames"] == ["libxcb.so.1"]


@pytest.mark.parametrize("change", ["machine", "mode", "parent", "hash", "parse"])
def test_wrong_arch_unreadable_writable_or_unverified_base_is_not_bound(change):
    reports, entries = inputs()
    provider = entries["usr/lib/libc.so.6"]
    if change == "machine":
        provider["elf"]["machine"] = 62
    elif change == "mode":
        provider["mode"] = 0o666
    elif change == "parent":
        entries["usr/lib"]["mode"] = 0o777
    elif change == "hash":
        provider["sha256"] = None
    else:
        provider["elf"]["status"] = "UNKNOWN"
    result = native_base_inventory(reports, entries)
    assert "libc.so.6" in result["missing_sonames"]
    assert result["rejected_base_providers"]


def test_base_transitive_missing_dependency_is_preserved():
    reports, entries = inputs()
    entries["usr/lib/libc.so.6"]["elf"]["needed"] = ["ld-linux-aarch64.so.1"]
    assert "ld-linux-aarch64.so.1" in native_base_inventory(reports, entries)["missing_sonames"]


@pytest.mark.parametrize("change", ["machine", "status", "path"])
def test_unverified_wheel_or_path_escape_rejected(change):
    reports, entries = inputs()
    native = reports[0]["native_files"][0]
    if change == "path":
        native["path"] = "../escape.so"
    else:
        native["elf"][change] = 62 if change == "machine" else "UNKNOWN"
    with pytest.raises(ValueError):
        native_base_inventory(reports, entries)


def test_ambiguous_providers_remain_explicit_and_inputs_unchanged():
    reports, entries = inputs()
    native = deepcopy(reports[0]["native_files"][0])
    native["path"] = "fixture.libs/libc.so.6"
    native["elf"]["soname"] = "libc.so.6"
    reports[0]["native_files"].append(native)
    original = deepcopy((reports, entries))
    result = native_base_inventory(reports, entries)
    assert result["ambiguous_sonames"] == ["libc.so.6"]
    assert (reports, entries) == original


def test_prepare_refuses_overwrite_before_reading_any_evidence(tmp_path):
    from scripts.prepare_arm64_native_integration import prepare

    original = tmp_path / "original"
    original.write_bytes(b"preserve")
    with pytest.raises(ValueError, match="NEW_OUTPUT_REQUIRED"):
        prepare(tmp_path)
    assert original.read_bytes() == b"preserve"


def test_changed_foundation_pin_prevents_output_or_session(tmp_path, monkeypatch):
    from scripts import prepare_arm64_native_integration as preparation

    project = tmp_path / "project"
    r10 = project / "artifacts/prior"
    (r10 / "post-live-diagnostics").mkdir(parents=True)
    (r10 / "post-live-diagnostics/offline-evidence-index.json").write_text("{}")
    monkeypatch.chdir(project)
    monkeypatch.setattr(preparation, "R10", r10)
    target = project / "artifacts/new"
    with pytest.raises(ValueError, match="INPUT_CHANGED"):
        preparation.prepare(target)
    assert not target.exists()


def test_linked_root_requirements_exclude_unlinked_plugins_without_claiming_import_success():
    reports, entries = inputs()
    plugin = deepcopy(reports[0]["native_files"][0])
    plugin["path"] = "fixture/plugins/display.so"
    plugin["elf"]["needed"] = ["libDisplay.so.1"]
    reports[0]["native_files"].append(plugin)
    inventory = native_base_inventory(reports, entries)
    result = native_root_requirements(inventory, (("fixture", "fixture/native.so"),))
    assert result["missing_sonames"] == ["libxcb.so.1"]
    assert result["other_catalog_missing_sonames"] == ["libDisplay.so.1"]
    assert not result["runtime_verified"]
    with pytest.raises(ValueError, match="ROOT_NOT_BOUND"):
        native_root_requirements(inventory, (("fixture", "unbound.so"),))
