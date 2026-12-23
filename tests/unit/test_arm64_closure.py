"""ARM target selection and metadata-only authority; no network or emulator."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import vision_dependency_metadata as controller
from tests.unit.test_vision_metadata import document
from tests.unit.test_vision_metadata import review as review

from adaptive_agent_harness.contracts.base import Fact, content_hash, known
from adaptive_agent_harness.contracts.profiles import Dependency
from adaptive_agent_harness.porting.arm64_closure import (
    ARM64_ROOTS,
    classify_dependency,
    metadata_candidates,
    project_source_constraints,
    runtime_contract,
)
from adaptive_agent_harness.porting.manager import PortingManager


def select(data):
    return metadata_candidates(json.dumps(data).encode(), "pandas", "2.2.2")


@pytest.mark.parametrize(
    "tag", ["cp312-cp312-manylinux_2_17_aarch64", "cp38-abi3-manylinux2014_aarch64", "py3-none-any"]
)
def test_target_python_tags_never_imply_acquired_bytes_or_glibc(tag):
    result = select(document(tag=tag))
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["GLIBC"] == "UNKNOWN_TARGET_BASELINE"
    assert not result["candidates"][0]["ELF_RECORD_content_ABI_verified"]
    assert not result["dependency_lock_verified"] and not result["execution_authority"]


@pytest.mark.parametrize(
    "tag",
    [
        "cp312-cp312-manylinux_2_17_x86_64",
        "cp310-cp310-manylinux_2_17_aarch64",
        "cp313-abi3-manylinux_2_17_aarch64",
        "cp312-cp312-musllinux_1_2_aarch64",
    ],
)
def test_wrong_arch_python_and_libc_are_not_candidates(tag):
    assert not select(document(tag=tag))["candidates"]


@pytest.mark.parametrize("change", ["url", "hash", "size", "duplicate", "direct", "identity"])
def test_candidate_security_boundary(change):
    data = document(tag="cp312-cp312-manylinux_2_17_aarch64")
    if change == "url":
        data["urls"][0]["url"] = data["urls"][0]["url"].replace(
            "files.pythonhosted.org", "mirror.invalid"
        )
    elif change == "hash":
        data["urls"][0]["digests"]["sha256"] = "bad"
    elif change == "size":
        data["urls"][0]["size"] = True
    elif change == "duplicate":
        data["urls"].append(deepcopy(data["urls"][0]))
    elif change == "direct":
        data["info"]["requires_dist"] = ["fixture @ https://example.invalid/a.whl"]
    else:
        data["info"]["version"] = "other"
    with pytest.raises(ValueError):
        select(data)


def test_missing_metadata_or_yanked_is_never_complete():
    data = document(tag="cp312-cp312-manylinux_2_17_aarch64")
    data["info"]["requires_dist"] = None
    data["info"]["requires_python"] = None
    result = select(data)
    assert result["requires_dist"] is None
    assert not result["candidates"][0]["python_constraint_known"]
    data["urls"][0]["yanked"] = True
    assert not select(data)["candidates"]


def test_x86_source_and_pure_python_have_separate_reuse_and_runtime_states():
    row = {"name": "fixture", "version": "1", "status": "INCOMPATIBLE"}
    assert classify_dependency(row)["source_classification"] == "ARM64_INCOMPATIBLE"
    row["status"] = "STATIC_PURE_PYTHON_CANDIDATE_REUSE_APPROVAL_REQUIRED"
    row["wheel_tags"] = ["py3-none-any"]
    result = classify_dependency(row)
    assert result["source_classification"] == "ARM64_STATIC_COMPATIBLE"
    assert not result["runtime_verified"] and not result["reuse_approved"]
    contract = runtime_contract(
        {"packages": [row], "deployment_manifest": {}, "rollback_plan": {}}, {}
    )
    assert not contract["harness_generated"] and contract["image_digest"] is None
    assert contract["status"] == "BLOCKED_NOT_EXECUTABLE"
    row["wheel_tags"] = ["py2-none-any"]
    assert classify_dependency(row)["source_classification"] == "ARM64_ABI_UNKNOWN"


def test_source_constraints_use_arm_markers_and_do_not_create_lock(agent, tmp_path):
    binding = tmp_path / "metadata.json"
    binding.write_text(
        json.dumps(
            {
                "requirements": ["onlyarm>=2; platform_machine == 'aarch64'"],
                "metadata_sha256": "a" * 64,
            }
        )
    )
    lock = {
        "packages": [
            {
                "name": "numpy",
                "version": "1.26.4",
                "requires_python": ">=3.9",
                "binding_path": str(binding),
            }
        ]
    }
    agent = agent.model_copy(
        update={
            "requirements": agent.requirements.model_copy(update={"architecture": Fact()}),
            "dependencies": (Dependency(name="numpy", source="fixture"),),
        }
    )
    result = project_source_constraints(agent, lock)
    assert not result["dependency_lock_verified"]
    assert "ARM64_MARKERS" in result["scope"]
    assert any("onlyarm" in reason for reason in result["result"]["reasons"])


def test_existing_generator_is_plan_only_without_arm_image(container_inputs, tmp_path, monkeypatch):
    agent, target, _, _, _ = container_inputs
    target = target.model_copy(
        update={
            "hardware": target.hardware.model_copy(
                update={
                    "platform": target.hardware.platform.model_copy(
                        update={"architecture": known("aarch64", "declared fixture")}
                    ),
                }
            )
        }
    )
    path = tmp_path / "profile.json"
    path.write_text(json.dumps({"target": target.model_dump(mode="json")}))
    manager = PortingManager()
    monkeypatch.setattr(
        manager,
        "review_arm64_readiness",
        lambda *a: {"packages": [], "deployment_manifest": {}, "rollback_plan": {}},
    )
    result = manager.plan_arm64_runtime(
        agent, target, lock_path=tmp_path / "unused", lock_sha256="a" * 64, hardware_profile=path
    )
    assert not result["harness_generated"] and result["image_digest"] is None
    assert result["generator_hardware_plan"]
    path.write_text(json.dumps({"target": container_inputs[1].model_dump(mode="json")}))
    with pytest.raises(ValueError, match="PROFILE_CHANGED"):
        manager.plan_arm64_runtime(
            agent,
            target,
            lock_path=tmp_path / "unused",
            lock_sha256="a" * 64,
            hardware_profile=path,
        )


def test_native_request_set_includes_core_but_no_unreviewed_download():
    assert len(ARM64_ROOTS) == 9
    assert ("pydantic-core", "2.46.5") in ARM64_ROOTS
    with pytest.raises(ValueError, match="UNREVIEWED"):
        metadata_candidates(b"{}", "arbitrary", "1")


@pytest.mark.parametrize("fail_first", [True, False])
def test_arm_metadata_uses_existing_reservations_audit_and_restore(review, monkeypatch, fail_first):
    path, _, grants = review
    data = json.loads(path.read_bytes())
    scope = data["scope"]
    scope.update(
        operation="ARM64_EXACT_PYPI_METADATA_ONLY", maximum_requests=9, maximum_seconds=600
    )
    scope["requests"] = [
        {"name": n, "version": v, "url": f"https://pypi.org/pypi/{n}/{v}/json"}
        for n, v in ARM64_ROOTS
    ]
    scope["commands"] = [controller.curl_arguments(r["url"]) for r in scope["requests"]]
    data["scope_sha256"] = content_hash(scope)
    path.write_text(json.dumps(data))
    digest = controller.sha(path)
    for g in grants:
        g.update(subject_sha256=data["scope_sha256"], review_sha256=digest)
    calls = []

    def transport(url, target, timeout):
        index = len(calls)
        calls.append(url)
        assert (target.parent / f"reservation-{index}.json").exists()
        n, v = ARM64_ROOTS[index]
        body = document(n.replace("-", "_"), v, "cp312-cp312-manylinux_2_17_aarch64")
        body["info"]["name"] = n
        target.write_bytes(json.dumps(body).encode())
        return {"exit_code": 60 if fail_first else 0, "http_status": "200", "effective_url": url}

    def independent_fixture(argv, **kwargs):
        return SimpleNamespace(stdout=json.dumps(controller.restore(Path(argv[-1]))).encode())

    monkeypatch.setattr(controller.subprocess, "run", independent_fixture)
    result = controller.execute(path, digest, grants, transport=transport)
    assert len(calls) == result["requests_used"] == (1 if fail_first else 9)
    assert result["status"] == ("HALTED" if fail_first else "COMPLETED_METADATA_ONLY")
    assert not result["dependency_lock_verified"]
    assert controller.restore(path.parent / "execution")["read_only"]
    with pytest.raises(FileExistsError):
        controller.execute(path, digest, grants, transport=transport)
