"""Static search boundaries; no Agent imports, subprocesses or network access."""

import hashlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.base import Fact
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    CompatibilityUnit,
    DistributionMetadata,
    EnvironmentResolutionPlan,
    EnvironmentSearchOption,
    SplitEnvironmentBoundary,
)
from adaptive_agent_harness.porting.manager import PortingManager


def lock(name, version):
    return (
        f'[[package]]\nname="{name}"\nversion="{version}"\nwheels=[{{'
        f'url="https://files.pythonhosted.org/packages/{name}-{version}-py3-none-any.whl",'
        f'hash="sha256:{"a" * 64}",size=100}}]\n'
    ).encode()


def meta(name, version="1.0", *, deps=(), python=">=3.8", extras=(), origin="WHEEL"):
    return DistributionMetadata(
        name=name,
        version=version,
        requirements=deps,
        requires_python=python,
        provides_extras=extras,
        origin=origin,
        sha256="b" * 64,
        reference="fixture METADATA",
    )


def unit(name="main", python="3.12.14", roots=("a",), **kwargs):
    return CompatibilityUnit(
        name=name,
        requirements=roots,
        target=CompatibilityTarget(python_version=python, compatible_tags=("py3-none-any",)),
        **kwargs,
    )


def option(agent, *, name="candidate", units=None, **kwargs):
    return EnvironmentSearchOption(
        candidate_id=name,
        agent_source_sha256=agent.source.content_sha256,
        units=units or (unit(),),
        strategy=kwargs.pop("strategy", "PACKAGE_VERSIONS"),
        preserves_required_features=kwargs.pop("preserves_required_features", "YES"),
        **kwargs,
    )


def search(agent, options, rows=None, raw=None, **kwargs):
    return PortingManager().search_environment_compatibility(
        agent.model_copy(update={"dependencies": ()}),
        locks=(raw or lock("a", "1.0"),),
        metadata=rows or (meta("a"),),
        options=options,
        current_python="3.12.14",
        current_versions={"a": "1.0"},
        **kwargs,
    )


def test_known_compatible_version_selected_without_installing_or_mutating(agent):
    original = agent.model_dump_json()
    result = search(
        agent,
        (option(agent),),
        rows=(meta("a", deps=("b==1",)), meta("b"), meta("b", "2.0")),
        raw=lock("a", "1.0") + lock("b", "2.0") + lock("b", "1.0"),
    )
    candidate = result.candidates[0]
    assert result.status == "PLAN_AVAILABLE" and result.recommended_candidate_id == "candidate"
    assert candidate.status == "STATIC_COMPATIBLE" and not candidate.execution_verified
    assert candidate.units[0].reconciliation.selected_versions["b"] == "1.0"
    assert candidate.units[0].dependency_diff == {"b": (None, "1.0")}
    assert candidate.declared_wheel_bytes == 200 and candidate.estimated_peak_ram_bytes is None
    assert agent.model_dump_json() == original
    assert EnvironmentResolutionPlan.model_validate_json(result.model_dump_json()) == result


def test_python_change_cannot_discard_agent_python_contract(agent):
    result = search(
        agent, (option(agent, units=(unit(python="3.10.16"),), strategy="PYTHON_RUNTIME"),)
    )
    assert result.status == "BLOCKED" and result.candidates[0].status == "CONFLICT"
    assert result.candidates[0].units[0].reconciliation.reasons == (
        "AGENT_PYTHON_INCOMPATIBLE:>=3.12,<3.13",
    )


def test_transitive_python_conflict_is_retained(agent):
    result = search(
        agent,
        (option(agent),),
        rows=(meta("a", deps=("backport",)), meta("backport", python="<3.11")),
        raw=lock("a", "1.0") + lock("backport", "1.0"),
    )
    assert result.candidates[0].status == "CONFLICT"
    assert any("backport" in r for r in result.candidates[0].reasons)


def test_version_without_metadata_is_excluded_even_if_lock_has_wheel(agent):
    result = search(agent, (option(agent),), raw=lock("a", "2.0") + lock("a", "1.0"))
    assert result.candidates[0].units[0].reconciliation.selected_versions == {"a": "1.0"}
    absent = search(
        agent,
        (option(agent, units=(unit(roots=("a==2",)),)),),
        raw=lock("a", "2.0") + lock("a", "1.0"),
    )
    assert absent.status == "BLOCKED" and absent.candidates[0].status == "NEEDS_EVIDENCE"
    assert "VERSION_METADATA_REQUIRED:a" in absent.candidates[0].reasons


def test_unsatisfiable_transitive_version_bounds(agent):
    result = search(
        agent,
        (option(agent, units=(unit(roots=("a", "b<2")),)),),
        rows=(meta("a", deps=("b>=2",)), meta("b"), meta("b", "2.0")),
        raw=lock("a", "1.0") + lock("b", "1.0") + lock("b", "2.0"),
    )
    assert result.candidates[0].status == "CONFLICT"


def test_marker_extra_and_platform_context_are_preserved(agent):
    row = meta(
        "a",
        deps=(
            "missing; extra=='feature' and python_version<'3.11'",
            "windows; sys_platform=='win32'",
        ),
        extras=("feature",),
    )
    plan = search(agent, (option(agent, units=(unit(roots=("a[feature]",)),)),), rows=(row,))
    assert plan.candidates[0].status == "STATIC_COMPATIBLE"
    assert not any(
        e.active
        for e in plan.candidates[0].units[0].reconciliation.edges
        if "missing" in e.requirement or "windows" in e.requirement
    )


def test_other_python_uses_actual_minor_for_markers(agent):
    profile = agent.model_copy(
        update={"requirements": agent.requirements.model_copy(update={"python_specifier": Fact()})}
    )
    plan = search(
        profile,
        (option(profile, units=(unit(python="3.10.16"),), strategy="PYTHON_RUNTIME"),),
        rows=(meta("a", deps=("b; python_version<'3.11'",)), meta("b")),
        raw=lock("a", "1.0") + lock("b", "1.0"),
    )
    assert plan.candidates[0].units[0].reconciliation.selected_versions == {"a": "1.0", "b": "1.0"}
    assert plan.candidates[0].units[0].reconciliation.resolution is None


def test_kernel_markers_remain_unknown_instead_of_inheriting_host(agent):
    result = search(
        agent, (option(agent),), rows=(meta("a", deps=("a; platform_release=='unknown-kernel'",)),)
    )
    assert result.candidates[0].status == "NEEDS_EVIDENCE"
    assert any("TARGET_KERNEL_MARKER" in r for r in result.candidates[0].reasons)


@pytest.mark.parametrize("field,value", [("sys_platform", "win32"), ("architecture", "aarch64")])
def test_agent_os_arch_requirements_are_not_overridden(agent, field, value):
    target = unit().target.model_copy(update={field: value})
    result = search(agent, (option(agent, units=(unit().model_copy(update={"target": target}),)),))
    assert result.candidates[0].status == "CONFLICT"


@pytest.mark.parametrize(
    "tags",
    [
        ("cp310-cp310-manylinux_2_27_x86_64",),
        ("cp312-cp312-win_amd64",),
        ("cp312-cp312-manylinux_2_27_aarch64",),
    ],
)
def test_inconsistent_target_tags_rejected(tags):
    with pytest.raises(ValidationError):
        CompatibilityTarget(python_version="3.12.14", compatible_tags=tags)


def test_optional_backend_cannot_silently_remove_required_function(agent):
    result = search(
        agent,
        (
            option(
                agent,
                strategy="OPTIONAL_BACKEND",
                preserves_required_features="NO",
                interface_evidence=("SDK extra only",),
            ),
        ),
    )
    assert result.candidates[0].status == "BLOCKED"
    assert result.recommended_candidate_id is None


def boundary():
    return SplitEnvironmentBoundary(
        transport="PRIVATE_JSON_FILES",
        request_schema="request:v1",
        response_schema="response:v1",
        max_request_bytes=256 * 1024,
        max_response_bytes=512 * 1024,
        timeout_seconds=180,
        evidence_references=("reviewed worker",),
        security_requirements=("Private per-run files; reject changed identity and binding",),
    )


def test_split_without_communication_contract_is_not_a_solution(agent):
    result = search(
        agent,
        (
            option(
                agent,
                strategy="SPLIT",
                units=(unit(), unit("worker")),
                interface_evidence=("worker source",),
            ),
        ),
    )
    assert result.candidates[0].status == "BLOCKED"
    assert "SPLIT_COMMUNICATION_CONTRACT_REQUIRED" in result.candidates[0].reasons


def test_split_worker_importing_agent_still_requires_agent_python(agent):
    result = search(
        agent,
        (
            option(
                agent,
                strategy="SPLIT",
                units=(unit(), unit("worker", "3.10.16")),
                interface_evidence=("worker imports Agent",),
                split_boundary=boundary(),
            ),
        ),
    )
    assert result.candidates[0].status == "CONFLICT"
    assert result.candidates[0].option.split_boundary.measured_latency_ms is None


def test_declared_standalone_worker_can_have_separate_constraints_with_cost_unknown(agent):
    result = search(
        agent,
        (
            option(
                agent,
                strategy="SPLIT",
                units=(unit(), unit("worker", "3.10.16", imports_agent=False)),
                interface_evidence=("Independent worker source hash",),
                split_boundary=boundary(),
            ),
        ),
    )
    assert result.candidates[0].status == "STATIC_COMPATIBLE"
    assert any("IPC_SERIALIZATION" in r for r in result.candidates[0].risks)
    assert not result.candidates[0].execution_verified


def test_worker_constraint_removal_without_evidence_is_blocked(agent):
    result = search(agent, (option(agent, units=(unit(imports_agent=False),)),))
    assert result.candidates[0].status == "BLOCKED"


def test_cached_metadata_cannot_become_static_complete(agent):
    result = search(agent, (option(agent),), rows=(meta("a", origin="UNBOUND_CACHE"),))
    assert result.candidates[0].status == "NEEDS_EVIDENCE"


def test_source_binding_and_agent_modification_enforced(agent):
    with pytest.raises(ValueError, match="SOURCE_MISMATCH"):
        search(agent, (option(agent).model_copy(update={"agent_source_sha256": "c" * 64}),))
    assert (
        search(agent, (option(agent, agent_modification_required=True),)).candidates[0].status
        == "BLOCKED"
    )


def test_global_budget_prevents_later_candidate_search(agent):
    result = search(agent, (option(agent), option(agent, name="later")), max_search_steps=1)
    assert all(c.status == "NEEDS_EVIDENCE" for c in result.candidates)
    assert result.candidates[1].units[0].reconciliation.search_steps == 0


def test_missing_target_wheel_requires_evidence_even_if_constraints_satisfied(agent):
    raw = lock("a", "1.0").replace(b"py3-none-any", b"cp311-cp311-manylinux_2_27_x86_64")
    result = search(agent, (option(agent),), raw=raw)
    assert result.candidates[0].status == "NEEDS_EVIDENCE"
    assert result.candidates[0].units[0].unknowns == ("COMPATIBLE_WHEEL_REQUIRED:a",)


def test_duplicate_candidates_rejected(agent):
    with pytest.raises(ValueError, match="INVALID_COMPATIBILITY_OPTIONS"):
        search(agent, (option(agent), option(agent)))


def test_static_source_analysis_does_not_execute_or_change_source(tmp_path, agent):
    source = tmp_path / "agent.py"
    source.write_text("raise RuntimeError('MUST NOT EXECUTE')\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    profile = agent.model_copy(
        update={
            "source": agent.source.model_copy(
                update={
                    "root": str(tmp_path),
                    "file_hashes": {"agent.py": digest},
                    "content_sha256": digest,
                }
            )
        }
    )
    result = search(profile, (option(profile),))
    assert result.agent_source_sha256 == digest
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    assert list(Path(tmp_path).iterdir()) == [source]


def test_split_standalone_label_does_not_remove_sdk_python_requirement(agent):
    result = search(
        agent,
        (
            option(
                agent,
                strategy="SPLIT",
                units=(unit(), unit("worker", "3.10.16", roots=("sdk",), imports_agent=False)),
                interface_evidence=("reviewed worker",),
                split_boundary=boundary(),
            ),
        ),
        rows=(meta("a"), meta("sdk", python=">=3.12")),
        raw=lock("a", "1.0") + lock("sdk", "1.0"),
    )
    assert result.candidates[0].status == "CONFLICT"
    assert any(
        "PYTHON_VERSION_INCOMPATIBLE:sdk" in reason for reason in result.candidates[0].reasons
    )


def test_known_available_wheel_does_not_require_new_download(agent):
    first = search(agent, (option(agent),))
    wheel = first.candidates[0].units[0].required_wheels[0]
    result = search(agent, (option(agent),), available_wheels=(wheel,))
    assert tuple((w.filename, w.sha256) for w in result.candidates[0].units[0].required_wheels) == (
        (wheel.filename, wheel.sha256),
    )
    assert result.candidates[0].units[0].new_downloads == ()


def test_candidate_selection_prefers_existing_python_with_equal_known_constraints(agent):
    profile = agent.model_copy(
        update={"requirements": agent.requirements.model_copy(update={"python_specifier": Fact()})}
    )
    result = search(
        profile,
        (
            option(
                profile,
                name="alternate",
                strategy="PYTHON_RUNTIME",
                units=(unit(python="3.10.16"),),
            ),
            option(profile, name="unchanged"),
        ),
    )
    assert result.recommended_candidate_id == "unchanged"
    assert all(not c.execution_verified for c in result.candidates)


def test_conflicting_lock_archive_hash_cannot_enter_resolution_plan(agent):
    with pytest.raises(ValueError, match="AMBIGUOUS_LOCK_WHEEL"):
        PortingManager().search_environment_compatibility(
            agent,
            locks=(lock("a", "1.0"), lock("a", "1.0").replace(b"a" * 64, b"b" * 64)),
            metadata=(meta("a"),),
            options=(option(agent),),
            current_python="3.12.14",
            current_versions={},
        )


def test_project_source_build_is_separate_from_available_registry_archives(agent):
    result = search(
        agent,
        (option(agent),),
        rows=(meta("a", origin="PROJECT"),),
        raw=b'[[package]]\nname="a"\nversion="1.0"\nsource={editable="."}\n',
    )
    report = result.candidates[0].units[0]
    assert report.wheel_builds == ("a==1.0",) and not report.required_wheels
    assert result.status == "PLAN_AVAILABLE" and not result.apply_automatically


def test_abi3_older_interpreter_tag_is_supported_but_future_python_is_not():
    target = CompatibilityTarget(
        python_version="3.12.14", compatible_tags=("cp310-abi3-manylinux_2_27_x86_64",)
    )
    assert target.python_version == "3.12.14"
    with pytest.raises(ValidationError):
        CompatibilityTarget(
            python_version="3.12.14", compatible_tags=("cp313-abi3-manylinux_2_27_x86_64",)
        )


def test_encoded_local_version_wheel_name_is_decoded_for_static_planning(agent):
    raw = lock("a", "1.0+cpu").replace(b"/a-1.0+cpu-", b"/a-1.0%2Bcpu-")
    result = search(agent, (option(agent),), rows=(meta("a", "1.0+cpu"),), raw=raw)
    candidate = result.candidates[0]
    assert candidate.units[0].required_wheels[0].filename == "a-1.0+cpu-py3-none-any.whl"
    assert not candidate.execution_verified


def test_encoded_cpu_source_keeps_exact_provenance_approval_boundary(agent):
    raw = lock("a", "1.0+cpu").replace(
        b"https://files.pythonhosted.org/packages/a-1.0+cpu-",
        b"https://download-r2.pytorch.org/whl/cpu/a-1.0%2Bcpu-",
    )
    with pytest.raises(ValueError, match="EXACT_DISTRIBUTION_SOURCE_APPROVAL_REQUIRED"):
        search(agent, (option(agent),), rows=(meta("a", "1.0+cpu"),), raw=raw)
