"""Offline constraints and evidence boundaries; no downloads or Agent imports."""

import hashlib

import pytest

from adaptive_agent_harness.contracts.environment import DistributionMetadata
from adaptive_agent_harness.porting.dependencies import (
    EnvironmentDependencyResolver,
    project_metadata,
    read_distribution_metadata,
)


def package(name, version, dependencies=()):
    rows = "\n".join('{name="' + n + '"},' for n in dependencies)
    return (
        f'[[package]]\nname="{name}"\nversion="{version}"\n'
        + f"dependencies=[{rows}]\n"
        + 'wheels=[{url="https://files.pythonhosted.org/packages/'
        + name.replace("-", "_")
        + f'-{version}-py3-none-any.whl",hash="sha256:'
        + "a" * 64
        + '",size=100}]\n'
    ).encode()


def metadata(name, version, requirements=(), python=">=3.12", extras=(), origin="WHEEL"):
    return DistributionMetadata(
        name=name,
        version=version,
        requirements=requirements,
        requires_python=python,
        provides_extras=extras,
        sha256="b" * 64,
        reference="fixture metadata",
        origin=origin,
    )


def resolve(agent, locks, rows, roots, **kwargs):
    return EnvironmentDependencyResolver().reconcile(
        agent.model_copy(update={"dependencies": ()}),
        locks=locks,
        python_version="3.12.14",
        compatible_tags=("py3-none-any",),
        metadata=rows,
        extra_requirements=roots,
        **kwargs,
    )


def test_lock_difference_is_not_constraint_conflict_and_uses_bounds(agent):
    lock1 = package("consumer", "1.0", ("shared",)) + package("shared", "1.0")
    lock2 = package("shared", "2.0")
    rows = (
        metadata("consumer", "1.0", ("shared>=1",)),
        metadata("shared", "1.0"),
        metadata("shared", "2.0"),
    )
    result = resolve(agent, (lock1, lock2), rows, ("consumer==1.0",))
    assert result.status == "SATISFIABLE" and result.selected_versions["shared"] == "1.0"
    assert result.alternatives["shared"] == ("1.0", "2.0")
    assert result.resolution.wheels[0].metadata_sha256 == "b" * 64


def test_transitive_exact_constraint_overrides_first_lock_and_backtracks(agent):
    lock = (
        package("accelerator", "2.0")
        + package("accelerator", "1.0")
        + package("consumer", "1.0", ("accelerator",))
    )
    rows = (
        metadata("accelerator", "2.0"),
        metadata("accelerator", "1.0"),
        metadata("consumer", "1.0", ("accelerator==1.0; platform_system=='Linux'",)),
    )
    result = resolve(agent, (lock,), rows, ("consumer==1.0", "accelerator>=1"))
    assert result.status == "SATISFIABLE" and result.selected_versions["accelerator"] == "1.0"


def test_real_bound_conflict_is_not_hidden_by_unversioned_lock_edges(agent):
    lock = (
        package("a", "1.0", ("shared",))
        + package("b", "1.0", ("shared",))
        + package("shared", "1.0")
        + package("shared", "2.0")
    )
    rows = (
        metadata("a", "1.0", ("shared==1",)),
        metadata("b", "1.0", ("shared==2",)),
        metadata("shared", "1.0"),
        metadata("shared", "2.0"),
    )
    result = resolve(agent, (lock,), rows, ("a", "b"))
    assert result.status == "CONFLICT" and result.resolution is None
    assert any("shared" in r for r in result.reasons)


def test_python_upper_bound_blocks_even_a_pure_python_wheel_tag(agent):
    lock = package("runtime", "1.0", ("backport",)) + package("backport", "1.0")
    rows = (
        metadata("runtime", "1.0", ("backport",)),
        metadata("backport", "1.0", python=">=3.8,<3.11"),
    )
    result = resolve(agent, (lock,), rows, ("runtime",))
    assert result.status == "CONFLICT"
    assert any("PYTHON_VERSION_INCOMPATIBLE:backport" in r for r in result.reasons)
    assert any(e.requirement == "Requires-Python >=3.8,<3.11" for e in result.edges)


def test_optional_dependency_inactive_until_extra_and_platform_match(agent):
    lock = package("a", "1.0")
    row = metadata(
        "a",
        "1.0",
        ("absent; extra=='feature'", "windows-only; sys_platform=='win32'"),
        extras=("feature",),
    )
    plain = resolve(agent, (lock,), (row,), ("a",))
    assert plain.status == "SATISFIABLE" and not any(
        e.active for e in plain.edges if "absent" in e.requirement
    )
    optional = resolve(agent, (lock,), (row,), ("a[feature]",))
    assert optional.status == "UNKNOWN" and "MISSING_LOCK_PACKAGE:absent" in optional.reasons


def test_cache_evidence_and_missing_metadata_cannot_become_verified(agent):
    lock = package("a", "1.0", ("b",)) + package("b", "1.0")
    result = resolve(
        agent, (lock,), (metadata("a", "1.0", ("b",), origin="UNBOUND_CACHE"),), ("a",)
    )
    assert result.status == "UNKNOWN" and not result.installation_verified
    assert "WHEEL_METADATA_BINDING_REQUIRED:a" in result.reasons
    assert "REQUIRES_DIST_METADATA_REQUIRED:b" in result.reasons


def test_search_budget_does_not_claim_conflict_or_success(agent):
    result = resolve(
        agent, (package("a", "1.0"),), (metadata("a", "1.0"),), ("a",), max_search_steps=1
    )
    assert result.status == "SEARCH_LIMIT" and result.resolution is None


def test_cache_reader_refuses_old_site_packages_and_parses_names_without_import(tmp_path):
    raw = b"Name: backports.strenum\nVersion: 1.3.1\nRequires-Python: >=3.8.6,<3.11\n"
    (tmp_path / "METADATA").write_bytes(raw)
    row = read_distribution_metadata(tmp_path, "METADATA")
    assert row.name == "backports-strenum" and row.sha256 == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="SITE_PACKAGES"):
        read_distribution_metadata(tmp_path / "site-packages", "METADATA")


def test_static_project_extra_and_dynamic_metadata_boundaries():
    row = project_metadata(
        b'[project]\nname="a"\nversion="1.0"\nrequires-python=">=3.12"\ndependencies=["b>=1"]\n[project.optional-dependencies]\nfeature=["c<2; sys_platform==\'linux\'"]\n',
        "fixture pyproject",
    )
    assert row.origin == "PROJECT" and row.requirements[0] == "b>=1"
    assert "extra == 'feature'" in row.requirements[1]
    with pytest.raises(ValueError, match="DYNAMIC"):
        project_metadata(b'[project]\nname="a"\ndynamic=["version"]\n', "fixture")
