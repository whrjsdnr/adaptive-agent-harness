"""Preparing the full image inventory must never query Docker or issue grants."""

import json

import pytest
from scripts import prepare_bridge_inventory as prepare
from scripts import prepare_camera_closure_probe as common
from scripts import run_camera_closure_probe as runner

from adaptive_agent_harness.contracts.px4_simulation import SimulationResourcePolicy


def test_inventory_review_is_inactive_readonly_and_never_compiles(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "artifacts").mkdir()
    for name in (
        "prepare_bridge_inventory.py",
        "run_camera_closure_probe.py",
        "prepare_camera_closure_probe.py",
    ):
        (project / "scripts" / name).write_text("# bound fixture source\n")
    (project / "AGENTS.md").write_text("fixture\n")
    source = project / "src/adaptive_agent_harness/runtime/camera_inventory.py"
    source.parent.mkdir(parents=True)
    source.write_text("# inert guest fixture, never executed\n")
    monkeypatch.setattr(prepare, "__file__", str(project / "scripts/prepare_bridge_inventory.py"))
    monkeypatch.setattr(prepare, "implementation_hash", lambda: "a" * 64)
    monkeypatch.setattr(common, "implementation_hash", lambda: "a" * 64)
    template = project / "template.json"
    template.write_text(
        json.dumps(
            {
                "scope": {
                    "image_id": prepare.IMAGE,
                    "resource_policy": SimulationResourcePolicy().model_dump(mode="json"),
                    "commands": {
                        "create": [
                            "/usr/bin/docker",
                            "--host",
                            "unix:///var/run/docker.sock",
                            "create",
                            "--name",
                            "old",
                            "--label",
                            "old=old",
                            "--read-only",
                            "--network",
                            "none",
                            "--mount",
                            "type=bind,src=/old,dst=/opt/harness,readonly",
                            "--mount",
                            "type=bind,src=/old-output,dst=/artifacts",
                            "--entrypoint",
                            "/usr/bin/python3",
                            prepare.IMAGE,
                            "-B",
                            "-u",
                            "/opt/harness/camera_inventory.py",
                            "--compile-helper",
                            "--persist-artifact",
                        ]
                    },
                }
            }
        )
    )
    saved = project / "saved.json"
    saved.write_text(
        json.dumps(
            {"image": {"Id": prepare.IMAGE, "Architecture": "amd64", "Config": {}, "RootFS": {}}}
        )
    )
    receipt = project / "receipt.json"
    receipt.write_text(
        json.dumps(
            {
                "status": "LIVE_VALIDATED",
                "container_state": {
                    "Image": prepare.IMAGE,
                    "Config": {"User": "65532:65532", "WorkingDir": "/work"},
                },
            }
        )
    )
    review_path = prepare.prepare(project / "artifacts/review", template, saved, receipt)
    review = json.loads(review_path.read_text())
    scope = review["scope"]
    assert scope["max_helper_compiles"] == 0 and scope["max_probe"] == 1
    assert scope["artifact_export_protocol"] == "READ_ONLY_INVENTORY_V1"
    assert scope["artifact_output_contract"] is None
    assert scope["commands"]["create"][-1] == "--installed-status"
    assert not any(
        "dst=/artifacts" in arg or arg == "--compile-helper" for arg in scope["commands"]["create"]
    )
    assert not (review_path.parent / "output").exists()
    assert all(a["status"] == "REQUESTED" for a in review["approvals"])
    grants = project / "grants.json"
    grants.write_text(
        json.dumps(
            {
                "review_sha256": prepare.sha(review_path),
                "grants": [
                    {**row, "review_sha256": prepare.sha(review_path)}
                    for row in review["approvals"]
                ],
            }
        )
    )
    monkeypatch.chdir(project)
    with pytest.raises(ValueError, match="NOT_GRANTED"):
        runner.main(review_path, prepare.sha(review_path), grants)
    assert not (review_path.parent / "execution").exists()
