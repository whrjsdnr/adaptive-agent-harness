"""Generic static adaptation never turns metadata or caller booleans into authority."""

import hashlib

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DistributionMetadata,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.hardware_planning import AgentAdaptationAssessment
from adaptive_agent_harness.contracts.profiles import Dependency
from adaptive_agent_harness.porting.dependencies import (
    canonical_version_map,
    metadata_semantically_equal,
    requirement_semantic_key,
)
from adaptive_agent_harness.porting.manager import PortingManager


def context():
    return CompatibilityTarget(python_version="3.12.14", compatible_tags=("py3-none-any",))


def metadata(name="different_pkg", requirements=(), version="1.0", sha="b" * 64):
    return DistributionMetadata(
        name=name,
        version=version,
        requires_python=">=3.9",
        requirements=requirements,
        sha256=sha,
        reference="inert fixture METADATA",
        origin="WHEEL",
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (
            'demo_pkg[a_b]>=1.0; (os_name == "nt") and extra == "dev"',
            'demo-pkg[a-b]>=1; extra == "dev" and os_name == "nt"',
        ),
        ("different==1.0.0", "different==1"),
        ("other>=2,<3", "OTHER<3.0,>=2.0"),
    ],
)
def test_generic_requirement_semantics(left, right):
    assert requirement_semantic_key(left) == requirement_semantic_key(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("pkg~=1.0", "pkg~=1.0.0"),
        ("pkg===1.0", "pkg===1"),
        ("pkg==1.0.*", "pkg==1.*"),
        ('pkg; os_name=="nt"', 'pkg; os_name=="posix"'),
    ],
)
def test_semantic_differences_not_erased(left, right):
    assert requirement_semantic_key(left) != requirement_semantic_key(right)


def test_same_semantics_is_not_same_artifact():
    left = metadata(requirements=("extra_pkg>=1.0",))
    right = metadata("different-pkg", ("extra-pkg>=1",), version="1.0.0", sha="c" * 64)
    assert metadata_semantically_equal(left, right)
    assert left.sha256 != right.sha256  # Caller must still verify pinned provenance/bytes.


def test_conflicting_canonical_aliases_fail():
    assert canonical_version_map({"a_b": "1.0", "a-b": "1.0.0"}) == {"a-b": "1.0"}
    with pytest.raises(ValueError, match="AMBIGUOUS_CANONICAL"):
        canonical_version_map({"a_b": "1", "a-b": "2"})


def test_same_sha_cannot_hide_different_dependency_graph(agent, target):
    with pytest.raises(ValueError, match="AMBIGUOUS_DISTRIBUTION_METADATA"):
        PortingManager().assess_agent_adaptation(
            agent,
            target,
            context=context(),
            metadata=(metadata(), metadata(requirements=("unreviewed>=2",))),
        )


def test_assessment_uses_all_backends_and_preserves_runtime_gates(container_inputs):
    agent, target, host, _, request = container_inputs
    result = PortingManager().assess_agent_adaptation(
        agent, target, context=context(), host=host, request=request
    )
    assert result.harness_specification is not None
    assert result.dependency_result["status"] == "SATISFIABLE"
    assert any("generate" in name for name in result.backend_calls)
    assert (
        not result.runtime_verified
        and not result.dependency_lock_verified
        and not result.execution_authority
    )
    assert "EXACT_RUNTIME_APPROVAL_REQUIRED" in {b.code for b in result.blockers}


def test_source_target_and_environment_cannot_be_rebound(agent, target):
    manager = PortingManager()
    with pytest.raises(ValueError, match="INPUT_BINDING"):
        manager.assess_agent_adaptation(
            agent,
            target,
            context=context(),
            runtime_evidence={
                "agent_source_sha256": "0" * 64,
                "target_sha256": content_hash(target.model_dump(mode="json")),
            },
        )
    with pytest.raises(ValueError, match="ENVIRONMENT_HASH"):
        manager.assess_agent_adaptation(
            agent,
            target,
            context=context(),
            runtime_evidence={
                "agent_source_sha256": agent.source.content_sha256,
                "target_sha256": content_hash(target.model_dump(mode="json")),
                "environment_sha256": "0" * 64,
                "environment": {"changed": True},
            },
        )


def test_declared_runtime_success_does_not_grant_it(agent, target):
    evidence = {
        "agent_source_sha256": agent.source.content_sha256,
        "target_sha256": content_hash(target.model_dump(mode="json")),
        "runtime_verified": True,
        "dependency_lock_verified": True,
        "execution_authority": True,
    }
    result = PortingManager().assess_agent_adaptation(
        agent, target, context=context(), runtime_evidence=evidence
    )
    assert (
        not result.runtime_verified
        and not result.dependency_lock_verified
        and not result.execution_authority
    )
    with pytest.raises(ValidationError):
        AgentAdaptationAssessment.model_validate(
            {**result.model_dump(), "execution_authority": True}
        )


def test_reported_policy_is_never_a_package_exception(agent, target):
    artifact = WheelArtifact(
        name="unrelated",
        version="1.0",
        filename="unrelated-1.0-py3-none-any.whl",
        sha256=hashlib.sha256(b"fixture").hexdigest(),
        size_bytes=7,
        metadata_sha256="a" * 64,
    )
    row = {
        "artifact": artifact.model_dump(mode="json"),
        "record": {"record_valid": True},
        "policy_findings": ["CONTENT_POLICY_REJECTED:unrelated/examples.py"],
    }
    result = PortingManager().assess_agent_adaptation(
        agent, target, context=context(), artifact_reports=(row,)
    )
    block = next(b for b in result.blockers if b.code.startswith("CONTENT_POLICY"))
    assert block.packages == ("unrelated",) and block.approval_required
    assert not result.execution_authority


def test_static_marker_target_is_forwarded(agent, target):
    agent = agent.model_copy(
        update={
            "dependencies": (
                Dependency(name="choice", specifier="==1", source="inert fixture contract"),
            )
        }
    )
    result = PortingManager().assess_agent_adaptation(
        agent,
        target,
        context=context(),
        locks=(b'[[package]]\nname="choice"\nversion="1"\n',),
        metadata=(
            metadata("choice", ('unavailable; platform_machine == "aarch64"',), version="1"),
        ),
    )
    assert result.dependency_result["status"] == "SATISFIABLE"
    assert not any(
        e["active"] for e in result.dependency_result["edges"] if "unavailable" in e["requirement"]
    )


def test_target_architecture_mismatch_fails_before_resolution(agent, target):
    ctx = CompatibilityTarget(
        python_version="3.12.14", architecture="aarch64", compatible_tags=("py3-none-any",)
    )
    with pytest.raises(ValueError, match="TARGET_CONTEXT"):
        PortingManager().assess_agent_adaptation(agent, target, context=ctx)


@pytest.mark.parametrize("layout", ["pyproject", "requirements", "stdlib"])
def test_independent_agent_layouts_use_same_composition(tmp_path, host, target, layout):
    from adaptive_agent_harness.analyzer.agent import AgentAnalyzer

    source = tmp_path / layout
    source.mkdir()
    (source / "app.py").write_text('raise RuntimeError("AGENT_MUST_NOT_IMPORT")\n')
    if layout == "pyproject":
        (source / "pyproject.toml").write_text(
            '[project]\nname="layout-one"\nrequires-python=">=3.9"\ndependencies=["alternate>=1"]\n'
        )
    elif layout == "requirements":
        (source / "requirements.txt").write_text("alternate==1.0\n")
    profile = AgentAnalyzer().analyze(source, include_requirement_analysis=True)
    lock = b'[[package]]\nname="alternate"\nversion="1.0"\n'
    result = PortingManager().assess_agent_adaptation(
        profile, target, context=context(), locks=(lock,), metadata=(metadata("alternate"),)
    )
    assert result.dependency_result["status"] == "SATISFIABLE"
    assert not result.runtime_verified and not result.execution_authority
    assert result.automation == "AAH_AUTOMATED"


def test_elf_header_overrides_a_pure_filename_tag(agent, target):
    artifact = WheelArtifact(
        name="other",
        version="1.0",
        filename="other-1.0-py3-none-any.whl",
        sha256="a" * 64,
        size_bytes=7,
        metadata_sha256="b" * 64,
    )
    result = PortingManager().assess_agent_adaptation(
        agent,
        target,
        context=context(),
        artifact_reports=(
            {
                "artifact": artifact.model_dump(mode="json"),
                "record": {"record_valid": True},
                "native_files": [{"elf": {"machine": 183}}],
            },
        ),
    )
    assert "ELF_TARGET_ARCHITECTURE_MISMATCH" in {x.code for x in result.blockers}


def native(path, needed=(), definitions=(), requirements=None, machine=62, soname=None):
    return {
        "path": path,
        "sha256": hashlib.sha256(path.encode()).hexdigest(),
        "machine": machine,
        "needed": needed,
        "soname": soname,
        "version_definitions": definitions,
        "version_requirements": requirements or {},
    }


def test_native_candidates_match_exact_soname_and_versions():
    from adaptive_agent_harness.porting.oci_rootfs import assess_native_dependency_graph

    consumer = native(
        "pkg/extension.so", ("libdemo-hashed.so",), requirements={"libdemo-hashed.so": ("ABI_2",)}
    )
    unrelated = native("lib/libunrelated.so", definitions=("ABI_2",))
    wrong = native("lib/libdemo-hashed.so", definitions=("ABI_1",), soname="libdemo-hashed.so")
    result = assess_native_dependency_graph((consumer,), (unrelated, wrong))
    assert result["unresolved_versions"] and not result["runtime_verified"]
    result = assess_native_dependency_graph(
        (native("pkg/x.so", ("libdemo-otherhash.so",)),), (wrong,)
    )
    assert result["missing_sonames"] == ["libdemo-otherhash.so"]


def test_native_roots_missing_architecture_and_aliases_fail_closed():
    from adaptive_agent_harness.porting.oci_rootfs import assess_native_dependency_graph

    consumer = native("pkg/extension.so", ("libthing.so.1",))
    provider = native("lib/libthing.so.1.2", soname="libthing.so.1", machine=183)
    result = assess_native_dependency_graph((consumer,), (provider,))
    assert result["architecture_mismatches"]
    with pytest.raises(ValueError, match="ROOT_UNKNOWN"):
        assess_native_dependency_graph((consumer,), (), roots=("missing.so",))
    with pytest.raises(ValueError, match="CONFLICT"):
        assess_native_dependency_graph((consumer,), ({**consumer, "sha256": "b" * 64},))
    assert assess_native_dependency_graph((native("pkg/a.so", machine=None),), ())[
        "consumer_architecture_unknown"
    ]


def test_native_path_escape_and_orphan_versions_are_not_ignored():
    from adaptive_agent_harness.porting.oci_rootfs import assess_native_dependency_graph

    with pytest.raises(ValueError, match="PATH"):
        assess_native_dependency_graph((native("../escape.so"),), ())
    result = assess_native_dependency_graph(
        (native("a.so", requirements={"libhidden.so": ("ABI_7",)}),), ()
    )
    assert result["unresolved_versions"]


def test_native_catalog_bounds_and_noninteger_machine_are_rejected():
    from adaptive_agent_harness.porting.oci_rootfs import assess_native_dependency_graph

    with pytest.raises(ValueError, match="EDGE_LIMIT"):
        assess_native_dependency_graph((native("a.so", ("b.so",) * 32769),), ())
    with pytest.raises(ValueError, match="MACHINE"):
        assess_native_dependency_graph((native("a.so", machine=62.0),), ())
    with pytest.raises(ValueError, match="SONAME"):
        assess_native_dependency_graph((native("a.so", soname=["a.so", "b.so"]),), ())
