"""Static install review must not authorize or execute Wheel content."""

import os

import pytest
from examples.prepare_personal_installation import review_wheels
from tests.unit.test_hatchling_secure_build import archive


def fixture_input(root, name="demo", requires=()):
    wheel = archive(
        root, name, "1.0", {name + ".py": b'raise RuntimeError("no execution")'}, requires
    )
    return {
        "path": str(root / wheel.filename),
        "sha256": wheel.sha256,
        "size_bytes": wheel.size_bytes,
    }


def test_markers_extras_and_missing_dependency(tmp_path):
    item = fixture_input(
        tmp_path, requires=("absent; extra == 'email'", "windows; sys_platform=='win32'")
    )
    report = review_wheels([item])
    assert report["dependency_status"] == "SATISFIABLE"
    assert not report["execution_authorized"] and not report["installed_cli_verified"]
    other = fixture_input(tmp_path, "consumer", ("missing>=1",))
    assert review_wheels([other])["dependency_status"] == "CONFLICT"


def test_exact_pin_and_python_boundary(tmp_path):
    a = fixture_input(tmp_path, "a", ("b==2",))
    b = fixture_input(tmp_path, "b")
    assert review_wheels([a, b])["dependency_status"] == "CONFLICT"
    assert (
        "PYTHON_REQUIREMENT_UNSATISFIED:b"
        in review_wheels([b], python_version="3.11.9")["blockers"]
    )


@pytest.mark.parametrize("attack", ["hash", "hardlink", "symlink"])
def test_input_integrity(tmp_path, attack):
    item = fixture_input(tmp_path)
    from pathlib import Path

    p = Path(item["path"])
    if attack == "hash":
        item["sha256"] = "0" * 64
    elif attack == "hardlink":
        os.link(p, tmp_path / "alias")
    else:
        original = tmp_path / "original"
        p.rename(original)
        p.symlink_to(original)
    with pytest.raises(ValueError):
        review_wheels([item])


def test_empty_inputs_fail_closed():
    with pytest.raises(ValueError, match="INSTALL_INPUTS_REQUIRED"):
        review_wheels([])
