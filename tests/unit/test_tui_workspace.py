"""User workspace discovery, stored references and original evidence integrity."""

import hashlib
import json
from pathlib import Path

import pytest
from tests.unit.test_user_incubation import project as project

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.adaptation_campaign import fixture_campaign
from adaptive_agent_harness.orchestration.tui_evidence import (
    campaign_selections,
    link_platform_evidence,
    linked_platform_evidence,
)
from adaptive_agent_harness.orchestration.tui_workspace import (
    project_candidates,
    remember_project,
    selected_project,
)
from adaptive_agent_harness.orchestration.user_incubation import (
    create_project,
    load_project,
    register_agent,
    register_hardware,
)
from adaptive_agent_harness.project_console import ProjectConsole


def test_fresh_directory_discovers_repository_without_changing_or_copying_db(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    state = create_project(repo, repo / "artifacts/tui-real", "actual project")
    before = state.read_bytes()
    elsewhere = tmp_path / "fresh-shell"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        "adaptive_agent_harness.orchestration.tui_workspace.repository_workspace", lambda: repo
    )
    assert project_candidates(include_repository=True) == (state,)
    assert selected_project() is None
    assert state.read_bytes() == before
    assert not (elsewhere / "artifacts").exists()


def test_selected_project_restores_without_rewriting_db_or_preferences(
    project, tmp_path, monkeypatch
):
    path, *_ = project
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    before = path.read_bytes()
    remember_project(path)
    prefs = list((tmp_path / "config").rglob("selection-*.json"))
    console = ProjectConsole(remember=True)
    assert console.state_path == path
    assert path.read_bytes() == before
    assert list((tmp_path / "config").rglob("selection-*.json")) == prefs


def test_missing_saved_project_does_not_hide_repository_or_create_db(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    old = create_project(repo, repo / "artifacts/tui-old", "old")
    good = create_project(repo, repo / "artifacts/tui-good", "good")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    remember_project(old)
    old.rename(old.with_suffix(".preserved"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "adaptive_agent_harness.orchestration.tui_workspace.repository_workspace", lambda: repo
    )
    console = ProjectConsole(remember=True)
    assert console.state_path is None and console.selection_notice
    assert good in project_candidates(include_repository=True)
    assert not old.exists()


def test_config_symlink_is_rejected_without_overwriting(project, tmp_path, monkeypatch):
    path, *_ = project
    root = tmp_path / "config"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    (root / "adaptive-agent-harness").symlink_to(other, target_is_directory=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root))
    with pytest.raises(ValueError):
        remember_project(path)
    assert not list(other.iterdir())


def test_malformed_selection_is_not_treated_as_a_project(tmp_path, monkeypatch):
    from adaptive_agent_harness.orchestration.tui_workspace import selection_directory

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = selection_directory()
    root.mkdir(mode=0o700, parents=True)
    (root / "selection-invalid.json").write_text("[]")
    console = ProjectConsole(remember=True)
    assert console.state_path is None and console.selection_notice


def test_non_object_evidence_is_not_imported(project):
    path, *_ = project
    root = Path(load_project(path).project_root) / "artifacts"
    root.mkdir(exist_ok=True)
    p = root / "invalid.json"
    p.write_text("[]")
    with pytest.raises(ValueError, match="TUI_LINKED_DOCUMENT_OBJECT_REQUIRED"):
        link_platform_evidence(
            path,
            {
                "runtime_result": {
                    "path": str(p),
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                }
            },
        )


@pytest.fixture
def evidence(project, container_inputs):
    path, request, hardware, _ = project
    register_agent(path, request)
    register_hardware(path, hardware)
    agent, target, host, report, req = container_inputs
    root = Path(load_project(path).project_root) / "artifacts/campaign-source"
    (root / "agent").mkdir(parents=True, mode=0o700)
    spec = HarnessSpecificationGenerator().generate(agent, target, host, report, req)
    state = fixture_campaign(
        spec, agent, target, path=root / "agent/campaign.sqlite", campaign_id="evidence"
    )
    db = root / "agent/campaign.sqlite"
    manifest = root / "evidence-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "scope": "OFFLINE_ONLY",
                "files": [
                    {
                        "path": "agent/campaign.sqlite",
                        "sha256": hashlib.sha256(db.read_bytes()).hexdigest(),
                    }
                ],
            }
        )
    )
    reference = {
        "campaign_manifest": {
            "path": str(manifest),
            "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        }
    }
    return path, root, state, reference


def test_link_original_campaign_reads_actual_cycles_without_copy_or_replay(evidence):
    path, root, original, ref = evidence
    db = root / "agent/campaign.sqlite"
    before = db.read_bytes()
    link_platform_evidence(path, ref)
    view = linked_platform_evidence(path)
    assert view["adaptation"]["cycles"] == 11
    assert view["adaptation"]["candidates"] == sum(len(c.candidates) for c in original.cycles)
    assert view["adaptation"]["selected_agent_cycles"] == 11
    assert view["adaptation"]["scope"] == "OFFLINE_FIXTURE_NOT_AGENT_EXECUTION"
    assert not view["execution_authority"]
    assert db.read_bytes() == before
    assert not list(path.parent.glob("campaign*.sqlite"))
    view["adaptation"]["cycles"] = 999
    assert linked_platform_evidence(path)["adaptation"]["cycles"] == 11


def test_io_portfolio_visible_and_chat_uses_existing_backend_with_local_consent(evidence):
    from tests.unit.test_io_adaptation import sample
    from tests.unit.test_terminal_dashboard import Terminal

    from adaptive_agent_harness.contracts.io_adaptation import IOAdaptationInput, StorageProfile
    from adaptive_agent_harness.llm.project_chat import ProjectChat
    from adaptive_agent_harness.orchestration.adaptation_campaign import HarnessAdaptationCampaign
    from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory
    from adaptive_agent_harness.premium_console import DashboardConsole

    path, root, original, refs = evidence
    baseline = original.cycles[0].baseline
    context = IOAdaptationInput(
        profile=StorageProfile(
            identity={"filesystem": "ext4", "windows_mount": False},
            observations={},
            hardware={"scope": "DECLARED_FIXTURE"},
        ),
        agent_source_sha256=baseline.binding.agent_source_sha256,
        target_hardware_sha256=baseline.binding.hardware_sha256,
        samples=tuple(sample(i * 0.5) for i in range(30)),
        source_evidence_sha256="a" * 64,
        payload_bytes=1048576,
        payload_files=5,
        resume_verified=True,
        evidence_scope="OFFLINE_FIXTURE",
    )
    cycle = HarnessAdaptationCampaign(root / "agent/io.sqlite", "io").evaluate_io(
        "io", baseline, context
    )
    doc = {
        "protocol": "IO_ADAPTATION_PROPOSAL_V1",
        "input": context.model_dump(mode="json"),
        "cycle": cycle.model_dump(mode="json"),
        "execution_authority": False,
    }
    proposal = root / "io.json"
    proposal.write_text(json.dumps(doc))
    refs = {
        **refs,
        "io_adaptation": {
            "path": str(proposal),
            "sha256": hashlib.sha256(proposal.read_bytes()).hexdigest(),
        },
    }
    link_platform_evidence(path, refs)
    view = linked_platform_evidence(path)
    assert view["adaptation"]["cycles"] == 11
    assert view["io_adaptation"]["candidate_count"] >= 10
    assert not view["io_adaptation"]["runtime_ready"]
    ui = DashboardConsole(Terminal([]), path)
    assert any("I/O" in row for row in ui.snapshot["resources"])
    chat = ProjectChat(path)
    chat.bind_source(Path(load_project(path).agent.source_root))
    denied = chat.turn("스토리지 I/O 적응 후보 평가해줘", lambda _: False)
    assert "LOCAL_REVIEW_NOT_APPROVED" in str(denied)
    reviews = []

    def consent(review):
        assert all(s["execution"] is False for s in review["steps"])
        reviews.append(review)
        return True  # Offline fixture local consent only; no Runtime authority.

    result = chat.turn("스토리지 I/O 적응 후보 평가해줘", consent)
    assert reviews and "CHAT_TOOL_FAILED" not in str(result)
    assert "STATIC_VERIFIED" in str(result)
    assert len([t for t in TaskHistory(path).load().tasks if t.label.startswith("OFFLINE ·")]) >= 21
    assert load_project(path).harness is None
    proposal.write_text(json.dumps({**doc, "execution_authority": True}))
    with pytest.raises(ValueError, match="TUI_LINKED_EVIDENCE_CHANGED"):
        linked_platform_evidence(path)


def test_existing_evaluator_selections_are_read_only_and_never_activate_harness(evidence):
    path, root, original, ref = evidence
    db = root / "agent/campaign.sqlite"
    before = db.read_bytes()
    link_platform_evidence(path, ref)
    pairs = campaign_selections(path)
    assert len(pairs) == sum(c.decision["disposition"] == "ADOPT_OFFLINE" for c in original.cycles)
    assert all(p["candidate_diff"] and not p["runtime_ready"] for p in pairs)
    assert all(not p["execution_authority"] and not p["joint_candidate_composition"] for p in pairs)
    assert db.read_bytes() == before
    assert load_project(path).harness is None


def test_tui_selects_existing_pair_without_internal_paths_or_runtime_activation(
    evidence, monkeypatch
):
    from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory

    path, _, _, ref = evidence
    link_platform_evidence(path, ref)
    console = ProjectConsole(path)
    output = []
    monkeypatch.setattr(console, "choose", lambda *args: 1)
    monkeypatch.setattr(console, "show", output.append)
    console.select_campaign_candidate()
    assert output[-1]["selection_origin"] == "AAH_EXISTING_EVALUATOR_OFFLINE_SELECTION_RECHECKED"
    assert output[-1]["execution_authority"] is False
    assert load_project(path).harness is None
    assert TaskHistory(path).load().tasks[-1].status == "COMPLETED"


def test_evidence_tamper_invalidates_cached_summary(evidence):
    path, root, _, ref = evidence
    link_platform_evidence(path, ref)
    linked_platform_evidence(path)
    db = root / "agent/campaign.sqlite"
    raw = db.read_bytes()
    db.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(ValueError, match="TUI_CAMPAIGN_DATABASE_CHANGED"):
        linked_platform_evidence(path)


@pytest.mark.parametrize(
    "field", ["agent_source_sha256", "hardware_sha256", "argv", "source_files"]
)
def test_saved_harness_rejects_binding_mismatch_even_with_exact_document_hash(evidence, field):
    path, root, campaign, ref = evidence
    candidate = campaign.cycles[0].baseline
    data = {
        "specification": candidate.specification.model_dump(mode="json"),
        "binding": candidate.binding.model_dump(mode="json"),
    }
    data["binding"][field] = (
        "0" * 64 if field.endswith("sha256") else ["changed-command"] if field == "argv" else {}
    )
    document = root / "mismatched-binding.json"
    document.write_text(json.dumps(data))
    pin = {"path": str(document), "sha256": hashlib.sha256(document.read_bytes()).hexdigest()}
    link_platform_evidence(path, {**ref, "harness_specification": pin, "agent_binding": pin})
    with pytest.raises(ValueError, match="CAMPAIGN_BINDING_CHANGED"):
        linked_platform_evidence(path)


def test_linked_paths_cannot_escape_project_or_copy_arbitrary_files(project, tmp_path):
    path, *_ = project
    file = tmp_path / "external.json"
    file.write_text("{}")
    with pytest.raises(ValueError, match="TUI_LINKED_EVIDENCE_PRIVATE_ROOT"):
        link_platform_evidence(
            path, {"runtime_result": {"path": str(file), "sha256": content_hash({})}}
        )


@pytest.mark.parametrize(
    ("choice", "reason"),
    [(3, "MAPS_DIRECTORY_MISSING"), (4, "GENERATE_HARNESS_BEFORE_NEW_SIMULATION")],
)
def test_unqualified_simulation_reports_backend_blocker_without_internal_paths(
    project, monkeypatch, choice, reason
):
    path, *_ = project
    console = ProjectConsole(path)
    output = []
    monkeypatch.setattr(console, "choose", lambda *args: choice)
    monkeypatch.setattr(console, "show", output.append)

    def unexpected_prompt(*args, **kwargs):
        pytest.fail("Unqualified simulation must not request internal SQLite or manifest paths")

    monkeypatch.setattr(console, "field", unexpected_prompt)
    console.execution()
    assert output[-1]["status"] == "BLOCKED"
    assert output[-1]["reason"] == reason
    assert output[-1]["simulation_executed"] is False
