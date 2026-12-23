import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.prepare_arm64_final_lock import bind_file

from adaptive_agent_harness.porting.arm64_runtime_trust import (
    exact_docstring_matches,
    join_virtual_rootfs,
    virtual_native_suppliers,
)
from adaptive_agent_harness.porting.wheel_policy import credential_matches


def spans(text):
    return [{"start": m.start, "end": m.end} for m in credential_matches(text.encode())]


def test_same_line_code_is_not_a_docstring_example():
    text = 'def f(): """http://user:pass@example.invalid"""; value = "http://u:p@example.invalid"\n'
    result = exact_docstring_matches(text.encode(), spans(text))
    assert [r["inside_docstring_token"] for r in result] == [True, False]


def test_unicode_character_offsets_and_multiline_tokens():
    text = '# 한글\ndef f():\n    """한글\n    http://user:pass@example.invalid\n    """\n    return "http://u:p@example.invalid"\n'
    result = exact_docstring_matches(text.encode(), spans(text))
    assert [r["inside_docstring_token"] for r in result] == [True, False]


def payload():
    return {
        "opt/vision-runtime/a.py": {
            "sha256": hashlib.sha256(b"x").hexdigest(),
            "bytes": 1,
            "package": "a",
            "source_archive": "a.zip",
            "source_member": "a.py",
        }
    }


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "regular"])
def test_parent_aliases_cannot_redirect_payload(kind):
    with pytest.raises(ValueError, match="PARENT_ALIAS"):
        join_virtual_rootfs({"opt": {"kind": kind}}, payload(), [])


def test_no_input_mutation_and_no_actual_mount_claim():
    original = {}
    result = join_virtual_rootfs(original, payload(), [])
    assert original == {}
    assert result["added_files"] == 1
    assert not result["materialized"]
    with pytest.raises(ValueError, match="FILE_CONFLICT"):
        join_virtual_rootfs(result["entries"], payload(), [])


def test_llvm_absence_condition_is_preserved():
    with pytest.raises(ValueError, match="ABSENT_DIRECTORY"):
        join_virtual_rootfs({"usr/lib/lib": {"kind": "directory"}}, {}, [])


def test_catalog_hit_does_not_mean_loader_success():
    entries = {
        "a.so": {
            "kind": "regular",
            "elf": {"status": "STATIC_PARSED", "machine": 183, "needed": ["b.so", "missing.so"]},
        },
        "hidden/b.so": {
            "kind": "regular",
            "elf": {"status": "STATIC_PARSED", "machine": 183, "soname": "b.so"},
        },
    }
    result = virtual_native_suppliers(entries)
    assert len(result["missing_catalog_suppliers"]) == 1
    assert result["edges"][0]["planned_direct_search_candidates"] == []
    assert not result["runtime_loader_verified"]


def test_absolute_base_runpath_is_rooted_in_virtual_rootfs():
    entries = {
        "usr": {"kind": "directory"},
        "usr/lib": {"kind": "directory"},
        "a.so": {
            "kind": "regular",
            "elf": {
                "status": "STATIC_PARSED",
                "machine": 183,
                "needed": ["b.so"],
                "runpath": ["/usr/lib"],
            },
        },
        "usr/lib/b.so": {
            "kind": "regular",
            "elf": {"status": "STATIC_PARSED", "machine": 183, "soname": "b.so"},
        },
    }
    result = virtual_native_suppliers(entries)
    assert result["edges"][0]["planned_direct_search_candidates"] == ["usr/lib/b.so"]
    assert not result["runtime_loader_verified"]


def test_required_closure_keeps_unrelated_gui_gaps_separate():
    entries = {
        "agent.so": {
            "kind": "regular",
            "elf": {"status": "STATIC_PARSED", "machine": 183, "needed": ["lib.so"]},
        },
        "lib.so": {
            "kind": "regular",
            "elf": {
                "status": "STATIC_PARSED",
                "machine": 183,
                "soname": "lib.so",
                "needed": ["absent.so"],
            },
        },
        "gui.so": {
            "kind": "regular",
            "elf": {"status": "STATIC_PARSED", "machine": 183, "needed": ["gui-absent.so"]},
        },
    }
    result = virtual_native_suppliers(entries, ("agent.so",))
    assert len(result["required_missing_suppliers"]) == 1
    assert result["required_missing_suppliers"][0]["consumer"] == "lib.so"
    assert len(result["outside_required_scope_missing_suppliers"]) == 1
    with pytest.raises(ValueError, match="ROOT_MISSING"):
        virtual_native_suppliers(entries, ("not-present.so",))


@pytest.mark.parametrize("value", ["", "relative-directory", "$LIB/private"])
def test_ambient_or_unexpanded_loader_paths_are_rejected(value):
    with pytest.raises(ValueError, match="SEARCH_PATH"):
        virtual_native_suppliers(
            {
                "a": {
                    "kind": "regular",
                    "elf": {
                        "status": "STATIC_PARSED",
                        "machine": 183,
                        "rpath": [value],
                        "needed": [],
                    },
                }
            }
        )


@pytest.mark.parametrize(
    "changed", ["st_atime_ns", "st_ino", "st_mtime_ns", "st_ctime_ns", "st_nlink", "st_mode"]
)
def test_archive_binding_distinguishes_read_atime_from_mutation(tmp_path, monkeypatch, changed):
    target = tmp_path / "source"
    target.write_bytes(b"unchanged")
    original_stat = Path.stat
    base = original_stat(target)
    fields = {
        name: getattr(base, name)
        for name in (
            "st_dev",
            "st_ino",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
            "st_atime_ns",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
        )
    }
    calls = 0

    def sample(path, *args, **kwargs):
        nonlocal calls
        if path != target or kwargs.get("follow_symlinks") is False:
            return original_stat(path, *args, **kwargs)
        calls += 1
        row = dict(fields)
        if calls > 1:
            row[changed] += 1
        return SimpleNamespace(**row)

    monkeypatch.setattr(Path, "stat", sample)
    digest = hashlib.sha256(b"unchanged").hexdigest()
    if changed == "st_atime_ns":
        assert bind_file(target, digest, {})["sha256"] == digest
    else:
        with pytest.raises(ValueError, match="INPUT_CHANGED"):
            bind_file(target, digest, {})


def test_unparsed_elf_cannot_satisfy_a_required_soname():
    entries = {
        "a.so": {
            "kind": "regular",
            "elf": {"status": "STATIC_PARSED", "machine": 183, "needed": ["b.so"]},
        },
        "b.so": {
            "kind": "regular",
            "elf": {"machine": 183, "status": "UNKNOWN_PROGRAM_HEADER_LIMIT", "soname": "b.so"},
        },
    }
    result = virtual_native_suppliers(entries, ("a.so",))
    assert len(result["required_missing_suppliers"]) == 1
    assert result["native_objects"] == 1
    assert len(result["unparsed_native_objects"]) == 1
