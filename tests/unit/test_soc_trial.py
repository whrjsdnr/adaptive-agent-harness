"""Preparation/semantic-oracle tests; never import or execute the real SOC Agent."""

import copy
import hashlib
import json
import sys

import pytest
from tests.unit import test_soc_preparation

from adaptive_agent_harness.contracts import ContainerHarnessRequest, DependencyInstallation
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.porting.soc_evaluator import EXPECTED_FACTS, validate_facts
from adaptive_agent_harness.porting.soc_lock import resolved_requirements
from adaptive_agent_harness.porting.soc_trial import prepare_trial

soc_source = test_soc_preparation.soc_source


@pytest.mark.parametrize(
    "field,value",
    [
        ("waiting_for_human", False),
        ("response_execution", 1),
        ("reported_failures", 2),
        ("tool_evidence_bound", False),
        ("model_coverage", ["ready"]),
        ("human_reviews", 1),
        ("human_review_requests", 1),
        ("incidents", True),
        ("assessment_severity", "info"),
        ("integrity", "corrupted"),
    ],
)
def test_semantic_oracle_rejects_failed_quality_or_weakened_boundary(field, value):
    facts = copy.deepcopy(EXPECTED_FACTS)
    facts[field] = value
    with pytest.raises(ValueError, match="FUNCTIONAL_CONTRACT"):
        validate_facts(facts)


def test_prepared_trial_is_read_only_data_and_has_no_execution_authority(
    soc_source, tmp_path, host
):
    before = {p: p.read_bytes() for p in soc_source.rglob("*") if p.is_file()}
    report_path = prepare_trial(
        soc_source, tmp_path / "trial", host, image="python@sha256:" + "c" * 64
    )
    report = json.loads(report_path.read_bytes())
    package = report_path.parent / report["package"]
    manifest = ContainerHarnessBuilder().verify(package)
    request = ContainerHarnessRequest.model_validate_json(
        (report_path.parent / "trial-request.json").read_bytes()
    )
    plan = BaselinePlan.model_validate_json((report_path.parent / "trial-plan.json").read_bytes())
    assert request.argv == (
        "python",
        "-B",
        "/opt/harness/soc_evaluator.py",
        "/opt/data/input.jsonl",
    )
    assert request.data_requirement.requires_data.value
    assert (package / "data/input.jsonl").stat().st_mode & 0o777 == 0o444
    assert report["data_validation"]["valid_records"] == 10
    assert report["execution_approval"] is None and not report["agent_executed"]
    assert plan.warmups == 1 and plan.repetitions == 3
    assert request.network.effective_network_mode == "none" and not request.mounts
    assert (
        plan.evaluator_sha256
        == hashlib.sha256((package / "harness/soc_evaluator.py").read_bytes()).hexdigest()
    )
    assert (package / "harness/soc_evaluator.py").stat().st_mode & 0o777 == 0o444
    assert request.support_files["soc_evaluator.py"] == plan.evaluator_sha256
    assert manifest.specification_sha256 == report["specification_sha256"]
    assert "soc_agent" not in sys.modules
    assert before == {p: p.read_bytes() for p in soc_source.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "value",
    [
        "package>=1",
        "package==1 --extra-index-url=x",
        "package@https://example.invalid/x",
        "package==1\nother==2",
    ],
)
def test_dependency_pins_cannot_be_commands_or_unbounded_versions(value):
    with pytest.raises(ValueError):
        DependencyInstallation(
            mode="PROJECT", python_executable="python", resolved_requirements=(value,)
        )


def test_installer_and_support_assets_remain_exact_and_versioned(container_inputs, tmp_path):
    agent, target, host, compatibility, request = container_inputs
    payload = b'raise RuntimeError("Only a static fixture; never execute")\n'
    digest = hashlib.sha256(payload).hexdigest()
    request = request.model_copy(
        update={
            "support_files": {"validator.py": digest},
            "installation": DependencyInstallation(
                mode="PROJECT",
                python_executable="python",
                resolved_requirements=("uv-build==0.12.8",),
            ),
        }
    )
    specification = HarnessSpecificationGenerator().generate(
        agent, target, host, compatibility, request
    )
    builder = ContainerHarnessBuilder()
    with pytest.raises(ValueError, match="SUPPORT_VERSION"):
        builder.build(specification, agent, target, host, output_root=tmp_path)
    package = builder.build(
        specification,
        agent,
        target,
        host,
        output_root=tmp_path,
        support_files={"validator.py": payload},
    )
    assert builder.verify(package.directory)
    dockerfile = (package.directory / "Dockerfile").read_text()
    assert 'COPY --chown=0:0 ["harness/", "/opt/harness/"]' in dockerfile
    assert '"--only-binary=:all:"' in dockerfile and '"--no-build-isolation"' in dockerfile
    assert dockerfile.index("pip") < dockerfile.index("LABEL")
    (package.directory / "harness/validator.py").chmod(0o644)
    with pytest.raises(ValueError):
        builder.verify(package.directory)


def test_unresolved_runtime_dependency_blocks_preparation(soc_source):
    (soc_source / "uv.lock").write_text('[[package]]\nname="pydantic"\nversion="1.0"\n')
    with pytest.raises(ValueError, match="UNRESOLVED_RUNTIME"):
        resolved_requirements(soc_source)


def test_support_file_limit_fails_before_writing_partial_package(container_inputs, tmp_path):
    agent, target, host, compatibility, request = container_inputs
    before = set(tmp_path.iterdir())
    payload = b"# reviewed static fixture\n" * 1024
    request = request.model_copy(
        update={"support_files": {"large.py": hashlib.sha256(payload).hexdigest()}}
    )
    specification = HarnessSpecificationGenerator().generate(
        agent, target, host, compatibility, request
    )
    builder = ContainerHarnessBuilder(max_file_bytes=16384)
    with pytest.raises(ValueError, match="PACKAGE_LIMIT"):
        builder.build(
            specification,
            agent,
            target,
            host,
            output_root=tmp_path,
            support_files={"large.py": payload},
        )
    assert set(tmp_path.iterdir()) == before
