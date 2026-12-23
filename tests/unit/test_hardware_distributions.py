"""Offline distribution fixtures; these are not evidence for published CPU Wheels."""

import hashlib
import json

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import Dependency, EvidenceKind, Fact, TargetProfile, known
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.distributions import (
    DistributionVariant,
    HardwareEnvironmentOption,
    HardwareResolutionPlan,
    PackageHardwareEvidence,
)
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DistributionMetadata,
    NativeLibraryRequirement,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.profiles import ResourceCapacity, RuntimeInfo
from adaptive_agent_harness.porting.distributions import verify_distribution_metadata
from adaptive_agent_harness.porting.manager import PortingManager


def meta(name, deps=(), version="1.0", origin="WHEEL"):
    return DistributionMetadata(
        name=name,
        version=version,
        requires_python=">=3.12",
        requirements=deps,
        sha256=hashlib.sha256(json.dumps([name, deps, version]).encode()).hexdigest(),
        origin=origin,
        reference="offline fixture METADATA",
    )


def wheel(name="backend", version="1.0", tag="py3-none-any", variant="cpu"):
    filename = f"{name}-{version}-{tag}.whl"
    return WheelArtifact(
        name=name,
        version=version,
        filename=filename,
        size_bytes=100,
        sha256=hashlib.sha256(variant.encode()).hexdigest(),
        source_url="https://files.pythonhosted.org/packages/" + variant + "/" + filename,
    )


def variant(
    name="cpu",
    deps=(),
    compute="CPU_ONLY",
    package="backend",
    version="1.0",
    tag="py3-none-any",
    **kwargs,
):
    w = wheel(package, version, tag, name)
    return DistributionVariant(
        variant_id=name,
        requirement_name=package,
        wheel=w,
        metadata=meta(package, deps, version),
        metadata_for_wheel_sha256=w.sha256,
        compute=known(compute, "fixture declared backend", EvidenceKind.STATIC),
        evidence_references=("offline fixture evidence",),
        **kwargs,
    )


def lock():
    return b'[[package]]\nname="backend"\nversion="1.0"\n[[package]]\nname="gpu-lib"\nversion="1.0"\nwheels=[{url="https://files.pythonhosted.org/packages/gpu_lib-1.0-py3-none-any.whl",hash="sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",size=1000}]\n'


def option(name="cpu", scope="CPU_ONLY", ids=("cpu",), **kwargs):
    return HardwareEnvironmentOption(
        candidate_id=name,
        scope=scope,
        variant_ids=ids,
        installed_size_bytes=known(10000, "fixture observed disk", EvidenceKind.MEASURED),
        min_ram_bytes=known(2**30, "fixture minimum"),
        **kwargs,
    )


@pytest.fixture
def hardware_target(target):
    return target.model_copy(
        update={
            "hardware": target.hardware.model_copy(
                update={
                    "platform": target.hardware.platform.model_copy(
                        update={"abi": known("glibc 2.39", "fixture")}
                    ),
                    "resources": target.hardware.resources.model_copy(
                        update={"storage_available_bytes": known(2**30, "fixture")}
                    ),
                }
            ),
            "runtimes": tuple(
                r.model_copy(update={"python_abi": known("cp312", "fixture")})
                for r in target.runtimes
            ),
        }
    )


def run(
    agent,
    target,
    *,
    variants=None,
    options=None,
    metadata=None,
    rules=None,
    roots=(),
    budget=1000,
    tags=("py3-none-any", "cp312-cp312-manylinux_2_28_x86_64"),
):
    profile = agent.model_copy(
        update={"dependencies": (Dependency(name="backend", specifier=">=1", source="fixture"),)}
    )
    gpu = meta("gpu-lib")
    return PortingManager().resolve_hardware_environment(
        profile,
        target,
        context=CompatibilityTarget(
            python_version="3.12.14",
            compatible_tags=tags,
        ),
        locks=(lock(),),
        metadata=metadata or (meta("backend", ("gpu-lib",)), gpu),
        variants=variants if variants is not None else (variant(),),
        options=options if options is not None else (option(),),
        hardware_evidence=rules
        if rules is not None
        else (
            PackageHardwareEvidence(
                name="gpu-lib",
                metadata_sha256=gpu.sha256,
                category="GPU_LIBRARIES",
                reference="fixture",
            ),
        ),
        current_versions={"backend": "1.0", "gpu-lib": "1.0"},
        extra_requirements=roots,
        max_search_steps=budget,
    )


def test_cpu_variant_recalculates_graph_and_keeps_baseline(agent, hardware_target):
    before = agent.model_dump_json(), hardware_target.model_dump_json(), lock()
    result = run(
        agent,
        hardware_target,
        variants=(variant(), variant("cuda", ("gpu-lib",), "CUDA_ENABLED")),
        options=(option("full", "GENERAL", ("cuda",)), option()),
    )
    assert [r.status for r in result.candidates] == ["STATIC_FIT", "STATIC_FIT"]
    assert result.candidates[0].gpu_dependencies == ("gpu-lib",)
    assert result.candidates[1].gpu_dependencies == ()
    assert result.candidates[1].dependency_diff["gpu-lib"] == ("1.0", None)
    assert result.recommended_candidate_id == "cpu"
    assert result.candidates[0].declared_archive_bytes == 1100
    assert result.candidates[1].declared_archive_bytes == 100
    assert before == (agent.model_dump_json(), hardware_target.model_dump_json(), lock())
    assert HardwareResolutionPlan.model_validate_json(result.model_dump_json()) == result
    assert not result.apply_automatically


def test_gpu_unknown_can_consider_cpu_without_claiming_cuda_absent(agent, hardware_target):
    target = hardware_target.model_copy(
        update={"hardware": hardware_target.hardware.model_copy(update={"gpu_present": Fact()})}
    )
    result = run(agent, target)
    assert result.candidates[0].status == "STATIC_FIT"
    assert result.gpu_present.value is None and result.cuda_supported.value is None


@pytest.mark.parametrize("field", ["gpu_required", "cuda_required"])
def test_agent_required_gpu_is_never_removed_by_cpu_preference(agent, hardware_target, field):
    profile = agent.model_copy(
        update={
            "requirements": agent.requirements.model_copy(
                update={
                    "gpu_required": known(True, "fixture GPU requirement"),
                    field: known(True, "fixture GPU requirement"),
                }
            )
        }
    )
    result = run(profile, hardware_target)
    assert result.candidates[0].status == "UNSUPPORTED"
    assert "AGENT_GPU_OR_CUDA_REQUIREMENT_MUST_BE_PRESERVED" in result.candidates[0].reasons
    assert result.recommended_candidate_id is None


def test_unknown_agent_gpu_need_stays_unknown(agent, hardware_target):
    profile = agent.model_copy(
        update={"requirements": agent.requirements.model_copy(update={"gpu_required": Fact()})}
    )
    assert run(profile, hardware_target).candidates[0].status == "UNKNOWN"


def test_cuda_libraries_do_not_imply_required_gpu_hardware(agent, hardware_target):
    target = hardware_target.model_copy(
        update={
            "hardware": hardware_target.hardware.model_copy(
                update={"gpu_present": known(False, "fixture")}
            )
        }
    )
    result = run(
        agent,
        target,
        variants=(variant("cuda", ("gpu-lib",), "CUDA_ENABLED"),),
        options=(option("full", "GENERAL", ("cuda",)),),
    )
    assert result.candidates[0].status == "STATIC_FIT"
    assert result.gpu_requirement.value is False


@pytest.mark.parametrize(
    "gpu,cuda,expected",
    [(False, True, "UNSUPPORTED"), (True, None, "UNKNOWN"), (True, True, "STATIC_FIT")],
)
def test_cuda_required_variant_needs_actual_target_capabilities(
    agent, hardware_target, gpu, cuda, expected
):
    target = hardware_target.model_copy(
        update={
            "hardware": hardware_target.hardware.model_copy(
                update={"gpu_present": known(gpu, "fixture physical GPU")}
            ),
            "deployment": hardware_target.deployment.model_copy(
                update={"cuda": known(cuda, "fixture CUDA") if cuda is not None else Fact()}
            ),
        }
    )
    result = run(
        agent,
        target,
        variants=(variant("cuda", ("gpu-lib",), "CUDA_REQUIRED"),),
        options=(option("full", "GENERAL", ("cuda",)),),
    )
    assert result.candidates[0].status == expected
    assert result.cuda_supported.value is cuda


def test_active_gpu_dependency_blocks_cpu_only_even_with_cpu_label(agent, hardware_target):
    result = run(agent, hardware_target, variants=(variant(deps=("gpu-lib",)),))
    assert result.candidates[0].status == "UNSUPPORTED"
    assert any(
        r.startswith("ACTIVE_GPU_DISTRIBUTION_REQUIREMENTS") for r in result.candidates[0].reasons
    )


def test_missing_metadata_does_not_fallback_to_old_gpu_variant(agent, hardware_target):
    v = variant().model_copy(update={"metadata": None, "metadata_for_wheel_sha256": None})
    r = run(agent, hardware_target, variants=(v,)).candidates[0]
    assert r.status == "UNKNOWN" and not r.reconciliation.selected_versions
    assert r.declared_archive_bytes is None


def test_cache_metadata_not_promoted_to_bound_evidence(agent, hardware_target):
    v = variant().model_copy(update={"metadata_for_wheel_sha256": None})
    r = run(agent, hardware_target, variants=(v,)).candidates[0]
    assert r.status == "UNKNOWN"
    assert "VARIANT_WHEEL_METADATA_BINDING_REQUIRED:cpu" in r.reasons


@pytest.mark.parametrize(
    "field,value",
    [
        ("metadata_for_wheel_sha256", "d" * 64),
        ("requirement_name", "different-import-compatible-name"),
    ],
)
def test_wrong_archive_binding_or_distribution_alias_rejected(field, value):
    data = variant().model_dump(mode="json")
    data[field] = value
    with pytest.raises(ValidationError):
        DistributionVariant.model_validate(data)


def test_same_version_wheel_metadata_remains_per_archive(agent, hardware_target):
    variants = (variant("cpu"), variant("cuda", ("gpu-lib",), "CUDA_ENABLED"))
    result = run(
        agent,
        hardware_target,
        variants=variants,
        options=(option(), option("full", "GENERAL", ("cuda",))),
    )
    assert (
        result.candidates[0].metadata_sha256["backend==1.0"]
        != result.candidates[1].metadata_sha256["backend==1.0"]
    )
    assert (
        result.candidates[0].selected_distributions[0].wheel.sha256
        != result.candidates[1].selected_distributions[0].wheel.sha256
    )


def test_cpu_wheel_python_abi_mismatch_rejected(agent, hardware_target):
    v = variant(tag="cp311-cp311-manylinux_2_28_x86_64")
    result = run(agent, hardware_target, variants=(v,))
    assert result.candidates[0].status == "UNSUPPORTED"
    assert any("COMPATIBLE_WHEEL_REQUIRED" in r for r in result.candidates[0].reasons)


@pytest.mark.parametrize(
    "abi,expected", [("cp312", "STATIC_FIT"), ("pypy312", "UNSUPPORTED"), (None, "UNKNOWN")]
)
def test_stable_abi_requires_cpython_runtime_evidence(agent, hardware_target, abi, expected):
    target = hardware_target.model_copy(
        update={
            "runtimes": tuple(
                r.model_copy(update={"python_abi": known(abi, "fixture") if abi else None})
                for r in hardware_target.runtimes
            )
        }
    )
    result = run(
        agent,
        target,
        variants=(variant(tag="cp311-abi3-manylinux_2_28_x86_64"),),
        tags=("py3-none-any", "cp311-abi3-manylinux_2_28_x86_64"),
    )
    assert result.candidates[0].status == expected


def test_target_libc_floor_and_unknown_python_abi(agent, hardware_target):
    v = variant(tag="cp312-cp312-manylinux_2_28_x86_64")
    target = hardware_target.model_copy(
        update={
            "hardware": hardware_target.hardware.model_copy(
                update={
                    "platform": hardware_target.hardware.platform.model_copy(
                        update={"abi": known("glibc 2.17", "fixture")}
                    )
                }
            )
        }
    )
    assert run(agent, target, variants=(v,)).candidates[0].status == "UNSUPPORTED"
    target = hardware_target.model_copy(
        update={
            "runtimes": tuple(
                r.model_copy(update={"python_abi": Fact()}) for r in hardware_target.runtimes
            )
        }
    )
    assert run(agent, target, variants=(v,)).candidates[0].status == "UNKNOWN"


@pytest.mark.parametrize("field,value", [("os", "Windows"), ("architecture", "aarch64")])
def test_target_context_mismatch_is_not_hidden_by_host_tags(agent, hardware_target, field, value):
    target = hardware_target.model_copy(
        update={
            "hardware": hardware_target.hardware.model_copy(
                update={
                    "platform": hardware_target.hardware.platform.model_copy(
                        update={field: known(value, "fixture")}
                    )
                }
            )
        }
    )
    assert run(agent, target).candidates[0].status == "UNSUPPORTED"


@pytest.mark.parametrize("field,value", [("storage_available_bytes", 100), ("ram_bytes", 1024)])
def test_target_disk_and_ram_constraints(agent, hardware_target, field, value):
    target = hardware_target.model_copy(
        update={
            "hardware": hardware_target.hardware.model_copy(
                update={
                    "resources": hardware_target.hardware.resources.model_copy(
                        update={field: known(value, "fixture")}
                    )
                }
            )
        }
    )
    assert run(agent, target).candidates[0].status == "UNSUPPORTED"


def test_unknown_costs_are_not_replaced_by_archive_bytes(agent, hardware_target):
    opt = option().model_copy(update={"installed_size_bytes": Fact(), "min_ram_bytes": Fact()})
    r = run(agent, hardware_target, options=(opt,)).candidates[0]
    assert r.status == "UNKNOWN" and r.declared_archive_bytes == 100
    assert r.installed_size_bytes.value is None and r.min_ram_bytes.value is None


def test_native_library_absence_or_unknown_preserved(agent, hardware_target):
    for fact, status in ((known(False, "fixture"), "UNSUPPORTED"), (Fact(), "UNKNOWN")):
        v = variant(
            native_libraries=(
                NativeLibraryRequirement(
                    name="openmp", available=fact, evidence_reference="fixture"
                ),
            )
        )
        assert run(agent, hardware_target, variants=(v,)).candidates[0].status == status


def test_upstream_version_pin_cannot_be_overridden_by_cpu_selection(agent, hardware_target):
    result = run(
        agent, hardware_target, variants=(variant(version="2.0"),), roots=("backend==1.0",)
    )
    assert result.candidates[0].status == "CONFLICT"


def test_no_metadata_for_requested_extra_remains_unknown(agent, hardware_target):
    result = run(agent, hardware_target, roots=("backend[unconfirmed]",))
    assert result.candidates[0].status == "UNKNOWN"


def test_global_search_budget_is_bounded(agent, hardware_target):
    result = run(agent, hardware_target, options=(option(), option("other")), budget=1)
    assert result.candidates[1].reconciliation.status == "SEARCH_LIMIT"
    assert result.recommended_candidate_id is None


def test_unknown_variant_reference_is_rejected(agent, hardware_target):
    with pytest.raises(ValueError, match="INVALID_VARIANT_REFERENCE"):
        run(agent, hardware_target, options=(option(ids=("absent",)),))


def test_optional_profile_fields_preserve_legacy_serialization_hash(target):
    data = target.model_dump(mode="json")
    assert "storage_available_bytes" not in data["hardware"]["resources"]
    assert "python_abi" not in data["runtimes"][0]
    assert content_hash(TargetProfile.model_validate(data).model_dump(mode="json")) == content_hash(
        data
    )
    assert "storage_available_bytes" not in ResourceCapacity().model_dump()
    assert "python_abi" not in RuntimeInfo(name="python").model_dump()


def test_official_pytorch_provenance_accepts_encoded_local_version_only_as_data():
    w = wheel(version="1.0+cpu")
    value = w.model_dump(mode="json")
    value["source_url"] = "https://download.pytorch.org/whl/cpu/" + w.filename.replace("+", "%2B")
    assert WheelArtifact.model_validate(value).version == "1.0+cpu"
    for url in (
        "https://evil.example/whl/" + w.filename,
        "https://download.pytorch.org.evil/whl/" + w.filename,
        "https://user@download.pytorch.org/whl/" + w.filename,
        "https://download.pytorch.org/whl/%2e%2e/" + w.filename,
    ):
        with pytest.raises(ValidationError):
            WheelArtifact.model_validate(value | {"source_url": url})


def test_variant_compute_label_requires_evidence():
    data = variant().model_dump(mode="json")
    data["evidence_references"] = []
    with pytest.raises(ValidationError):
        DistributionVariant.model_validate(data)


def test_unknown_profile_fields_roundtrip_without_timestamp_drift(target):
    changed = target.model_copy(
        update={
            "hardware": target.hardware.model_copy(
                update={
                    "resources": target.hardware.resources.model_copy(
                        update={"storage_available_bytes": Fact()}
                    )
                }
            )
        }
    )
    assert TargetProfile.model_validate_json(changed.model_dump_json()) == changed
    assert TargetProfile.model_validate_json(target.model_dump_json()) == target


def test_explicit_gpu_requirement_blocks_cpu_build_even_in_general_scope(agent, hardware_target):
    profile = agent.model_copy(
        update={
            "requirements": agent.requirements.model_copy(
                update={"gpu_required": known(True, "fixture")}
            )
        }
    )
    result = run(profile, hardware_target, options=(option(scope="GENERAL"),))
    assert result.candidates[0].status == "UNSUPPORTED"


def test_full_disk_zero_is_a_real_capacity_not_unknown(agent, hardware_target):
    target = hardware_target.model_copy(
        update={
            "hardware": hardware_target.hardware.model_copy(
                update={
                    "resources": hardware_target.hardware.resources.model_copy(
                        update={"storage_available_bytes": known(0, "fixture")}
                    )
                }
            )
        }
    )
    assert run(agent, target).candidates[0].status == "UNSUPPORTED"


def test_variant_min_ram_cannot_be_hidden_by_environment_summary(agent, hardware_target):
    v = variant(min_ram_bytes=known(100 * 2**30, "fixture"))
    assert run(agent, hardware_target, variants=(v,)).candidates[0].status == "UNSUPPORTED"


def test_estimated_install_size_cannot_be_reported_as_measured():
    data = option().model_dump(mode="json")
    data["installed_size_bytes"] = known(100, "estimate", EvidenceKind.ESTIMATED).model_dump(
        mode="json"
    )
    with pytest.raises(ValidationError):
        HardwareEnvironmentOption.model_validate(data)


def test_wrong_hardware_metadata_proof_is_unknown_not_cpu_fit(agent, hardware_target):
    rule = PackageHardwareEvidence(
        name="backend",
        metadata_sha256="f" * 64,
        category="GPU_LIBRARIES",
        reference="wrong fixture",
    )
    r = run(agent, hardware_target, rules=(rule,)).candidates[0]
    assert r.status == "UNKNOWN" and "HARDWARE_METADATA_EVIDENCE_MISMATCH:backend" in r.reasons


def test_replacement_preserves_markers_and_optional_extras(agent, hardware_target):
    v = variant(deps=("gpu-lib; extra=='accelerator'",))
    v = v.model_copy(
        update={"metadata": v.metadata.model_copy(update={"provides_extras": ("accelerator",)})}
    )
    assert run(agent, hardware_target, variants=(v,)).candidates[0].gpu_dependencies == ()
    r = run(agent, hardware_target, variants=(v,), roots=("backend[accelerator]",)).candidates[0]
    assert r.status == "UNSUPPORTED" and r.gpu_dependencies == ("gpu-lib",)


def test_pinned_raw_metadata_is_checked_without_executing_code(tmp_path):
    raw = b'Name: backend\nVersion: 1.0\nRequires-Python: >=3.12\nProvides-Extra: test\nRequires-Dist: gpu-lib; extra=="test"\n\nraise RuntimeError("not code")\n'
    w = wheel().model_copy(update={"metadata_sha256": hashlib.sha256(raw).hexdigest()})
    m = verify_distribution_metadata(w, raw, reference="fixture")
    assert m.origin == "WHEEL" and m.provides_extras == ("test",)
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError, match="HASH"):
        verify_distribution_metadata(w, raw + b"changed", reference="fixture")
    wrong = w.model_copy(
        update={
            "name": "other",
            "filename": "other-1.0-py3-none-any.whl",
            "source_url": "https://files.pythonhosted.org/packages/other-1.0-py3-none-any.whl",
        }
    )
    with pytest.raises(ValueError, match="IDENTITY"):
        verify_distribution_metadata(wrong, raw, reference="fixture")


def test_no_unreviewed_direct_url_can_enter_verified_metadata():
    raw = b"Name: backend\nVersion: 1.0\nRequires-Dist: custom @ https://evil.example/code.whl\n"
    w = wheel().model_copy(update={"metadata_sha256": hashlib.sha256(raw).hexdigest()})
    with pytest.raises(ValueError, match="DIRECT_DEPENDENCY"):
        verify_distribution_metadata(w, raw, reference="fixture")
