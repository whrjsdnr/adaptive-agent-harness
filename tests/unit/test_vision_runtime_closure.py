"""Read-only Runtime closure cannot authorize or execute a Wheel payload."""

import hashlib
import io
from pathlib import Path

import pytest
from scripts.prepare_vision_runtime_closure import (
    classify_content,
    inspect_native,
    normalize_origin,
    parse_readelf,
)
from scripts.vision_wheel_acquisition import shared_object_filename


@pytest.mark.parametrize(
    "name", ["a.so", "liba.so.6", "liba.so.1.2", "a.cpython-312-x86_64-linux-gnu.so"]
)
def test_shared_object_names(name):
    assert shared_object_filename(name)


@pytest.mark.parametrize(
    "name", ["yt.solver.core.js", "yt.solver.bun.lib.js", "a.so.py", "notes.txt"]
)
def test_js_is_not_native_by_substring(name):
    assert not shared_object_filename(name)


@pytest.mark.parametrize(
    ("consumer", "entry", "expected"),
    [("pkg/lib/a.so", "$ORIGIN/../../pkg.libs", "pkg.libs"), ("pkg/a.so", "${ORIGIN}", "pkg")],
)
def test_origin_normalization_grants_nothing(consumer, entry, expected):
    assert normalize_origin(consumer, entry) == expected


@pytest.mark.parametrize("entry", ["/tmp", "$ORIGIN/../../../tmp", "$LIB", "", "relative"])
def test_origin_escape_and_unsupported_paths(entry):
    with pytest.raises(ValueError):
        normalize_origin("pkg/a.so", entry)


def test_docstrings_are_identified_without_exceptions():
    report = classify_content(b'"""https://placeholder:example@example.invalid/"""\n', "tiny.py")
    assert report[0]["context"] == "DOCSTRING" and report[0]["approval"] == "NOT_GRANTED"
    assert "placeholder" not in str(report)


def test_inert_readelf_and_cleanup(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from adaptive_agent_harness.porting import oci_rootfs as module

    def inert_readelf(argv, **kwargs):
        assert argv[0] == "/usr/bin/readelf"
        assert not Path(argv[-1]).stat().st_mode & 0o111
        kwargs["stdout"].write(
            b"  Machine: Advanced Micro Devices X86-64\n (NEEDED) Shared library: [libc.so.6]\n (RUNPATH) Library runpath: [$ORIGIN/lib:$ORIGIN/../lib]\n"
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", inert_readelf)
    body = Path("/usr/bin/true").read_bytes()
    report = inspect_native(io.BytesIO(body), len(body), hashlib.sha256(body).hexdigest(), tmp_path)
    assert report["status"] == "STATIC_FIELDS_PARSED_NO_LOADING"
    assert not report["runtime_loading_verified"] and not report["policy_exception"]
    assert report["default_dynamic_policy"] == "DEFAULT_DYNAMIC_POLICY_PASS"
    assert not list(tmp_path.iterdir())


def test_hash_mismatch_never_starts_readelf(tmp_path, monkeypatch):
    from adaptive_agent_harness.porting import oci_rootfs as module

    monkeypatch.setattr(
        module.subprocess, "run", lambda *a, **kw: pytest.fail("No dispatch before hash validation")
    )
    with pytest.raises(ValueError, match="HASH_CHANGED"):
        inspect_native(io.BytesIO(b"wrong"), 5, "0" * 64, tmp_path)
    assert not list(tmp_path.iterdir())


def test_raw_rpath_not_an_approval():
    fields = parse_readelf(
        "  Machine: Advanced Micro Devices X86-64\n (RPATH) Library rpath: [$ORIGIN/../lib]\n (NEEDED) Shared library: [libc.so.6]\n"
    )
    assert fields["rpath"] == ["$ORIGIN/../lib"] and fields["needed"] == ["libc.so.6"]
    assert not fields["runtime_loading_verified"]


def test_reusable_inspector_requires_private_nonlinked_scratch(tmp_path):
    from adaptive_agent_harness.porting.oci_rootfs import inspect_native_diagnostic

    scratch = tmp_path / "shared"
    scratch.mkdir(mode=0o755)
    with pytest.raises(ValueError, match="PRIVATE_SCRATCH"):
        inspect_native_diagnostic(io.BytesIO(b"x"), 1, hashlib.sha256(b"x").hexdigest(), scratch)
    link = tmp_path / "link"
    link.symlink_to(scratch, target_is_directory=True)
    with pytest.raises(ValueError):
        inspect_native_diagnostic(io.BytesIO(b"x"), 1, hashlib.sha256(b"x").hexdigest(), link)
