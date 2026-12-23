"""Real Debian relation semantics; no package cache, process, Docker or network."""

import copy

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.apt_repository import (
    DebianInstalledSnapshot,
    DebianRepositorySnapshot,
)
from adaptive_agent_harness.porting.bridge_dependencies import (
    AptRelations,
    compare_bridge_dependencies,
    verify_bridge_candidate_records,
)

IMAGE = "sha256:" + "1" * 64


@pytest.fixture
def relations():
    try:
        return AptRelations()
    except RuntimeError:
        pytest.skip("Optional existing system python-apt backend unavailable")


def package(name, version="1", **extra):
    return {
        "Package": name,
        "Version": version,
        "Architecture": "amd64",
        "Filename": f"pool/main/a/{name}.deb",
        "Size": "10",
        "SHA256": "a" * 64,
        **extra,
    }


def snapshot(rows=(), *, complete=True, source="IMAGE_DPKG_STATUS", image=IMAGE):
    return DebianInstalledSnapshot(
        image_id=image,
        source=source,
        source_sha256="b" * 64,
        complete=complete,
        rows=tuple({**row, "Status": "install ok installed"} for row in rows),
    )


def repository(rows, *, authenticated=True, origin="ROS"):
    return DebianRepositorySnapshot(
        origin=origin,
        source_uri="http://packages.ros.org/ros2/ubuntu"
        if origin == "ROS"
        else "http://archive.ubuntu.com/ubuntu",
        index_sha256="c" * 64,
        authenticated=authenticated,
        rows=tuple(rows),
    )


def compare(relations, installed, dependency="dep (>= 2)", children=(), **target_extra):
    bridge = package("ros-jazzy-ros-gz-bridge", Depends=dependency, **target_extra)
    return compare_bridge_dependencies(
        installed,
        (repository([bridge, *children]),),
        target_image_id=IMAGE,
        target_version="1",
        target_sha256="a" * 64,
        relations=relations,
    )


@pytest.mark.parametrize(
    "version,expected",
    [("2", True), ("1.10", False), ("1:1.0", True), ("2~rc1", False), ("2-1ubuntu1", True)],
)
def test_installed_versions_use_debian_epoch_revision_and_tilde(relations, version, expected):
    result = compare(relations, snapshot([package("dep", version)]))
    edge = result["edges"][0]
    assert (edge["classification"] == "INSTALLED_SATISFIED") is expected
    assert not result["lock_verified"] and not result["APT_solution_verified"]


def test_installed_alternative_avoids_new_package_obligation(relations):
    result = compare(
        relations, snapshot([package("alternative", "3")]), "dep (>= 2) | alternative (>= 2)"
    )
    assert result["edges"][0]["classification"] == "INSTALLED_SATISFIED"
    assert len(result["candidate_lock_records"]) == 1


def test_held_installed_package_is_not_misclassified_as_absent(relations):
    observed = snapshot([package("dep", "2")])
    observed = observed.model_copy(
        update={"rows": ({**observed.rows[0], "Status": "hold ok installed"},)}
    )
    result = compare(relations, observed)
    assert result["edges"][0]["classification"] == "INSTALLED_SATISFIED"
    assert result["new_DEB_count"] is None and not result["lock_verified"]


@pytest.mark.parametrize(
    "provides,required,satisfied",
    [
        ("virtual", "virtual", True),
        ("virtual", "virtual (>= 2)", False),
        ("virtual (= 2)", "virtual (>= 2)", True),
        ("virtual (= 1)", "virtual (>= 2)", False),
    ],
)
def test_virtual_package_uses_provided_version_not_provider_version(
    relations, provides, required, satisfied
):
    result = compare(relations, snapshot([package("provider", "99", Provides=provides)]), required)
    assert (result["edges"][0]["classification"] == "VIRTUAL_SATISFIED") is satisfied


def test_authenticated_missing_dependency_is_new_only_with_complete_image_status(relations):
    result = compare(relations, snapshot(), children=[package("dep", "2")])
    assert result["edges"][0]["classification"] == "NEW_REQUIRED"
    assert result["new_DEB_count"] is None  # APT must select the actual plan.
    partial = compare(
        relations,
        snapshot(complete=False, source="IMAGE_PARTIAL_QUERY"),
        children=[package("dep", "2")],
    )
    assert partial["edges"][0]["classification"] == "UNKNOWN"


def test_installed_version_mismatch_is_never_auto_upgraded(relations):
    result = compare(relations, snapshot([package("dep", "1")]), children=[package("dep", "2")])
    assert result["edges"][0]["classification"] == "VERSION_MISMATCH"
    assert result["candidate_records_are_not_an_install_plan"]


@pytest.mark.parametrize("field", ["Conflicts", "Breaks"])
@pytest.mark.parametrize("direction", ["candidate", "installed"])
def test_conflicts_are_checked_in_both_directions(relations, field, direction):
    installed = package("other", **({field: "dep (>= 2)"} if direction == "installed" else {}))
    dep = package("dep", "2", **({field: "other"} if direction == "candidate" else {}))
    result = compare(relations, snapshot([installed]), children=[dep])
    assert result["edges"][0]["classification"] == "CONFLICT"


@pytest.mark.parametrize(
    "architecture,qualified", [("arm64", "dep (>= 2)"), ("amd64", "dep:any (>= 2)")]
)
def test_architecture_and_multiarch_uncertainty_are_not_satisfaction(
    relations, architecture, qualified
):
    result = compare(
        relations, snapshot([package("dep", "2", Architecture=architecture)]), qualified
    )
    assert result["edges"][0]["classification"] == "UNKNOWN"


@pytest.mark.parametrize("qualifier", ["any", "arm64", "i386"])
def test_foreign_or_unresolved_multiarch_candidate_cannot_be_selected(relations, qualifier):
    result = compare(relations, snapshot(), f"dep:{qualifier} (>= 2)", [package("dep", "2")])
    assert result["edges"][0]["classification"] == "UNKNOWN"
    assert result["edges"][0]["alternatives"][0]["architecture_selection"] == "UNKNOWN"
    assert len(result["candidate_lock_records"]) == 1


@pytest.mark.parametrize("origin", ["ROS", "UBUNTU"])
def test_unverified_provider_metadata_does_not_create_install_candidate(relations, origin):
    bridge = package("ros-jazzy-ros-gz-bridge", Depends="dep")
    result = compare_bridge_dependencies(
        snapshot(),
        (repository([bridge]), repository([package("dep")], origin=origin, authenticated=False)),
        target_image_id=IMAGE,
        target_version="1",
        target_sha256="a" * 64,
        relations=relations,
    )
    assert result["edges"][0]["classification"] == "UNKNOWN"
    assert len(result["candidate_lock_records"]) == 1


@pytest.mark.parametrize(
    "source,image",
    [("HISTORICAL_BUILD_STATUS", IMAGE), ("IMAGE_PARTIAL_QUERY", "sha256:" + "2" * 64)],
)
def test_build_status_and_other_image_are_not_target_installed_proof(relations, source, image):
    result = compare(
        relations, snapshot([package("dep", "2")], complete=False, source=source, image=image)
    )
    assert not result["target_image_evidence"] and not result["full_target_status_verified"]
    assert result["edges"][0]["classification"] == "UNKNOWN"


def test_predepends_and_transitive_records_are_retained(relations):
    result = compare(
        relations,
        snapshot(),
        "dep (>= 2)",
        [package("dep", "2", **{"Pre-Depends": "second"}), package("second")],
    )
    assert {x["package"] for x in result["candidate_lock_records"]} == {
        "ros-jazzy-ros-gz-bridge",
        "dep",
        "second",
    }
    assert any(x["field"] == "Pre-Depends" for x in result["edges"])
    assert all(x["ABI"] == "UNKNOWN" for x in result["candidate_lock_records"])


def test_candidate_digest_detects_tampering_without_claiming_lock(relations):
    result = compare(relations, snapshot(), children=[package("dep", "2")])
    verify_bridge_candidate_records(
        result["candidate_lock_records"], result["candidate_lock_sha256"]
    )
    again = compare(relations, snapshot(), children=[package("dep", "2")])
    assert result["candidate_lock_sha256"] == again["candidate_lock_sha256"]
    changed = copy.deepcopy(result["candidate_lock_records"])
    changed[0]["sha256"] = "d" * 64
    with pytest.raises(ValueError, match="LOCK_CHANGED"):
        verify_bridge_candidate_records(changed, result["candidate_lock_sha256"])


def test_unsafe_filename_rejected(relations):
    with pytest.raises(ValueError, match="PATH_INVALID"):
        compare(
            relations, snapshot(), children=[package("dep", "2", Filename="pool/../escape.deb")]
        )


def test_partial_observation_cannot_be_marked_complete():
    with pytest.raises(ValidationError, match="COMPLETE_IMAGE_STATUS"):
        snapshot(source="IMAGE_PARTIAL_QUERY")


@pytest.mark.parametrize("origin", ["ROS", "UBUNTU"])
def test_arbitrary_mirror_cannot_be_labelled_authenticated_official_provider(origin):
    with pytest.raises(ValidationError, match="OFFICIAL_REPOSITORY_ORIGIN"):
        DebianRepositorySnapshot(
            origin=origin,
            source_uri="https://unverified.example/ubuntu",
            index_sha256="a" * 64,
            authenticated=True,
            rows=(),
        )


def test_target_version_digest_and_signature_binding_required(relations):
    with pytest.raises(ValueError, match="CANDIDATE_NOT_UNIQUE"):
        compare_bridge_dependencies(
            snapshot(),
            (repository([package("ros-jazzy-ros-gz-bridge")]),),
            target_image_id=IMAGE,
            target_version="1",
            target_sha256="f" * 64,
            relations=relations,
        )


def test_streaming_index_preserves_continuations_and_bounds_records(tmp_path):
    from adaptive_agent_harness.porting.apt_repository import iter_deb822_file, parse_deb822

    path = tmp_path / "Packages"
    raw = b"Package: first\nDescription: text\n \n next\n\nPackage: second\nVersion: 1\n"
    path.write_bytes(raw)
    assert list(iter_deb822_file(path)) == parse_deb822(raw)
    path.write_bytes(b"Package: fixture\nDescription: " + b"x" * 1024)
    with pytest.raises(ValueError, match="RECORD_TOO_LARGE"):
        list(iter_deb822_file(path, maximum_record_bytes=1024))
