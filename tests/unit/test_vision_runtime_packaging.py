"""No Docker/ROS/native Agent execution: gates, existing adapters and package integrity."""

import hashlib
import importlib
import json
from types import SimpleNamespace

import pytest
from tests.unit.test_vision_input import adapter

from adaptive_agent_harness.porting.vision_packaging import verify_camera_package
from adaptive_agent_harness.runtime import vision_camera as runtime


def test_standalone_agent_dependency_failure_blocks_before_input_or_process(monkeypatch):
    def blocked():
        raise ValueError("VISION_DEPENDENCY_VERSION:pandas")

    monkeypatch.setattr(runtime, "verify_runtime_versions", blocked)
    adapter = SimpleNamespace(
        seal=lambda: pytest.fail("Must not seal input after dependency failure")
    )
    with pytest.raises(ValueError, match="VERSION:pandas"):
        runtime.run_agent({}, adapter)


def test_agent_collector_uses_original_runs_layout_without_claiming_live(tmp_path, monkeypatch):
    from pathlib import Path

    work = tmp_path / "work"
    support = tmp_path / "support"
    support.mkdir()
    zones = b"{}"
    (support / "zones.json").write_bytes(zones)
    capture = work / "input"
    capture.mkdir(parents=True)
    (capture / "input.avi").write_bytes(b"fixture-only not a real AVI")
    video_sha = hashlib.sha256((capture / "input.avi").read_bytes()).hexdigest()

    def mapped(value):
        return {"/work": work, "/opt/harness": support}.get(str(value), Path(value))

    monkeypatch.setattr(runtime, "Path", mapped)
    monkeypatch.setattr(runtime, "verify_runtime_versions", lambda: {})
    monkeypatch.setattr(
        runtime, "_base", lambda: SimpleNamespace(reap=lambda *a, **k: [{"clean": True}])
    )
    argv_seen = []

    def fixture_process(argv, **kwargs):
        argv_seen.append(argv)
        run = work / "results/runs/fixture"
        run.mkdir(parents=True)
        (work / "results/events.csv").write_text("event_id\n")
        (run / "events.csv").write_text("event_id\n")
        (run / "clips.csv").write_text("path\n")
        (run / "status.json").write_text(
            json.dumps(
                {
                    "status": "completed",
                    "error": None,
                    "produced_frames": 120,
                    "processed_frames": 120,
                    "pending_at_stop": 0,
                    "analyzed_queue_drops": 0,
                }
            )
        )
        (run / "effective_config.json").write_text(
            json.dumps(
                {
                    "config": {"mock_detection": False},
                    "source_sha256": video_sha,
                }
            )
        )
        return SimpleNamespace(poll=lambda: 0, returncode=0)

    monkeypatch.setattr(runtime.subprocess, "Popen", fixture_process)
    value = {
        "agent_files": {},
        "zones_sha256": hashlib.sha256(zones).hexdigest(),
        "agent_timeout_seconds": 60,
        "output_columns": {"events.csv": ["event_id"], "clips.csv": ["path"]},
    }
    result = runtime.run_agent(value, SimpleNamespace(root=capture, seal=lambda: {"fixture": True}))
    assert result["output"]["frames_processed"] == 120
    assert result["output"]["table_rows"] == {"events.csv": 0, "clips.csv": 0}
    assert not result["output"]["agent_execution_verified"]
    assert argv_seen[0][2] == "/opt/agent/src/main.py"


def test_inert_binding_blocks_before_any_runtime_work(tmp_path, monkeypatch):
    path = tmp_path / "binding.json"
    path.write_text(json.dumps({"execution_enabled": False}))
    monkeypatch.setattr(
        runtime.os, "geteuid", lambda: (_ for _ in ()).throw(AssertionError("must not run"))
    )
    with pytest.raises(ValueError, match="FRESH_APPROVED_BINDING"):
        runtime.binding(path)


@pytest.mark.parametrize("change", ["wrong-version", "missing", "old-pydantic"])
def test_runtime_dependency_failures_never_start_simulation(monkeypatch, change):
    versions = {
        "cv2": "4.10.0",
        "numpy": "1.26.4",
        "pandas": "2.2.2",
        "matplotlib": "3.8.4",
        "pydantic": "2.13.5",
    }
    if change == "wrong-version":
        versions["numpy"] = "2.5.3"
    if change == "old-pydantic":
        versions["pydantic"] = "1.10.0"
    original = importlib.import_module

    def load(name, *a, **k):
        if name not in versions:
            return original(name, *a, **k)
        if change == "missing" and name == "cv2":
            raise ModuleNotFoundError("cv2")
        return SimpleNamespace(__version__=versions[name])

    monkeypatch.setattr(importlib, "import_module", load)
    with pytest.raises((ValueError, ModuleNotFoundError)):
        runtime.verify_runtime_versions()


@pytest.mark.parametrize("wheel_build", ["4.10.0.84", "4.10.0.82"])
def test_successful_import_contract_is_not_agent_execution(monkeypatch, wheel_build):
    import importlib.metadata

    monkeypatch.setattr(importlib.metadata, "version", lambda name: wheel_build)
    versions = {
        "cv2": "4.10.0",
        "numpy": "1.26.4",
        "pandas": "2.2.2",
        "matplotlib": "3.8.4",
        "pydantic": "2.13.5",
    }
    original = importlib.import_module
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name, *a, **k: (
            SimpleNamespace(__version__=versions[name])
            if name in versions
            else original(name, *a, **k)
        ),
    )
    if wheel_build != "4.10.0.84":
        with pytest.raises(ValueError, match="OPENCV_DISTRIBUTION_PIN"):
            runtime.verify_runtime_versions()
    else:
        assert runtime.verify_runtime_versions() == versions


def test_ros_handoff_reuses_existing_validation(tmp_path):
    a = adapter(tmp_path)
    m = SimpleNamespace()
    m.header = SimpleNamespace(frame_id="camera", stamp=SimpleNamespace(sec=0, nanosec=0))
    m.width = 2
    m.height = 1
    m.encoding = "bgr8"
    m.step = 6
    m.data = b"123456"
    # Fixture endpoints use /camera/image with optical frame. Use the actual typed contract.
    m.header.frame_id = a.sensor.source.frame_id.value
    topic = a.sensor.source.topic.value
    assert runtime.offer_message(a, topic, m)
    assert len(a.rows) == 1 and a.queue_bytes == 0
    m.header.stamp.nanosec = 10**9
    with pytest.raises(ValueError):
        runtime.offer_message(a, topic, m)
    a.cleanup()
    assert not a.root.exists()


def package(tmp_path):
    root = tmp_path / "package"
    root.mkdir()
    (root / "support").mkdir()
    f = root / "support/test.py"
    f.write_text("VALUE=42\n")
    f.chmod(0o444)
    item = {"sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "mode": 0o444}
    items = {"support/test.py": item}
    required = [
        "support/aah-runtime.zip",
        "support/simulation_supervisor_base.py",
        "support/vision_supervisor.py",
        "support/vision_reader.py",
        "support/vision-binding.json",
        "support/zones.json",
        "agent/src/main.py",
        "agent/src/pipeline.py",
        "agent/config.json",
    ]
    for name in required:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"offline fixture")
        p.chmod(0o444)
        items[name] = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "mode": 0o444}
    (root / "manifest.json").write_text(
        json.dumps({"protocol": "VISION_CAMERA_PACKAGE_V1", "files": items})
    )
    for p in root.rglob("*"):
        if p.is_dir():
            p.chmod(0o555)
    (root / "manifest.json").chmod(0o444)
    (root / "support").chmod(0o555)
    root.chmod(0o555)
    return root


@pytest.mark.parametrize("fault", ["replace", "extra", "symlink", "hardlink", "mode"])
def test_package_boundary_failure(tmp_path, fault):
    import os

    root = package(tmp_path)
    assert verify_camera_package(root)["verified"]
    root.chmod(0o755)
    (root / "support").chmod(0o755)
    f = root / "support/test.py"
    if fault == "replace":
        f.chmod(0o644)
        f.write_text("tampered")
        f.chmod(0o444)
    elif fault == "extra":
        (root / "extra").write_text("unexpected")
    elif fault == "symlink":
        f.unlink()
        f.symlink_to(tmp_path / "foreign")
    elif fault == "hardlink":
        os.link(f, tmp_path / "linked")
    else:
        f.chmod(0o644)
    (root / "support").chmod(0o555)
    root.chmod(0o555)
    try:
        with pytest.raises(ValueError):
            verify_camera_package(root)
    finally:
        root.chmod(0o755)
        for folder in root.rglob("*"):
            if not folder.is_symlink() and folder.is_dir():
                folder.chmod(0o755)


def test_supervisor_reuses_lifecycle_and_inserts_only_bridge_reader(monkeypatch):
    base = SimpleNamespace(
        commands=lambda digest: [
            ("gazebo", ["old"]),
            ("px4", ["px4"]),
            ("dds", ["dds"]),
            ("ros", ["reader"]),
        ]
    )
    seen = {}

    def main():
        seen["commands"] = base.commands("fixed-profile-hash")
        seen["gazebo"] = base.gazebo_tool()
        return 0

    base.main = main
    monkeypatch.setattr(runtime, "binding", lambda: {"bridge_argv": ["fixed-bridge"]})
    monkeypatch.setattr(runtime, "verify_runtime_versions", lambda: {})
    monkeypatch.setattr(runtime, "_base", lambda: base)
    assert runtime.supervisor_main() == 0
    assert [row[0] for row in seen["commands"]] == ["gazebo", "px4", "dds", "bridge", "ros"]
    assert seen["commands"][-1][1][-1] == "/opt/harness/vision_reader.py"
    assert seen["gazebo"] == "/opt/harness/gz-camera"


def test_reader_init_failure_cleans_capture(monkeypatch):
    import signal
    import sys

    events = []
    monkeypatch.setattr(runtime, "binding", lambda: {})
    monkeypatch.setattr(
        runtime,
        "verify_runtime_versions",
        lambda file_agent: events.append(("versions", file_agent)) or {},
    )
    monkeypatch.setattr(
        runtime,
        "capture_adapter",
        lambda value: SimpleNamespace(cleanup=lambda: events.append("capture-cleaned")),
    )
    monkeypatch.setattr(signal, "signal", lambda *a: None)

    def fail():
        raise RuntimeError("ROS init failed")

    monkeypatch.setitem(sys.modules, "rclpy", SimpleNamespace(init=fail))
    monkeypatch.setitem(sys.modules, "rclpy.qos", SimpleNamespace(qos_profile_sensor_data=object()))
    monkeypatch.setitem(sys.modules, "sensor_msgs.msg", SimpleNamespace(Image=object))
    with pytest.raises(RuntimeError, match="ROS init failed"):
        runtime.reader_main()
    # Omitted file_agent keeps the original MOG2 contract: versions are checked without it.
    assert events == [("versions", None), "capture-cleaned"]


def test_zip_namespace_discovery_does_not_depend_on_cwd(tmp_path):
    import zipimport

    from adaptive_agent_harness.porting.vision_packaging import runtime_source_archive

    project = tmp_path / "project"
    source = project / "src/adaptive_agent_harness"
    (source / "runtime").mkdir(parents=True)
    (source / "__init__.py").write_text("")
    (source / "runtime/fixture_import.py").write_text("VALUE = 42\n")
    archive = tmp_path / "runtime.zip"
    archive.write_bytes(runtime_source_archive(project))
    finder = zipimport.zipimporter(str(archive) + "/adaptive_agent_harness")
    spec = finder.find_spec("adaptive_agent_harness.runtime")
    assert spec is not None and spec.submodule_search_locations
    child = zipimport.zipimporter(str(archive) + "/adaptive_agent_harness/runtime")
    assert "VALUE" in child.get_code("fixture_import").co_names
