"""Static requirement evidence and consumer boundaries; no Agent/import/tool execution."""

import hashlib
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_adaptation import adaptation_case as adaptation_case

from adaptive_agent_harness.analyzer import AgentAnalyzer, AgentRequirementAnalyzer, AnalysisError
from adaptive_agent_harness.contracts import AgentProfile, OperationalRequirements, known
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.requirements import (
    RequirementAnalysis,
    requirement_analysis_for,
)
from adaptive_agent_harness.contracts.requirements import (
    RequirementType as T,
)
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.porting.manager import PortingManager


def analyze(root, **kwargs):
    return AgentAnalyzer().analyze(root, include_requirement_analysis=True, **kwargs)


def test_requirement_deadline_preserves_timeout_instead_of_reporting_invalid_source(
    tmp_path, monkeypatch
):
    (tmp_path / "app.py").write_text("print('fixture')\n")

    def expired(*args, **kwargs):
        raise TimeoutError("INTERACTIVE_TOOL_TIMEOUT")

    monkeypatch.setattr(AgentRequirementAnalyzer, "analyze", expired)
    with pytest.raises(TimeoutError, match="INTERACTIVE_TOOL_TIMEOUT"):
        analyze(tmp_path)


def items(agent, kind):
    return agent.requirement_analysis.of_type(kind)


def test_python_runtime_entrypoint_dependencies_environment_and_evidence(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="sample"\nrequires-python=">=3.12,<3.13"\ndependencies=["requests>=2"]\n[project.scripts]\nsample="app:main"\n'
    )
    source = tmp_path / "app.py"
    source.write_text(
        'import os\nraise RuntimeError("DO NOT EXECUTE")\nkey=os.getenv("SERVICE_KEY")\nif __name__ == "__main__":\n    print("unreachable")\n'
    )
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    agent = analyze(tmp_path)
    report = agent.requirement_analysis
    assert report.scope == "STATIC_ONLY_NO_EXECUTION" and not report.execution_verified
    runtime = next(r for r in items(agent, T.RUNTIME) if r.name == "python")
    assert runtime.value == ">=3.12,<3.13" and runtime.verification_status == "STATIC_OBSERVED"
    assert runtime.source_location.selector == "project.requires-python"
    assert any(
        r.name == "SERVICE_KEY" and r.source_location.line == 3 for r in items(agent, T.ENVIRONMENT)
    )
    assert any(r.name == "scripts" for r in items(agent, T.ENTRYPOINT))
    assert any(r.name == "requests" for r in items(agent, T.DEPENDENCY))
    for row in report.requirements:
        if row.source_file:
            assert (
                row.source_sha256
                == hashlib.sha256((tmp_path / row.source_file).read_bytes()).hexdigest()
            )
        assert row.required.value is None
        assert row.verification_status != "VERIFIED"
    second = analyze(tmp_path, agent_id=agent.agent_id)
    assert content_hash(report.model_dump(mode="json")) == content_hash(
        second.requirement_analysis.model_dump(mode="json")
    )
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_configuration_candidates_no_values_and_distinct_nested_locations(tmp_path):
    (tmp_path / "app.py").write_text("pass\n")
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "left": {"model_path": "private-value-not-exported"},
                "right": {"model_path": "second-private"},
                "base_url": "https://user:password@example.invalid",
                "api_key": "sensitive-config-fixture",
                "cpu_cores": 4,
                "gpu": True,
            }
        )
    )
    (tmp_path / ".env").write_text("DO_NOT_READ=private\n")
    agent = analyze(tmp_path)
    rows = [row for row in items(agent, T.MODEL_ARTIFACT) if row.source_file == "config.json"]
    assert len(rows) == 2 and len({row.source_location.selector for row in rows}) == 2
    assert all(row.verification_status == "INFERRED" and row.value is None for row in rows)
    encoded = agent.model_dump_json()
    assert all(
        value not in encoded
        for value in [
            "private-value-not-exported",
            "second-private",
            "https://user:password",
            "sensitive-config-fixture",
            "DO_NOT_READ",
        ]
    )
    assert ".env" not in agent.requirement_analysis.analyzed_files
    assert (
        agent.requirements.min_cpu_cores.value is None
        and agent.requirements.gpu_required.value is None
    )
    assert any(r.name == "configuration-key:cpu_cores" for r in items(agent, T.CPU))


def test_explicit_toml_configuration_and_bad_json_unknown(tmp_path):
    (tmp_path / "app.py").write_text("pass\n")
    (tmp_path / "agent.toml").write_text(
        '[agent]\ninput_path="hidden.csv"\nservice="not-a-confirmed-binding"\n'
    )
    agent = analyze(tmp_path, configuration_files=("agent.toml",))
    assert any(r.source_file == "agent.toml" for r in items(agent, T.EXTERNAL_SERVICE))
    assert "hidden.csv" not in agent.model_dump_json()
    (tmp_path / "config.json").write_text("{malformed")
    assert any(
        r.verification_status == "UNKNOWN" and r.source_file == "config.json"
        for r in items(analyze(tmp_path), T.CONFIGURATION)
    )


def test_external_api_tools_background_gpu_and_no_network_policy_grant(tmp_path):
    (tmp_path / "app.py").write_text(
        'import requests as http\nimport subprocess\nimport torch\nimport threading\nimport grpc\nhttp.get("https://user:password@example.invalid")\nsubprocess.run(["never-execute", "private-argument"])\ntorch.cuda.is_available()\nthreading.Thread(target=lambda: None)\ngrpc.insecure_channel("never-connect.invalid")\nwhile False:\n    pass\n'
    )
    agent = analyze(tmp_path)
    assert any(
        r.name == "requests.get" and r.source_location.line == 6
        for r in items(agent, T.EXTERNAL_API)
    )
    assert any(r.name == "subprocess.run" for r in items(agent, T.TOOL))
    assert any(r.name == "threading.Thread" for r in items(agent, T.BACKGROUND_TASK))
    assert any(r.verification_status == "INFERRED" for r in items(agent, T.PERSISTENCE))
    assert agent.requirements.gpu_required.value is None
    assert all(r.required.value is None for r in items(agent, T.NETWORK))
    assert not any(
        value in agent.model_dump_json()
        for value in ["private-argument", "never-connect.invalid", "https://user:password"]
    )


def test_data_observations_reused_and_model_never_loaded(tmp_path):
    from adaptive_agent_harness.analyzer import AgentDataRequirementAnalyzer

    (tmp_path / "app.py").write_text(
        'import joblib\nimport csv\nwith open("input.csv") as f:\n    csv.reader(f)\nwith open("report.json", "w") as f:\n    pass\njoblib.load("model.joblib")\n'
    )
    (tmp_path / "model.joblib").write_bytes(b"not a loadable model")
    legacy = AgentAnalyzer().analyze(tmp_path)
    data = AgentDataRequirementAnalyzer().analyze(legacy)
    profile = analyze(tmp_path, agent_id=legacy.agent_id)
    assert profile.requirement_analysis.data_requirement_sha256 == content_hash(
        data.model_dump(mode="json")
    )
    assert any(r.value == "input.csv" for r in items(profile, T.DATA_INPUT))
    assert any(r.value == "report.json" for r in items(profile, T.DATA_OUTPUT))
    assert any(r.value == "model.joblib" for r in items(profile, T.MODEL_ARTIFACT))
    assert "model.joblib" not in profile.requirement_analysis.analyzed_files
    assert all(r.verification_status == "UNKNOWN" for r in items(profile, T.DATA_PIPELINE))


def test_unknown_does_not_mean_absent_and_import_is_not_gpu_requirement(tmp_path):
    empty = analyze(tmp_path)
    assert {r.requirement_type for r in empty.requirement_analysis.requirements} == set(T)
    assert all(
        r.verification_status == "UNKNOWN" and r.value is None
        for r in empty.requirement_analysis.requirements
    )
    (tmp_path / "app.py").write_text("import torch\nclient.some_dynamic_method(endpoint)\n")
    agent = analyze(tmp_path)
    assert all(r.verification_status == "UNKNOWN" for r in items(agent, T.GPU))
    assert all(r.verification_status == "UNKNOWN" for r in items(agent, T.EXTERNAL_API))


@pytest.mark.parametrize(
    "source",
    [
        'import requests\nrequests = object()\nrequests.get("ignored")',
        'import requests\ndef requests(): pass\nrequests.get("ignored")',
        'import requests\ndef f(requests):\n    requests.get("ignored")',
        'import requests as service\nimport local_mock as service\nservice.get("ignored")',
    ],
)
def test_shadowed_bindings_do_not_become_confirmed_api(tmp_path, source):
    (tmp_path / "app.py").write_text(source)
    assert all(r.verification_status == "UNKNOWN" for r in items(analyze(tmp_path), T.EXTERNAL_API))


def test_operational_declarations_are_not_measurements(tmp_path):
    agent = analyze(
        tmp_path,
        operational_requirements=OperationalRequirements(
            min_cpu_cores=known(2, "operator"),
            min_ram_bytes=known(1024**3, "operator"),
            gpu_required=known(False, "operator"),
        ),
    )
    assert items(agent, T.CPU)[0].value == "2"
    assert all(
        row.verification_status == "DECLARED" and row.source_file is None
        for kind in (T.CPU, T.MEMORY, T.GPU)
        for row in items(agent, kind)
    )
    assert agent.requirements.gpu_required.value is False


@pytest.mark.parametrize("path", ["../outside.json", ".env", "credentials.json"])
def test_unsafe_configuration_paths_fail_closed(tmp_path, path):
    (tmp_path / "app.py").write_text("pass")
    with pytest.raises(AnalysisError, match="REQUIREMENT_ANALYSIS_FAILED"):
        analyze(tmp_path, configuration_files=(path,))


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])
def test_configuration_link_and_file_type_protection(tmp_path, kind):
    root = tmp_path / "agent"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"api_key":"private-fixture"}')
    target = root / "config.json"
    if kind == "symlink":
        target.symlink_to(outside)
    elif kind == "hardlink":
        os.link(outside, target)
    else:
        target.mkdir()
    with pytest.raises(AnalysisError):
        analyze(root)


def test_source_change_and_limits_are_explicit(tmp_path):
    (tmp_path / "app.py").write_text('print("x")\n')
    agent = AgentAnalyzer().analyze(tmp_path)
    (tmp_path / "app.py").write_text('print("changed")\n')
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        AgentRequirementAnalyzer().analyze(agent)
    fresh = AgentAnalyzer().analyze(tmp_path)
    with pytest.raises(ValueError, match="COUNT_LIMIT"):
        AgentRequirementAnalyzer(max_requirements=1).analyze(fresh)
    (tmp_path / "config.json").write_bytes(b" " * 200)
    with pytest.raises(AnalysisError):
        AgentAnalyzer(max_file_bytes=100).analyze(tmp_path, include_requirement_analysis=True)


def test_old_json_and_source_fingerprint_unchanged_and_explicit_opt_in(tmp_path):
    (tmp_path / "app.py").write_text("pass\n")
    legacy = AgentAnalyzer().analyze(tmp_path)
    encoded = legacy.model_dump_json()
    assert "requirement_analysis" not in encoded
    assert AgentProfile.model_validate_json(encoded).model_dump_json() == encoded
    rich = analyze(tmp_path, agent_id=legacy.agent_id)
    assert content_hash(rich.source.model_dump(mode="json")) == content_hash(
        legacy.source.model_dump(mode="json")
    )
    assert AgentProfile.model_validate_json(rich.model_dump_json()) == rich
    unknown = requirement_analysis_for(legacy)
    assert all(r.verification_status == "UNKNOWN" for r in unknown.requirements)
    with pytest.raises(ValueError):
        AgentAnalyzer().analyze(tmp_path, configuration_files=("config.json",))


def test_profile_config_and_report_hashes_detect_stale_context(tmp_path):
    (tmp_path / "app.py").write_text("pass\n")
    (tmp_path / "config.json").write_text('{"gpu":false}')
    first = analyze(tmp_path)
    (tmp_path / "config.json").write_text('{"gpu":true}')
    second = analyze(tmp_path, agent_id=first.agent_id)
    assert content_hash(first.source.model_dump(mode="json")) == content_hash(
        second.source.model_dump(mode="json")
    )
    assert content_hash(first.requirement_analysis.model_dump(mode="json")) != content_hash(
        second.requirement_analysis.model_dump(mode="json")
    )
    forged = first.model_copy(
        update={"dependencies": second.dependencies, "unknowns": ("changed-profile",)}
    )
    for consumer in (HarnessSpecificationGenerator, PortingManager, CandidatePlanner):
        with pytest.raises(ValidationError, match="PROFILE_MISMATCH"):
            consumer.requirement_analysis(forged)


def test_report_cannot_claim_verified_or_fabricate_source_binding(tmp_path):
    (tmp_path / "app.py").write_text("import requests\nrequests.get(endpoint)")
    report = analyze(tmp_path).requirement_analysis
    wire = report.model_dump(mode="json")
    wire["execution_verified"] = True
    with pytest.raises(ValidationError):
        RequirementAnalysis.model_validate(wire)
    wire = report.model_dump(mode="json")
    row = next(r for r in wire["requirements"] if r["source_file"])
    row["source_sha256"] = "0" * 64
    with pytest.raises(ValidationError, match="SOURCE_HASH"):
        RequirementAnalysis.model_validate(wire)
    wire = report.model_dump(mode="json")
    wire["requirements"][0]["verification_status"] = "VERIFIED"
    with pytest.raises(ValidationError):
        RequirementAnalysis.model_validate(wire)


def test_three_consumers_share_report_without_connecting_or_granting_execution(tmp_path):
    (tmp_path / "app.py").write_text("import requests\nrequests.get(endpoint)\n")
    agent = analyze(tmp_path)
    reports = [
        consumer.requirement_analysis(agent)
        for consumer in (HarnessSpecificationGenerator, PortingManager, CandidatePlanner)
    ]
    assert reports[0] == reports[1] == reports[2] == agent.requirement_analysis
    assert any(row.requirement_type == T.EXTERNAL_API for row in reports[0].connections)
    assert all(not r.execution_verified for r in reports)


def test_generator_consumes_report_as_review_context_only(container_inputs, tmp_path):
    from adaptive_agent_harness.analyzer import CompatibilityEngine

    agent, target, host, _, request = container_inputs
    report = AgentRequirementAnalyzer().analyze(agent)
    rich = AgentProfile.model_validate({**agent.model_dump(), "requirement_analysis": report})
    spec = HarnessSpecificationGenerator().generate(
        rich, target, host, CompatibilityEngine().assess(rich, target), request
    )
    assert any("Requirement evidence STATIC_ONLY" in value for value in spec.unknowns)
    assert spec.network == request.network and spec.mounts == request.mounts
    assert spec.argv == request.argv and spec.resource_limits == request.resource_limits


def test_tool_decorator_data_reader_and_dynamic_model_references(tmp_path):
    (tmp_path / "app.py").write_text(
        'from example_sdk import tool\nimport pandas as pd\nimport joblib\n@tool\ndef inspect_event():\n    pass\npd.read_csv("data.csv")\nclient.create(tools=tool_list)\njoblib.load(dynamic_model)\n'
    )
    agent = analyze(tmp_path)
    assert any(r.name == "example_sdk.tool" for r in items(agent, T.TOOL))
    assert any(r.name == "tools-argument-marker" for r in items(agent, T.TOOL))
    assert any(r.value == "data.csv" for r in items(agent, T.DATA_INPUT))
    assert all(r.value is None and r.required.value is None for r in items(agent, T.MODEL_ARTIFACT))


def test_duplicate_config_keys_and_nonfinite_config_not_silently_accepted(tmp_path):
    (tmp_path / "app.py").write_text("pass")
    for body in ('{"gpu":true,"gpu":false}', '{"cpu_cores":NaN}'):
        (tmp_path / "config.json").write_text(body)
        assert any(
            r.verification_status == "UNKNOWN" and r.reason == "DYNAMIC_OR_UNSUPPORTED"
            for r in items(analyze(tmp_path), T.CONFIGURATION)
        )


def test_generator_requires_payload_to_match_config_evidence(container_inputs):
    from adaptive_agent_harness.analyzer import CompatibilityEngine
    from adaptive_agent_harness.harness import HarnessError

    agent, target, host, _, request = container_inputs
    config = Path(agent.source.root) / "config.json"
    config.write_text('{"data_source":"placeholder"}')
    report = AgentRequirementAnalyzer().analyze(agent)
    rich = AgentProfile.model_validate({**agent.model_dump(), "requirement_analysis": report})
    request = request.model_copy(
        update={"source_files": request.source_files | {"config.json": "f" * 64}}
    )
    with pytest.raises(HarnessError, match="SOURCE_VERSION_MISMATCH"):
        HarnessSpecificationGenerator().generate(
            rich, target, host, CompatibilityEngine().assess(rich, target), request
        )


def test_generator_tightened_operational_constraints_preserve_input_report(container_inputs):
    from adaptive_agent_harness.analyzer import CompatibilityEngine

    agent, target, host, _, request = container_inputs
    analysis = AgentRequirementAnalyzer().analyze(agent)
    rich = AgentProfile.model_validate({**agent.model_dump(), "requirement_analysis": analysis})
    spec = HarnessSpecificationGenerator().generate(
        rich,
        target,
        host,
        CompatibilityEngine().assess(rich, target),
        request,
        operational_requirements=OperationalRequirements(
            min_cpu_cores=known(3, "explicit operator")
        ),
    )
    assert spec.operational_requirements.min_cpu_cores.value == 3
    assert rich.requirement_analysis == analysis
    assert rich.requirements.min_cpu_cores.value == 2


def test_candidate_planning_rejects_requirement_report_not_bound_to_harness(adaptation_case):
    from adaptive_agent_harness.contracts.runtime import BaselinePlan

    context, _, _, make_plan, _, _, spec = adaptation_case
    old = make_plan()
    agent = context["agent"]
    analysis = AgentRequirementAnalyzer().analyze(agent)
    rich = AgentProfile.model_validate({**agent.model_dump(), "requirement_analysis": analysis})
    with pytest.raises(ValueError, match="REQUIREMENT_CONTEXT_MISMATCH"):
        CandidatePlanner().plan(
            old.experiment.hypothesis,
            old.patch,
            baseline=old.experiment.baseline,
            baseline_run_ids=old.experiment.baseline_run_ids,
            specification=spec,
            runtime_plan=BaselinePlan(
                input_sha256=old.experiment.baseline.conditions.input_sha256, timeout_seconds=1
            ),
            agent=rich,
            target=context["target"],
            budget=old.experiment.budget,
        )


def test_same_line_calls_have_distinct_source_locations(tmp_path):
    (tmp_path / "app.py").write_text("import requests\nrequests.get(first); requests.get(second)\n")
    rows = items(analyze(tmp_path), T.EXTERNAL_API)
    assert len(rows) == 2
    assert {r.source_location.line for r in rows} == {2}
    assert len({r.source_location.column for r in rows}) == 2
    assert len({r.requirement_id for r in rows}) == 2


@pytest.mark.parametrize(
    "source",
    [
        "import requests\nfrom other import *\nrequests.get(endpoint)",
        "import requests\ntry:\n    pass\nexcept Exception as requests:\n    requests.get(endpoint)",
        "import requests\ndel requests\nrequests.get(endpoint)",
    ],
)
def test_additional_ambiguous_binding_sources_remain_unknown(tmp_path, source):
    (tmp_path / "app.py").write_text(source)
    assert all(r.verification_status == "UNKNOWN" for r in items(analyze(tmp_path), T.EXTERNAL_API))


def test_pydantic_rejects_requiredness_and_confidence_promotion(tmp_path):
    from adaptive_agent_harness.contracts.requirements import RequirementEvidence

    row = items(analyze(tmp_path), T.NETWORK)[0]
    with pytest.raises(ValidationError, match="NECESSITY"):
        RequirementEvidence.model_validate(
            {**row.model_dump(), "required": known(True, "unverified")}
        )
    with pytest.raises(ValidationError, match="CONFIDENCE"):
        RequirementEvidence.model_validate({**row.model_dump(), "confidence": "HIGH"})


def test_malformed_sources_invalid_configuration_input_and_constructor_limits(tmp_path):
    (tmp_path / "app.py").write_text("def invalid(:")
    result = analyze(tmp_path)
    assert any("syntax" in value for value in result.unknowns)
    assert all(row.verification_status == "UNKNOWN" for row in items(result, T.EXTERNAL_API))
    with pytest.raises(ValueError, match="INVALID_CONFIGURATION"):
        AgentRequirementAnalyzer().analyze(result, configuration_files="not-a-tuple")
    with pytest.raises(ValueError, match="LIMITS"):
        AgentRequirementAnalyzer(max_requirements=0)


def test_explicit_non_config_artifact_not_opened_as_configuration(tmp_path):
    (tmp_path / "app.py").write_text("pass")
    (tmp_path / "model.joblib").write_bytes(b"not a configuration file")
    with pytest.raises(AnalysisError, match="REQUIREMENT_ANALYSIS_FAILED"):
        analyze(tmp_path, configuration_files=("model.joblib",))
    (tmp_path / "agent.ini").write_text("[service]\npassword=private-fixture\n")
    result = analyze(tmp_path, configuration_files=("agent.ini",))
    assert any(
        row.source_file == "agent.ini" and row.verification_status == "UNKNOWN"
        for row in items(result, T.CONFIGURATION)
    )
    assert "private-fixture" not in result.model_dump_json()


def test_dynamic_environment_unknown_retains_original_site(tmp_path):
    (tmp_path / "app.py").write_text("import os\nos.getenv(dynamic_name)\n")
    rows = items(analyze(tmp_path), T.ENVIRONMENT)
    assert any(
        r.source_file == "app.py"
        and r.source_location.line == 2
        and r.verification_status == "UNKNOWN"
        for r in rows
    )
    assert all(r.value is None for r in rows)
