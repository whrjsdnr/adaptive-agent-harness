"""Static loader/OCI checks never execute PX4, ROS or Docker."""

import pytest

from adaptive_agent_harness.porting.px4_runtime_bundle import (
    parse_runtime_dynamic,
    resolve_image_file,
    runtime_loader_environment,
)


def test_stale_build_runpath_is_evidence_not_loading_success():
    result = parse_runtime_dynamic(
        "(NEEDED) Shared library: [libOpticalFlow.so]\n"
        "(RUNPATH) Library runpath: [/opt/aah-build/deleted/lib]\n"
    )
    assert result["needed"] == ["libOpticalFlow.so"]
    assert result["build_directory_paths"] == ["/opt/aah-build/deleted/lib"]
    assert result["actual_loading"] == "NOT_RUN"


@pytest.mark.parametrize(
    "text",
    [
        "(RUNPATH) Library runpath: [/lib:]",
        "(RPATH) Library rpath: [relative/lib]",
        "(NEEDED) Shared library: [/tmp/lib.so]",
        "(SONAME) Library soname: [a]\n(SONAME) Library soname: [b]",
        "(NEEDED) Shared library: [x]\n(NEEDED) Shared library: [x]",
    ],
)
def test_unsafe_dynamic_paths_block(text):
    with pytest.raises(ValueError):
        parse_runtime_dynamic(text)


@pytest.fixture
def entries():
    return {
        "usr": {"kind": "directory"},
        "usr/lib": {"kind": "directory"},
        "usr/lib/real.so": {"kind": "regular"},
        "usr/lib/a.so": {"kind": "symlink", "target": "real.so"},
        "lib": {"kind": "symlink", "target": "usr/lib"},
    }


def test_image_directory_and_file_symlinks_resolve_inside_image(entries):
    assert resolve_image_file(entries, "/lib/a.so") == "usr/lib/real.so"
    entries["usr/lib/a.so"]["target"] = "/usr/lib/real.so"
    assert resolve_image_file(entries, "/lib/a.so") == "usr/lib/real.so"


def test_image_hardlink_is_image_relative_not_host(entries):
    entries["usr/lib/a.so"] = {"kind": "hardlink", "target": "usr/lib/real.so"}
    assert resolve_image_file(entries, "/lib/a.so") == "usr/lib/real.so"


@pytest.mark.parametrize("target", ["../../../../etc/passwd", "a.so", "missing.so", ""])
def test_image_link_escape_cycle_missing_fail_closed(entries, target):
    entries["usr/lib/a.so"]["target"] = target
    with pytest.raises(ValueError):
        resolve_image_file(entries, "/lib/a.so")


def test_image_nonregular_and_lexical_escape_block(entries):
    with pytest.raises(ValueError):
        resolve_image_file(entries, "/usr/lib")
    with pytest.raises(ValueError):
        resolve_image_file(entries, "/lib/../etc/passwd")


def test_loader_paths_do_not_use_deleted_build_or_inherit_environment(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/untrusted:")
    env = runtime_loader_environment()
    assert all("/opt/aah-build/" not in v for v in env.values())
    assert env["GZ_SIM_SYSTEM_PLUGIN_PATH"] == "/opt/aah-runtime/lib"
    assert all(part.startswith("/") for part in env["LD_LIBRARY_PATH"].split(":"))
    assert env["ROS_DOMAIN_ID"] == "42"
