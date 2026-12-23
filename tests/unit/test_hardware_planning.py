"""Static planning and authorization boundaries; never import or execute fixture Agents."""

import hashlib

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine
from adaptive_agent_harness.contracts import (
    AgentProfile,
    CompatibilityReport,
    Fact,
    OperationalRequirements,
    ResourceLimits,
    TargetProfile,
    known,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.hardware_planning import (
    HardwareHarnessPlan,
    PlanningField,
    PortingConnectionPlan,
    StaticAdaptationPlan,
)
from adaptive_agent_harness.contracts.requirements import RequirementType as T
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.porting.manager import PortingManager


def alter(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


def analyze(tmp_path, source, requirements=None):
    (tmp_path / "app.py").write_text(source)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="existing-agent"\nrequires-python=">=3.12,<3.13"\n'
    )
    return AgentAnalyzer().analyze(
        tmp_path,
        operational_requirements=requirements,
        include_requirement_analysis=True,
    )


def checks(report):
    return {c.check.area: c for c in report.checks}


def options(plan):
    return {o.field: o for o in plan.options}


def test_explicit_cpu_candidate_with_evidence_and_unknown_connections(tmp_path, agent, target):
    profile = analyze(tmp_path, 'raise RuntimeError("never execute")\n', agent.requirements)
    report = CompatibilityEngine().assess_evidence(profile, target)
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target, compatibility=report)
    rows = checks(report)
    assert rows["cpu_capacity"].check.verdict == "FIT"
    assert rows["gpu"].check.verdict == "FIT"
    assert report.report.verdict == "UNKNOWN"  # No evidence of absence of external requirements.
    assert plan.resource_limits == ResourceLimits(
        cpu_cores=2, ram_bytes=2**30, created_at=plan.resource_limits.created_at
    )
    assert plan.python_versions == ("3.12.14",)
    assert plan.network == "none" and not plan.gpu_access_granted
    assert plan.performance_improvement is None and not plan.execution_authorized
    cpu = rows["cpu_capacity"]
    assert cpu.operational_fields == ("min_cpu_cores",)
    assert cpu.requirements
    evidence = {row.requirement_id: row for row in profile.requirement_analysis.requirements}
    for reference in cpu.requirements:
        assert reference.evidence_id == content_hash(
            evidence[reference.requirement_id].model_dump(mode="json")
        )
    assert cpu.target_evidence[0].path == "hardware.resources.cpu_cores"
    assert cpu.target_evidence[0].snapshot["value"] == 8
    assert all(c.validation_conditions for c in report.checks)


@pytest.mark.parametrize("source", ["import torch\n", "import torch\ntorch.cuda.is_available()\n"])
def test_gpu_import_and_query_never_become_requirement(tmp_path, target, source):
    profile = analyze(tmp_path, source)
    target = alter(target, hardware=alter(target.hardware, gpu_present=known(False, "target")))
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert options(plan)[PlanningField.GPU].verdict == "UNKNOWN"
    assert options(plan)[PlanningField.GPU].proposed_value is None
    assert not plan.gpu_access_granted
    assert plan.resource_limits is None


def test_explicit_gpu_requirement_is_preserved_but_not_authorized(tmp_path, agent, target):
    requirements = alter(agent.requirements, gpu_required=known(True, "explicit manifest"))
    profile = analyze(tmp_path, "pass\n", requirements)
    target = alter(target, hardware=alter(target.hardware, gpu_present=known(False, "target")))
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert plan.compatibility.report.verdict == "UNSUPPORTED"
    assert options(plan)[PlanningField.GPU].proposed_value is True
    assert options(plan)[PlanningField.GPU].verdict == "UNSUPPORTED"
    assert plan.resource_limits is None and not plan.gpu_access_granted
    adaptation = CandidatePlanner().plan_static_adaptation(profile, target, plan)
    assert any(s.disposition == "UNSUPPORTED" for s in adaptation.steps)
    assert not adaptation.agent_code_change_proposed


def test_connections_are_bound_to_observations_without_permissions(tmp_path, agent, target):
    profile = analyze(
        tmp_path,
        "import requests\nimport joblib\nimport subprocess\n"
        'with open("input.csv") as f: pass\n'
        'requests.get("https://private.invalid")\n'
        'joblib.load("model.joblib")\nsubprocess.run(["never-execute"])\n',
        agent.requirements,
    )
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    connection = PortingManager().plan_connections(profile, target, plan)
    kinds = {item.requirement_type for item in connection.items}
    assert {
        T.DATA_INPUT,
        T.FILESYSTEM,
        T.NETWORK,
        T.EXTERNAL_API,
        T.TOOL,
        T.MODEL_ARTIFACT,
    } <= kinds
    assert all(item.required.value is None and not item.access_granted for item in connection.items)
    assert any(item.disposition == "NEEDS_BINDING" for item in connection.items)
    assert any(item.disposition == "UNKNOWN" for item in connection.items)
    assert "private.invalid" not in connection.model_dump_json()
    assert "never-execute" not in connection.model_dump_json()
    assert plan.network == "none" and not plan.filesystem_access_granted
    restored = PortingConnectionPlan.model_validate_json(connection.model_dump_json())
    assert restored == connection


@pytest.mark.parametrize("field,value", [("cpu_cores", 1), ("ram_bytes", 512)])
def test_physical_shortage_cannot_be_fixed_by_static_plan(tmp_path, agent, target, field, value):
    profile = analyze(tmp_path, "pass\n", agent.requirements)
    target = alter(
        target,
        hardware=alter(
            target.hardware,
            resources=alter(target.hardware.resources, **{field: known(value, "target")}),
        ),
    )
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert plan.compatibility.report.verdict == "UNSUPPORTED"
    assert plan.resource_limits is None


def test_simulated_limit_and_physical_capacity_remain_separate(tmp_path, agent, host):
    profile = analyze(tmp_path, "pass\n", agent.requirements)
    target = TargetProfile.simulate_resources(
        host, ResourceLimits(cpu_cores=1, ram_bytes=2**30), "tight"
    )
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert options(plan)[PlanningField.CPU].verdict == "ADAPT_REQUIRED"
    assert options(plan)[PlanningField.CPU].proposed_value is None
    assert plan.resource_limits.cpu_cores is None
    assert plan.resource_ceiling.cpu_cores == 1
    assert "simulated_limits" in [
        r.path for r in checks(plan.compatibility)["cpu_capacity:simulation"].target_evidence
    ]


def test_unknown_capacity_is_not_replaced_with_simulated_capacity(tmp_path, agent, host):
    profile = analyze(tmp_path, "pass\n", agent.requirements)
    target = TargetProfile.simulate_resources(
        host, ResourceLimits(cpu_cores=2, ram_bytes=2**30), "unknown"
    )
    target = alter(
        target,
        hardware=alter(
            target.hardware,
            resources=alter(target.hardware.resources, cpu_cores=Fact(), ram_bytes=Fact()),
        ),
    )
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert plan.resource_limits is None and plan.resource_ceiling is None


@pytest.mark.parametrize("version", ["3.11.9", "latest"])
def test_runtime_candidates_only_use_matching_confirmed_versions(tmp_path, target, version):
    profile = analyze(tmp_path, "pass\n")
    target = alter(target, runtimes=(alter(target.runtimes[0], version=known(version, "target")),))
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert not plan.python_versions
    assert options(plan)[PlanningField.PYTHON].proposed_value is None
    assert options(plan)[PlanningField.PYTHON].verdict == (
        "UNKNOWN" if version == "latest" else "ADAPT_REQUIRED"
    )


def test_plan_consumers_reject_changed_target_and_evidence(tmp_path, agent, target):
    profile = analyze(tmp_path, "pass\n", agent.requirements)
    generator = HarnessSpecificationGenerator()
    plan = generator.plan_hardware(profile, target)
    target2 = alter(target, name="changed target")
    for consume in (CandidatePlanner().plan_static_adaptation, PortingManager().plan_connections):
        with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
            consume(profile, target2, plan)
    bad = plan.compatibility.model_copy(update={"analysis_sha256": "a" * 64})
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        generator.plan_hardware(profile, target, compatibility=bad)
    # A saved report cannot be attached to another source or changed operational requirements.
    changed = profile.model_copy(update={"requirements": OperationalRequirements()})
    with pytest.raises(ValidationError, match="PROFILE_MISMATCH"):
        generator.plan_hardware(changed, target)


@pytest.mark.parametrize(
    "field,value",
    [
        ("network", "bridge"),
        ("privileged", True),
        ("gpu_access_granted", True),
        ("filesystem_access_granted", True),
        ("execution_authorized", True),
        ("performance_improvement", 15),
        ("shell_command", "never-run"),
    ],
)
def test_plan_cannot_grant_privileges_or_performance_claims(agent, target, field, value):
    plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
    with pytest.raises(ValidationError):
        HardwareHarnessPlan.model_validate({**plan.model_dump(), field: value})


def test_resource_tampering_and_unknown_patch_fields_are_rejected(agent, target):
    plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
    data = plan.model_dump()
    data["resource_limits"]["cpu_cores"] = 100
    with pytest.raises(ValidationError, match="TARGET_RESOURCE_LIMIT"):
        HardwareHarnessPlan.model_validate(data)
    data = plan.model_dump()
    data["options"][0]["field"] = "security.privileged"
    with pytest.raises(ValidationError):
        HardwareHarnessPlan.model_validate(data)
    # Even an in-range forged resource candidate must match the evidence-derived plan.
    tampered = alter(plan, resource_limits=ResourceLimits(cpu_cores=3, ram_bytes=2**30))
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        CandidatePlanner().plan_static_adaptation(agent, target, tampered)


def test_legacy_json_api_and_determinism(agent, target):
    before = agent.model_dump_json()
    old_report = CompatibilityEngine().assess(agent, target)
    plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
    second = HarnessSpecificationGenerator().plan_hardware(agent, target)
    assert content_hash(plan.model_dump(mode="json")) == content_hash(
        second.model_dump(mode="json")
    )
    assert agent.model_dump_json() == before
    assert AgentProfile.model_validate_json(before) == agent
    assert "requirement_analysis" not in before
    assert CompatibilityEngine().assess(agent, target).model_dump(
        exclude={"created_at", "checks"}
    ) == old_report.model_dump(exclude={"created_at", "checks"})
    assert CompatibilityReport.model_validate_json(old_report.model_dump_json()) == old_report
    assert HardwareHarnessPlan.model_validate_json(plan.model_dump_json()) == plan
    adaptation = CandidatePlanner().plan_static_adaptation(agent, target, plan)
    assert StaticAdaptationPlan.model_validate_json(adaptation.model_dump_json()) == adaptation
    assert not adaptation.measured_optimization and not adaptation.execution_authorized


def test_planning_does_not_touch_originals_or_read_live_environment(
    tmp_path, agent, target, monkeypatch
):
    profile = analyze(tmp_path, "pass\n", agent.requirements)
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    monkeypatch.setenv("SECRET_UNRELATED", "must-not-appear")
    generator = HarnessSpecificationGenerator()
    plan = generator.plan_hardware(profile, target)
    CandidatePlanner().plan_static_adaptation(profile, target, plan)
    PortingManager().plan_connections(profile, target, plan)
    assert before == {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()
    }
    assert "must-not-appear" not in plan.model_dump_json()


def test_configuration_hints_do_not_supply_resource_minima(tmp_path, target):
    (tmp_path / "config.json").write_text('{"cpu_cores":4,"ram_bytes":1024,"gpu":true}')
    profile = analyze(tmp_path, "pass\n")
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert plan.resource_limits is None
    assert options(plan)[PlanningField.CPU].verdict == "UNKNOWN"
    assert options(plan)[PlanningField.GPU].proposed_value is None
    assert any(r.source_file == "config.json" for r in profile.requirement_analysis.of_type(T.CPU))


def test_platform_and_operational_evidence_binding(tmp_path, agent, target):
    requirements = alter(agent.requirements, architecture=known("aarch64", "explicit manifest"))
    profile = analyze(tmp_path, "pass\n", requirements)
    report = CompatibilityEngine().assess_evidence(profile, target)
    check = checks(report)["architecture"]
    assert check.check.verdict == "UNSUPPORTED"
    declared = check.operational_evidence[0]
    assert declared.requirement_id and declared.field == "architecture"
    assert declared.fact["value"] == "aarch64"
    assert declared.evidence_id == content_hash(requirements.architecture.model_dump(mode="json"))
    assert check.target_evidence[0].snapshot["value"] == "x86_64"


def test_runtime_alternatives_not_guessed_or_ranked_by_performance(tmp_path, target):
    profile = analyze(tmp_path, "pass\n")
    target = alter(
        target,
        runtimes=(
            *target.runtimes,
            alter(target.runtimes[0], version=known("3.12.13", "second declared runtime")),
        ),
    )
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    assert plan.python_versions == ("3.12.13", "3.12.14")
    assert options(plan)[PlanningField.PYTHON].proposed_value is None
    assert plan.performance_improvement is None


def test_target_and_requirement_evidence_tampering_rejected(agent, target):
    engine = CompatibilityEngine()
    report = engine.assess_evidence(agent, target)
    data = report.model_dump(mode="json")
    data["checks"][0]["target_evidence"][0]["snapshot"]["value"] = "other-os"
    with pytest.raises(ValidationError, match="TARGET_EVIDENCE_HASH_MISMATCH"):
        type(report).model_validate(data)
    data = report.model_dump(mode="json")
    data["checks"][-1]["requirements"][0]["evidence_id"] = "b" * 64
    with pytest.raises(ValidationError, match="COMPATIBILITY_CHECK_HASH_MISMATCH"):
        type(report).model_validate(data)
    # Recomputing a public integrity hash cannot confer semantic validity or approval.
    check = data["checks"][-1]
    check["check_id"] = content_hash({k: v for k, v in check.items() if k != "check_id"})
    tampered = type(report).model_validate(data)
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        engine.validate_evidence(agent, target, tampered)


def test_source_and_configuration_evidence_changes_invalidate_plan(tmp_path, agent, target):
    profile = analyze(tmp_path, "pass\n", agent.requirements)
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    (tmp_path / "config.json").write_text('{"input_path":"private.csv"}')
    new_profile = AgentAnalyzer().analyze(
        tmp_path,
        agent_id=profile.agent_id,
        operational_requirements=agent.requirements,
        include_requirement_analysis=True,
    )
    assert profile.source.content_sha256 == new_profile.source.content_sha256
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        PortingManager().plan_connections(new_profile, target, plan)
    (tmp_path / "app.py").write_text("pass\n# changed\n")
    new_profile = AgentAnalyzer().analyze(
        tmp_path,
        agent_id=profile.agent_id,
        operational_requirements=agent.requirements,
        include_requirement_analysis=True,
    )
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        CandidatePlanner().plan_static_adaptation(new_profile, target, plan)


def test_static_plan_not_an_executable_specification(agent, target):
    from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification

    plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
    with pytest.raises(ValidationError):
        ContainerHarnessSpecification.model_validate_json(plan.model_dump_json())
    connection = PortingManager().plan_connections(agent, target, plan)
    data = connection.model_dump()
    data["items"][0]["required"] = known(True, "unapproved declaration").model_dump()
    with pytest.raises(ValidationError, match="STATIC_CONNECTION_NECESSITY_UNKNOWN"):
        PortingConnectionPlan.model_validate(data)


def test_dependency_review_reuses_observations_without_inventing_versions(tmp_path, target):
    (tmp_path / "requirements.txt").write_text('example-package>=1,<3; python_version >= "3.12"\n')
    profile = analyze(tmp_path, "pass\n")
    plan = HarnessSpecificationGenerator().plan_hardware(profile, target)
    dependency = options(plan)[PlanningField.DEPENDENCIES]
    assert dependency.proposed_value is None and dependency.verdict == "UNKNOWN"
    assert any(
        r.name == "example-package" for r in profile.requirement_analysis.of_type(T.DEPENDENCY)
    )
    assert "resolve_hardware_environment" in dependency.constraint
    assert checks(plan.compatibility)["dependencies"].requirements


def test_unknown_option_cannot_be_promoted_to_fit(agent, target):
    plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
    data = plan.model_dump(mode="json")
    option = next(o for o in data["options"] if o["field"] == "connections")
    assert option["verdict"] == "UNKNOWN"
    option["verdict"] = "FIT"
    with pytest.raises(ValidationError, match="PLANNING_VERDICT_MISMATCH"):
        HardwareHarnessPlan.model_validate(data)
    adaptation = CandidatePlanner().plan_static_adaptation(agent, target, plan)
    data = adaptation.model_dump(mode="json")
    data["steps"][0]["scope"] = "AGENT_CODE"
    with pytest.raises(ValidationError):
        StaticAdaptationPlan.model_validate(data)
