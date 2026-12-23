"""Inert file/JSON contracts. Never load a model, decoder or native runtime."""

import hashlib
import json
import os
from pathlib import Path

import pytest
from tests.unit.test_camera_file_agent import file_agent as file_agent

from adaptive_agent_harness.contracts.vision_input import ImageFileResultContract
from adaptive_agent_harness.porting.vision_results import collect_image_file_result


@pytest.fixture
def sample(file_agent, tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    pixels = b"INERT IMAGE FIXTURE NOT DECODABLE"
    (source / "frame_0000.png").write_bytes(pixels)
    output = tmp_path / "output"
    output.mkdir()
    contract = ImageFileResultContract(
        binding=file_agent.binding,
        input_filename="frame_0000.png",
        input_sha256=hashlib.sha256(pixels).hexdigest(),
        input_bytes=len(pixels),
        output_file="results.json",
        document_schema={
            "fields": {
                "frames": {"type": "array"},
                "models": {"type": "object"},
                "device": {"type": "string"},
            }
        },
        records_field="frames",
        record_schema={
            "fields": {
                "file": {"type": "string"},
                "ms": {"type": "number"},
                "boxes": {"type": "array"},
            }
        },
        filename_field="file",
        latency_fields=("ms",),
        array_schemas={"boxes": {"fields": {"confidence": {"type": "number"}}}},
        model_sha256_pointers={"model.bin": "/models/model"},
        required_values={"/device": "cpu"},
    )
    doc = {
        "frames": [{"file": "frame_0000.png", "ms": 2.5, "boxes": [{"confidence": 0.9}]}],
        "models": {"model": file_agent.binding.model_files["model.bin"]},
        "device": "cpu",
    }
    (output / "results.json").write_text(json.dumps(doc))
    return source, output, contract, doc


def test_single_image_schema_does_not_prove_inference(sample):
    source, output, c, _ = sample
    r = collect_image_file_result(output, source, c)
    assert r["records"] == 1 and r["reported_latency_ms"] == {"ms": 2.5}
    assert r["host_latency_ms"] is None and r["peak_rss_bytes"] is None
    assert not r["cpu_inference_verified"] and not r["live_verified"]


@pytest.mark.parametrize(
    "fault",
    [
        "extra_frame",
        "filename",
        "model",
        "device",
        "latency",
        "box",
        "duplicate_json",
        "input",
        "symlink",
        "hardlink",
    ],
)
def test_mutation_or_false_output_fails(sample, fault, tmp_path):
    source, output, c, d = sample
    if fault == "extra_frame":
        d["frames"].append(d["frames"][0].copy())
    elif fault == "filename":
        d["frames"][0]["file"] = "other.png"
    elif fault == "model":
        d["models"]["model"] = "0" * 64
    elif fault == "device":
        d["device"] = "cuda"
    elif fault == "latency":
        d["frames"][0]["ms"] = -1
    elif fault == "box":
        d["frames"][0]["boxes"][0]["confidence"] = "unknown"
    elif fault == "input":
        (source / c.input_filename).write_bytes(b"X" * c.input_bytes)
    elif fault in ("symlink", "hardlink"):
        p = source / c.input_filename
        other = tmp_path / "original"
        p.rename(other)
        p.symlink_to(other) if fault == "symlink" else os.link(other, p)
    (output / "results.json").write_text(
        '{"frames":[],"frames":[]}' if fault == "duplicate_json" else json.dumps(d)
    )
    with pytest.raises(ValueError):
        collect_image_file_result(output, source, c)


def test_model_pointers_and_input_paths_fail_closed(sample):
    _, _, c, _ = sample
    for update in (
        {"input_filename": "../escape"},
        {"model_sha256_pointers": {}},
        {"filename_field": "missing"},
        {"required_values": {"not/a/pointer": "cpu"}},
    ):
        with pytest.raises(ValueError):
            ImageFileResultContract.model_validate({**c.model_dump(), **update})


def test_original_image_entrypoint_static_contract_without_import():
    import ast

    source = Path(
        "AI_DRONE_TEAM_HANDOFF_V2/01_SOURCE/project/tools/ai/diagnose_wildseed_fire_person.py"
    )
    tree = ast.parse(source.read_bytes())
    keys = {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    assert {
        "--capture",
        "--output",
        "frame_*.png",
        "models/yolo11s.pt",
        "models/fire_smoke_best.pt",
        "results.json",
    } <= keys
    # Both inference configurations explicitly fix CPU; the Agent itself is never imported.
    devices = [
        n.value.value
        for n in ast.walk(tree)
        if isinstance(n, ast.keyword) and n.arg == "device" and isinstance(n.value, ast.Constant)
    ]
    assert devices == ["cpu", "cpu"]


@pytest.mark.parametrize("fault", [None, "unowned", "source", "exit", "interrupted"])
def test_existing_project_collector_persists_schema_only(sample, container_inputs, tmp_path, fault):
    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.contracts.user_incubation import AgentRegistrationInput
    from adaptive_agent_harness.orchestration.user_incubation import (
        collect_vision_output,
        create_project,
        load_project,
        project_view,
        register_agent,
    )
    from adaptive_agent_harness.project_console import terminal_text

    source, output, contract, _ = sample
    profile, _, _, _, harness = container_inputs
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = repo / "artifacts/workspace"
    db = create_project(repo, workspace, "Inert image contract; no inference")
    register_agent(
        db,
        AgentRegistrationInput(
            kind="PYTHON",
            source_root=profile.source.root,
            entrypoint="app.py",
            argv=contract.binding.argv,
            image=harness.image,
            requirements=profile.requirements,
            source_complete=known(True, "Fixture"),
            network_required=known(False, "Fixture"),
            input_transport="FILE_CLI",
            output_transport="FILES",
        ),
    )
    execution = workspace / "execution"
    execution.mkdir()
    source = source.rename(execution / "input")
    output = output.rename(execution / "output")
    if fault == "unowned":
        source = source.rename(tmp_path / "unowned-input")
    if fault == "source":
        contract = contract.model_copy(
            update={
                "binding": contract.binding.model_copy(update={"agent_source_sha256": "0" * 64})
            }
        )
    kwargs = dict(
        expected_video_sha256=contract.input_sha256,
        expected_frames=1,
        output_contract="IMAGE_JSON_V1",
        image_contract=contract,
        input_directory=source,
        exit_code=1 if fault == "exit" else 0,
        interrupted=fault == "interrupted",
    )
    if fault:
        with pytest.raises(ValueError):
            collect_vision_output(db, output, **kwargs)
        assert load_project(db).vision_output_validation_path is None
        return
    state = collect_vision_output(db, output, **kwargs)
    restored = load_project(db)
    assert restored == state
    result = json.loads(Path(state.vision_output_validation_path).read_bytes())
    assert not result["live_verified"] and not result["execution_receipt_verified"]
    view = project_view(restored, "/simulation")["data"]
    assert view["vision_output_validation"] == state.vision_output_validation_path
    assert view["user_agent_live"] == "NOT_TESTED"
    displayed = json.loads(terminal_text({"scope": "OFFLINE_FIXTURE", "collector": result}))
    assert displayed["collector"]["records"] == 1
    assert not displayed["collector"]["cpu_inference_verified"]
