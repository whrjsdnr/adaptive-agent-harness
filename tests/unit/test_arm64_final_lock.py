import hashlib

import pytest

from adaptive_agent_harness.porting.arm64_final_lock import (
    docstring_match_evidence,
    final_lock_gates,
    merge_payload_member,
    metadata_only_binding,
    payload_destination,
)


def gates(**changes):
    return final_lock_gates(
        **(
            {
                "content_approved": True,
                "freshness_accepted": True,
                "mounts_verified": True,
                "system_overlay_verified": True,
                "python_resolved": True,
                "runtime_rpath_approved": True,
            }
            | changes
        )
    )


@pytest.mark.parametrize("path", ["../x", "/x", "a/../x", "a//b", "a\\b", ""])
def test_rejects_install_escape(path):
    with pytest.raises(ValueError, match="PAYLOAD_PATH"):
        merge_payload_member({}, path, {})


@pytest.mark.parametrize("first,second", [("a", "a"), ("a", "a/b"), ("a/b", "a")])
def test_rejects_cross_artifact_collision(first, second):
    inventory = {}
    merge_payload_member(inventory, first, {"sha256": "a" * 64})
    with pytest.raises(ValueError, match="COLLISION"):
        merge_payload_member(inventory, second, {"sha256": "a" * 64})


@pytest.mark.parametrize(
    "gate",
    [
        "content_approved",
        "freshness_accepted",
        "mounts_verified",
        "system_overlay_verified",
        "python_resolved",
        "runtime_rpath_approved",
    ],
)
def test_every_mandatory_gate_blocks(gate):
    assert gates(**{gate: False})["dependency_lock_verified"] is False


def test_unknown_cannot_pass_and_static_success_is_not_execution():
    with pytest.raises(ValueError, match="BOOLEAN"):
        gates(freshness_accepted="UNKNOWN")
    result = gates()
    assert result["dependency_lock_verified"]
    assert not result["runtime_verified"]
    assert not result["execution_authorized"]


def test_wheel_data_is_preserved_with_exact_rootfs_destination():
    assert (
        payload_destination("fonttools-4.65.0.data/data/share/man/man1/ttx.1")
        == "usr/local/share/man/man1/ttx.1"
    )
    with pytest.raises(ValueError, match="RELOCATION"):
        payload_destination("other.data/scripts/unreviewed")


def test_provenance_is_namespaced_without_modifying_source_zip():
    name = "__aah_provenance__/copyright"
    assert payload_destination(name, "six") != payload_destination(name, "python-dateutil")
    with pytest.raises(ValueError, match="PACKAGE_REQUIRED"):
        payload_destination(name, "../six")


def test_docstring_examples_are_separate_from_executable_literals():
    source = b'def f():\n    """example"""\n    value = "runtime"\n'
    assert docstring_match_evidence(source, [{"line": 2}, {"line": 3}]) == [
        {"line": 2, "inside_docstring": True},
        {"line": 3, "inside_docstring": False},
    ]


def test_metadata_binding_is_not_content_or_runtime_approval():
    body = b"Name: pydantic\nVersion: 2.13.5\nRequires-Python: >=3.9\nRequires-Dist: six>=1\n\n"
    package = {
        "name": "pydantic",
        "version": "2.13.5",
        "requires_python": ">=3.9",
        "requirements": ["six>=1"],
        "metadata_sha256": hashlib.sha256(body).hexdigest(),
        "artifact_sha256": "a" * 64,
    }
    binding = metadata_only_binding(package, "pydantic-2.13.5.dist-info/METADATA", body)
    assert not binding["runtime_reuse_approved"]
    assert len(binding["files"]) == 1
    assert "networks.py" not in str(binding["files"])
    with pytest.raises(ValueError, match="IDENTITY"):
        metadata_only_binding(package, "pydantic-2.13.5.dist-info/METADATA", body + b"changed")
