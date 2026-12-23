"""Explicit synthetic contracts; no native imports, models, Agent or Docker Live."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.campaign import AgentBinding
from adaptive_agent_harness.contracts.vision_input import CameraFileAgent, camera_guest_ids
from adaptive_agent_harness.porting.camera_e2e import camera_acceptance
from adaptive_agent_harness.porting.camera_live_review import camera_command, camera_runtime_rpaths
from adaptive_agent_harness.porting.vision_results import collect_camera_file_result
from adaptive_agent_harness.project_console import approve_camera_review


@pytest.fixture
def file_agent(container_inputs, tmp_path):
    agent, target, *_ = container_inputs
    model_root = tmp_path / "models"
    model_root.mkdir()
    model = b"inert fixture bytes, never load as a model"
    (model_root / "model.bin").write_bytes(model)
    binding = AgentBinding(
        agent_source_sha256=agent.source.content_sha256,
        hardware_sha256=content_hash(target.model_dump(mode="json")),
        specification_sha256="b" * 64,
        argv=(
            "/usr/bin/python3",
            "-B",
            "/opt/agent/app.py",
            "--video",
            "/work/input/input.avi",
            "--output",
            "/work/results",
        ),
        source_files=agent.source.file_hashes,
        model_root=str(model_root),
        model_files={"model.bin": hashlib.sha256(model).hexdigest()},
    )
    return CameraFileAgent(
        binding=binding,
        guest_uid=1000,
        guest_gid=1000,
        payload_plan_sha256="c" * 64,
        runtime_manifest_sha256="d" * 64,
        distribution_versions={"example-inference": "1.0"},
        module_versions={"example_inference": "1.0"},
        output_file="result.json",
        input_schema={
            "fields": {
                name: {"type": kind}
                for name, kind in {
                    "format": "string",
                    "encoding": "string",
                    "width": "integer",
                    "height": "integer",
                    "fps": "integer",
                    "frame_count": "integer",
                }.items()
            }
        },
        records_field="records",
        frame_index_field="index",
        frame_sha256_field="sha256",
        sample_indices=(59,),
        identity_fields=("variant",),
        expected_identities=(("baseline",), ("candidate",)),
        latency_ms_field="wall_ms",
        document_schema={"fields": {"records": {"type": "array"}, "models": {"type": "object"}}},
        record_schema={
            "fields": {
                "index": {"type": "integer"},
                "sha256": {"type": "string"},
                "variant": {"type": "string"},
                "wall_ms": {"type": "number"},
            }
        },
        model_sha256_pointers={"model.bin": "/models/model/sha256"},
    )


@pytest.fixture
def output(file_agent, tmp_path):
    root = tmp_path / "results"
    root.mkdir()
    frames = [{"sha256": hashlib.sha256(str(i).encode()).hexdigest()} for i in range(120)]
    document = {
        "records": [
            {"index": 59, "sha256": frames[59]["sha256"], "variant": v, "wall_ms": 5.0}
            for v in ("baseline", "candidate")
        ],
        "models": {"model": {"sha256": file_agent.binding.model_files["model.bin"]}},
    }
    (root / "result.json").write_text(json.dumps(document))
    return root, frames, document


def test_explicit_subset_is_not_falsely_reported_as_120_frames(file_agent, output):
    root, frames, _ = output
    result = collect_camera_file_result(root, file_agent, captured_frames=frames)
    assert result["frames_processed"] == 1 and result["processed_frame_indices"] == [59]
    assert result["records"] == 2 and len(result["latency_samples"]) == 2
    assert result["inference_fps"] is None and not result["live_verified"]
    assert not result["agent_execution_verified"]


@pytest.mark.parametrize(
    "fault", ["count", "duplicate", "pixel", "model", "frame", "bool", "extra", "latency"]
)
def test_collector_rejects_false_or_unbound_results(file_agent, output, fault):
    root, frames, document = output
    row = document["records"][0]
    if fault == "count":
        document["records"].pop()
    if fault == "duplicate":
        document["records"][1] = dict(row)
    if fault == "pixel":
        row["sha256"] = "e" * 64
    if fault == "model":
        document["models"]["model"]["sha256"] = "e" * 64
    if fault == "frame":
        row["index"] = 60
    if fault == "bool":
        row["index"] = True
    if fault == "extra":
        row["unreviewed"] = "value"
    if fault == "latency":
        row["wall_ms"] = -1
    (root / "result.json").write_text(json.dumps(document))
    with pytest.raises(ValueError):
        collect_camera_file_result(root, file_agent, captured_frames=frames)


@pytest.mark.parametrize("body", ['{"records":[],"records":[]}', '{"records":NaN}'])
def test_noncanonical_json_is_rejected(file_agent, output, body):
    root, frames, _ = output
    (root / "result.json").write_text(body)
    with pytest.raises(ValueError):
        collect_camera_file_result(root, file_agent, captured_frames=frames)


def test_result_symlink_is_not_followed(file_agent, output):
    root, frames, _ = output
    (root / "result.json").rename(root / "other.json")
    (root / "result.json").symlink_to("other.json")
    with pytest.raises((OSError, ValueError)):
        collect_camera_file_result(root, file_agent, captured_frames=frames)


@pytest.mark.parametrize("fault", ["shell", "traversal", "uid", "indices", "module", "identities"])
def test_contract_cannot_expand_execution_or_frame_scope(file_agent, fault):
    body = file_agent.model_dump(mode="json")
    if fault == "shell":
        body["binding"]["argv"][0] = "/bin/sh"
    if fault == "traversal":
        body["binding"]["argv"][2] = "/opt/agent/../escape.py"
        body["binding"]["source_files"]["../escape.py"] = "a" * 64
    if fault == "uid":
        body["guest_uid"] = 0
    if fault == "indices":
        body["sample_indices"] = [True]
    if fault == "module":
        body["module_versions"] = {"../escape": "1.0"}
    if fault == "identities":
        body["expected_identities"] *= 2
    with pytest.raises(ValueError):
        CameraFileAgent.model_validate(body)


def test_same_capture_keeps_legacy_and_new_acceptance_separate(file_agent):
    evidence = {
        "processed_frames": 1,
        "processed_frame_indices": [59],
        "file_agent_sha256": content_hash(file_agent.model_dump(mode="json")),
        "agent_exit_code": 0,
    }
    assert not camera_acceptance(evidence)["REAL_AGENT_INPUT_VERIFIED"]
    assert camera_acceptance(evidence, file_agent=file_agent)["REAL_AGENT_INPUT_VERIFIED"]
    assert not camera_acceptance(evidence, file_agent=file_agent)["CAMERA_AGENT_E2E_VERIFIED"]
    changed = {**evidence, "processed_frame_indices": [60]}
    assert not camera_acceptance(changed, file_agent=file_agent)["REAL_AGENT_INPUT_VERIFIED"]
    assert camera_acceptance({"processed_frames": 120, "agent_exit_code": 0})[
        "REAL_AGENT_INPUT_VERIFIED"
    ]


def test_camera_identity_changes_only_with_explicit_valid_contract(file_agent):
    assert camera_guest_ids({}) == (65532, 65532)
    scope = {"session_id": "fixture", "environment": {}, "mounts": {}}
    assert "65532:65532" in camera_command(scope)
    scope["file_agent"] = file_agent.model_dump(mode="json")
    assert "1000:1000" in camera_command(scope)
    assert "--network" in camera_command(scope) and "none" in camera_command(scope)
    assert "--read-only" in camera_command(scope)
    with pytest.raises(ValueError):
        camera_guest_ids({"file_agent": {}})


@pytest.mark.parametrize("rpath", ["/tmp", "$ORIGIN/../../escape", "$UNBOUND", "$ORIGIN_OTHER"])
def test_rpath_is_not_a_global_exception(rpath):
    row = {"path": "example/lib.so", "sha256": "a" * 64, "rpath": [rpath], "runpath": []}
    with pytest.raises(ValueError):
        camera_runtime_rpaths([row], {row["path"]: {"sha256": row["sha256"]}})


def test_origin_resolution_is_exact_to_reviewed_member():
    row = {"path": "example/lib.so", "sha256": "a" * 64, "rpath": ["$ORIGIN"], "runpath": []}
    assert (
        camera_runtime_rpaths([row], {row["path"]: {"sha256": row["sha256"]}})[0]["target"]
        == "/opt/agent-runtime/example"
    )
    with pytest.raises(ValueError):
        camera_runtime_rpaths([row], {row["path"]: {"sha256": "b" * 64}})


def test_absolute_search_requires_exact_absence_contract_and_never_writable_root():
    row = {
        "path": "example/lib.so",
        "sha256": "a" * 64,
        "rpath": ["/build/unused/lib"],
        "runpath": [],
    }
    manifest = {row["path"]: {"sha256": row["sha256"]}}
    with pytest.raises(ValueError):
        camera_runtime_rpaths([row], manifest)
    result = camera_runtime_rpaths([row], manifest, absolute_absent_paths=["/build/unused/lib"])
    assert result[0]["required_guest_fact"] == "ABSENT_AND_ON_READONLY_MOUNT_BEFORE_IMPORT"
    with pytest.raises(ValueError):
        camera_runtime_rpaths(
            [row], manifest, absolute_absent_paths=["/build/unused/lib", "/extra"]
        )
    row["rpath"] = ["/work/unused"]
    with pytest.raises(ValueError):
        camera_runtime_rpaths([row], manifest, absolute_absent_paths=["/work/unused"])


def test_bound_file_cli_uses_same_process_and_collector_lifecycle(
    file_agent, output, container_inputs, tmp_path, monkeypatch
):
    from adaptive_agent_harness.runtime import vision_camera as runtime

    _, frames, document = output
    work = tmp_path / "work"
    capture = work / "input"
    capture.mkdir(parents=True)
    (capture / "input.avi").write_bytes(b"synthetic unit bytes, not an actual capture")
    source = Path(container_inputs[0].source.root)
    model_root = Path(file_agent.binding.model_root)
    original_path = Path

    def mapped(value):
        return {"/work": work, "/opt/agent": source, "/opt/agent/models": model_root}.get(
            str(value), original_path(value)
        )

    monkeypatch.setattr(runtime, "Path", mapped)
    monkeypatch.setattr(runtime, "verify_runtime_versions", lambda _: {})
    monkeypatch.setattr(
        runtime, "_base", lambda: SimpleNamespace(reap=lambda *a, **k: [{"clean": True}])
    )
    calls = []

    def fixture_child(argv, **kwargs):
        calls.append((argv, kwargs["cwd"]))
        (work / "results/result.json").write_text(json.dumps(document))
        return SimpleNamespace(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(runtime.subprocess, "Popen", fixture_child)
    value = {
        "file_agent": file_agent.model_dump(mode="json"),
        "agent_files": dict(file_agent.binding.source_files),
        "agent_timeout_seconds": 60,
    }
    result = runtime.run_agent(
        value,
        SimpleNamespace(
            root=capture,
            seal=lambda: {
                "frames": frames,
                "encoding": "bgr8",
                "width": 384,
                "height": 288,
                "fps": 30,
            },
        ),
    )
    assert calls == [(list(file_agent.binding.argv), work)]
    assert result["output"]["processed_frame_indices"] == [59]
    assert result["file_agent_sha256"] == content_hash(file_agent.model_dump(mode="json"))
    assert result["agent_exit_code"] == 0 and result["output"]["live_verified"] is False


def test_version_contract_does_not_use_mog2_package_pins(file_agent, monkeypatch):
    import importlib
    import importlib.metadata

    from adaptive_agent_harness.runtime.vision_camera import verify_runtime_versions

    seen = []
    monkeypatch.setattr(importlib.metadata, "version", lambda name: seen.append(name) or "1.0")
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name: SimpleNamespace(__version__="2.13.5" if name == "pydantic" else "1.0"),
    )
    assert verify_runtime_versions(file_agent)["modules"] == {"example_inference": "1.0"}
    assert seen == ["example-inference"]
    monkeypatch.setattr(importlib.metadata, "version", lambda _: "2.0")
    with pytest.raises(ValueError):
        verify_runtime_versions(file_agent)


@pytest.fixture
def ui_review(file_agent, container_inputs, tmp_path, monkeypatch):
    state = tmp_path / "state.sqlite"
    monkeypatch.setattr(
        "adaptive_agent_harness.project_console.workflow.load_project",
        lambda _: SimpleNamespace(
            project_root=str(tmp_path),
            hardware=SimpleNamespace(target=container_inputs[1]),
            agent=SimpleNamespace(
                analysis=SimpleNamespace(
                    source=SimpleNamespace(content_sha256=file_agent.binding.agent_source_sha256)
                )
            ),
        ),
    )
    scope = {
        "protocol": "CAMERA_VISION_E2E_DEV_TEST_V1",
        "file_agent": file_agent.model_dump(mode="json"),
        "project_root": str(tmp_path),
        "execution_root": str(tmp_path / "execution"),
        "runtime_manifest_sha256": "e" * 64,
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    data = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "environment_sha256": content_hash(scope),
        "content_approval": {"review_sha256": "f" * 64},
    }
    path = tmp_path / "review.json"
    path.write_text(json.dumps(data))
    return path, state, data


def test_blocked_review_never_asks_for_approval_or_creates_grants(ui_review):
    path, state, data = ui_review
    data["status"] = "BLOCKED_NOT_REQUESTED"
    path.write_text(json.dumps(data))
    result = approve_camera_review(
        path, state, ask=lambda _: pytest.fail("blocked approval"), show=lambda _: None
    )
    assert result["executed"] is False
    assert not (path.parent / "authorization.json").exists()


def test_denial_never_dispatches_or_creates_authority(ui_review, monkeypatch):
    path, state, _ = ui_review
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.camera_live_review.validate_camera_review", lambda *_: {}
    )
    result = approve_camera_review(path, state, ask=lambda _: "", show=lambda _: None)
    assert result["status"] == "DENIED"
    assert not (path.parent / "authorization.json").exists()


def test_changed_review_is_rejected_after_human_confirmation(ui_review, monkeypatch):
    path, state, _ = ui_review
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.camera_live_review.validate_camera_review", lambda *_: {}
    )

    def changed(_):
        path.write_text("{}")
        return "실행 승인"

    with pytest.raises(ValueError, match="APPROVAL_REVIEW_CHANGED"):
        approve_camera_review(path, state, ask=changed, show=lambda _: None)
    assert not (path.parent / "authorization.json").exists()


def test_human_confirmation_uses_existing_grants_and_dispatcher(ui_review, monkeypatch):
    import runpy

    from adaptive_agent_harness.runtime.vision_standalone import require_grants

    path, state, data = ui_review
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.camera_live_review.validate_camera_review", lambda *_: {}
    )
    seen = []

    def dispatch(*, progress):
        auth = json.loads((path.parent / "authorization.json").read_text())
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        require_grants(data["scope"], checksum, auth["grants"])
        assert os.environ["AAH_CAMERA_REVIEW_SHA256"] == checksum
        root = Path(data["scope"]["execution_root"])
        root.mkdir()
        (root / "live-execution-assessment.json").write_text(
            json.dumps({"status": "OFFLINE_DISPATCH_FIXTURE_NOT_LIVE"})
        )
        progress({"stage": "OFFLINE_FIXTURE"})
        seen.append(True)

    monkeypatch.setattr(runpy, "run_path", lambda *a, **k: {"main": dispatch})
    monkeypatch.setenv("AAH_CAMERA_REVIEW_PATH", "previous-context")
    result = approve_camera_review(path, state, ask=lambda _: "실행 승인", show=lambda _: None)
    assert seen == [True] and result["status"] == "OFFLINE_DISPATCH_FIXTURE_NOT_LIVE"
    assert os.environ["AAH_CAMERA_REVIEW_PATH"] == "previous-context"
