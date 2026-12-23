"""Research contract and conditional dependency regression; never runs an Agent."""

import json

import pytest

from adaptive_agent_harness.porting.research_runtime import (
    compare_runtime_lock,
    inspect_research_output,
)


@pytest.fixture
def lock():
    return {
        "package": [
            {
                "name": "agent",
                "version": "1",
                "dependencies": [
                    {"name": "core"},
                    {"name": "windows", "marker": "sys_platform == 'win32'"},
                    {"name": "browser", "marker": "sys_platform == 'emscripten'"},
                ],
                "dev-dependencies": {"dev": [{"name": "dev"}]},
            },
            {"name": "core", "version": "2"},
            {"name": "windows", "version": "3"},
            {"name": "browser", "version": "4"},
            {"name": "dev", "version": "5"},
        ]
    }


def test_conditional_missing_packages_are_not_linux_runtime_requirements(lock):
    result = compare_runtime_lock(
        lock, "agent", {"agent": "1", "core": "2"}, {"sys_platform": "linux"}
    )
    assert result["metadata_consistent"]
    assert result["inactive_lock_packages"] == ["browser", "dev", "windows"]
    assert not result["container_environment_verified"]


@pytest.mark.parametrize("installed,status", [({}, "MISSING"), ({"core": "9"}, "VERSION_MISMATCH")])
def test_required_missing_or_mismatch_is_not_hidden(lock, installed, status):
    result = compare_runtime_lock(
        lock, "agent", {"agent": "1", **installed}, {"sys_platform": "linux"}
    )
    assert not result["metadata_consistent"]
    assert result["required"][1]["status"] == status


def test_windows_marker_becomes_required(lock):
    result = compare_runtime_lock(
        lock, "agent", {"agent": "1", "core": "2"}, {"sys_platform": "win32"}
    )
    assert result["missing_required"][0]["name"] == "windows"


def test_requested_extra_and_cycle_are_bounded(lock):
    lock["package"][0]["dependencies"] = [{"name": "core", "extra": ["feature"]}]
    lock["package"][1]["optional-dependencies"] = {"feature": [{"name": "windows"}]}
    lock["package"][2]["dependencies"] = [{"name": "core", "extra": ["feature"]}]
    result = compare_runtime_lock(
        lock, "agent", {"agent": "1", "core": "2"}, {"sys_platform": "linux"}
    )
    assert [p["name"] for p in result["missing_required"]] == ["windows"]


def test_extra_and_root_not_in_lock_rejected(lock):
    with pytest.raises(ValueError, match="PROJECT_NOT_LOCKED"):
        compare_runtime_lock(lock, "absent", {}, {})
    lock["package"][0]["dependencies"] = [{"name": "core", "extra": ["unknown"]}]
    with pytest.raises(ValueError, match="EXTRA_UNKNOWN"):
        compare_runtime_lock(lock, "agent", {}, {})


def test_unknown_lock_edge_and_duplicate_version_fail_closed(lock):
    lock["package"].append({"name": "core", "version": "3"})
    with pytest.raises(ValueError, match="AMBIGUOUS"):
        compare_runtime_lock(lock, "agent", {}, {})
    lock["package"].pop()
    lock["package"][0]["dependencies"].append({"name": "not-locked"})
    with pytest.raises(ValueError, match="DEPENDENCY_MISSING"):
        compare_runtime_lock(lock, "agent", {}, {"sys_platform": "linux"})


@pytest.fixture
def output():
    return {
        "original_question": "question",
        "session_id": "synthetic-unit-only",
        "domain": {"primary": "robotics"},
        "strategy": {},
        "papers": [],
        "assessment": {},
        "execution_status": "partial",
        "limitations": ["Mock search: no real sources queried"],
        "attempts": [{"plan": {"providers": ["mock"]}}],
        "evidence_verified": False,
        "claim_verified": False,
    }


def test_actual_domain_object_and_mock_cannot_become_live_success(output):
    result = inspect_research_output(
        json.dumps(output).encode(), question="question", provider="mock"
    )
    assert result["schema_valid"]
    assert not result["real_retrieval_observed"]
    assert not result["standalone_e2e_verified"]
    assert not result["runtime_evidence_verified"]


@pytest.mark.parametrize(
    "change", ["domain", "question", "provider", "evidence", "fake_papers", "bad_plan"]
)
def test_wrong_shape_binding_and_fabricated_mock_sources_rejected(output, change):
    if change == "domain":
        output["domain"] = "robotics"
    elif change == "question":
        output["original_question"] = "other"
    elif change == "provider":
        output["attempts"][0]["plan"]["providers"] = ["crossref"]
    elif change == "evidence":
        output["evidence_verified"] = True
    elif change == "bad_plan":
        output["attempts"][0]["plan"] = "invalid"
    else:
        output["papers"] = [{"title": "fabricated"}]
    with pytest.raises(ValueError):
        inspect_research_output(json.dumps(output).encode(), question="question", provider="mock")


def test_nonfinite_and_oversized_output_rejected(output):
    with pytest.raises(ValueError, match="NONFINITE"):
        inspect_research_output(b'{"bad":NaN}', question="question", provider="mock")
    with pytest.raises(ValueError, match="BOUNDARY"):
        inspect_research_output(b" " * (1024**2 + 1), question="question", provider="mock")
