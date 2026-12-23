"""Full PX4 dependencies and incomplete exports cannot pass plugin recovery."""

import hashlib
import json
import os

import pytest

from adaptive_agent_harness.porting.px4_plugin_recovery import (
    PLUGIN_FILES,
    PLUGIN_TARGETS,
    SUPPORT_FILE,
    plugin_cleanup_disposition,
    read_plugin_codemodel,
    render_guest_graph_helpers,
    validate_plugin_graph,
    verify_plugin_exports,
)


def graph():
    result = {n: ["px4_gz_msgs"] for n in PLUGIN_TARGETS}
    result.update(
        {"px4_gz_msgs": [], "OpticalFlow": ["OpticalFlow-build"], "OpticalFlow-build": []}
    )
    result["OpticalFlowSystem"].append("OpticalFlow")
    return result


def test_exact_plugins_can_depend_on_messages_and_local_opticalflow():
    assert set(validate_plugin_graph(graph())) == set(graph())


@pytest.mark.parametrize(
    "target",
    ["px4", "all", "modules__commander", "modules__mavlink", "Micro-XRCE-DDS-Client", "arbitrary"],
)
def test_full_px4_or_unreviewed_dependency_blocked(target):
    data = graph()
    data["OpticalFlowSystem"].append(target)
    data[target] = []
    with pytest.raises(ValueError, match="FORBIDDEN_BUILD_DEPENDENCY"):
        validate_plugin_graph(data)


def test_unrelated_full_px4_target_is_never_built():
    data = graph()
    data["px4"] = ["modules__commander"]
    assert "px4" not in validate_plugin_graph(data)


def test_cycle_blocked():
    data = graph()
    data["px4_gz_msgs"] = ["OpticalFlowSystem"]
    with pytest.raises(ValueError, match="CYCLE"):
        validate_plugin_graph(data)


def test_missing_dependency_blocked():
    data = graph()
    del data["px4_gz_msgs"]
    with pytest.raises(ValueError, match="UNRESOLVED"):
        validate_plugin_graph(data)


def test_camera_scope_excludes_all_previous_plugin_roots():
    data = {**graph(), "GstCameraSystem": ["px4_gz_msgs"]}
    assert validate_plugin_graph(data, camera_only=True) == ("GstCameraSystem", "px4_gz_msgs")
    namespace = {}
    exec(render_guest_graph_helpers(), namespace)
    assert namespace["validate_plugin_graph"](data, camera_only=True) == (
        "GstCameraSystem",
        "px4_gz_msgs",
    )


@pytest.mark.parametrize("dependency", [*PLUGIN_TARGETS, "OpticalFlow", "px4", "all"])
def test_camera_scope_rejects_other_plugin_or_firmware_dependencies(dependency):
    data = {"GstCameraSystem": [dependency], dependency: []}
    with pytest.raises(ValueError, match="FORBIDDEN_BUILD_DEPENDENCY"):
        validate_plugin_graph(data, camera_only=True)


def test_missing_camera_target_is_not_a_successful_cmake_configure():
    with pytest.raises(ValueError, match="UNRESOLVED"):
        validate_plugin_graph({"px4_gz_msgs": []}, camera_only=True)


@pytest.fixture
def reply(tmp_path):
    def put(name, obj):
        (tmp_path / name).write_text(json.dumps(obj))

    data = graph()
    refs = []
    for i, (name, deps) in enumerate(data.items()):
        refs.append({"id": name, "name": name, "jsonFile": f"t{i}.json"})
        put(f"t{i}.json", {"id": name, "name": name, "dependencies": [{"id": n} for n in deps]})
    put(
        "index-1.json",
        {"reply": {"codemodel-v2": {"version": {"major": 2}, "jsonFile": "model.json"}}},
    )
    put("model.json", {"configurations": [{"targets": refs}]})
    return tmp_path


def test_file_api_resolves_actual_dependency_ids(reply):
    assert read_plugin_codemodel(reply) == graph()


def test_emitted_guest_guard_handles_normal_read_atime_changes(reply):
    namespace = {}
    exec(render_guest_graph_helpers(), namespace)
    os.utime(reply / "model.json", (0, (reply / "model.json").stat().st_mtime))
    assert namespace["read_plugin_codemodel"](reply) == graph()


def test_emitted_guest_guard_rejects_content_changes(reply, monkeypatch):
    from pathlib import Path

    namespace = {}
    exec(render_guest_graph_helpers(), namespace)
    original = Path.read_bytes

    def changing(path):
        raw = original(path)
        path.write_bytes(raw + b" ")
        return raw

    monkeypatch.setattr(Path, "read_bytes", changing)
    with pytest.raises(ValueError, match="CODEMODEL_CHANGED"):
        namespace["read_plugin_codemodel"](reply)


@pytest.mark.parametrize(
    "mutation", ["escape", "duplicate-index", "target-change", "unknown-id", "duplicate-target"]
)
def test_codemodel_tamper(reply, mutation):
    if mutation == "duplicate-index":
        (reply / "index-2.json").write_text((reply / "index-1.json").read_text())
    elif mutation == "escape":
        (reply / "index-1.json").write_text(
            json.dumps(
                {"reply": {"codemodel-v2": {"version": {"major": 2}, "jsonFile": "../model.json"}}}
            )
        )
    elif mutation in ("target-change", "unknown-id"):
        d = json.loads((reply / "t0.json").read_text())
        if mutation == "target-change":
            d["name"] = "px4"
        else:
            d["dependencies"] = [{"id": "not-in-model"}]
        (reply / "t0.json").write_text(json.dumps(d))
    else:
        d = json.loads((reply / "model.json").read_text())
        d["configurations"][0]["targets"] *= 2
        (reply / "model.json").write_text(json.dumps(d))
    with pytest.raises((ValueError, KeyError)):
        read_plugin_codemodel(reply)


@pytest.fixture
def exported(tmp_path):
    raw = bytearray(20)
    raw[:6] = b"\x7fELF\x02\x01"
    raw[16:18] = (3).to_bytes(2, "little")
    raw[18:20] = (62).to_bytes(2, "little")
    records = {}
    for n in (*PLUGIN_FILES, SUPPORT_FILE):
        (tmp_path / n).write_bytes(raw)
        records[n] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    return tmp_path, records


def test_seven_files_required_for_export_success(exported):
    root, records = exported
    assert verify_plugin_exports(root, records)["status"] == "EXPORTED_BYTES_VALIDATED"


def test_camera_export_requires_its_own_exact_bytes(exported, tmp_path):
    root, records = exported
    camera = tmp_path / "camera"
    camera.mkdir()
    source = root / PLUGIN_FILES[0]
    (camera / "libGstCameraSystem.so").write_bytes(source.read_bytes())
    record = {"libGstCameraSystem.so": records[PLUGIN_FILES[0]]}
    assert verify_plugin_exports(camera, record, camera_only=True)["support"] is None
    (camera / SUPPORT_FILE).write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="SET_MISMATCH"):
        verify_plugin_exports(camera, record, camera_only=True)


@pytest.mark.parametrize(
    "mutation",
    ["missing-support", "missing-plugin", "extra", "hash", "ELF", "ARM", "symlink", "hardlink"],
)
def test_failed_export_is_never_complete(exported, mutation):
    root, records = exported
    n = PLUGIN_FILES[0]
    if mutation == "missing-support":
        (root / SUPPORT_FILE).unlink()
    elif mutation == "missing-plugin":
        (root / n).unlink()
    elif mutation == "extra":
        (root / "foreign").write_bytes(b"x")
    elif mutation == "hash":
        (root / n).write_bytes(b"changed")
    elif mutation in ("ELF", "ARM"):
        raw = bytearray((root / n).read_bytes())
        raw[18:20] = (183 if mutation == "ARM" else 0).to_bytes(2, "little")
        (root / n).write_bytes(raw)
        records[n]["sha256"] = hashlib.sha256(raw).hexdigest()
    elif mutation == "symlink":
        (root / n).unlink()
        (root / n).symlink_to(root / SUPPORT_FILE)
    else:
        os.link(root / n, root / "extra-link")
    with pytest.raises((ValueError, OSError)):
        verify_plugin_exports(root, records)


@pytest.mark.parametrize(
    "exported,evidence,state,approval,expected",
    [
        (True, True, True, False, "REMOVE_OWNED"),
        (False, True, True, True, "PRESERVE_STOPPED"),
        (True, False, True, True, "PRESERVE_STOPPED"),
        (True, True, False, True, "BLOCKED_STATE_OR_OWNERSHIP_UNCONFIRMED"),
        (False, False, True, False, "BLOCKED_PRESERVATION_APPROVAL_REQUIRED"),
    ],
)
def test_cleanup_requires_host_export_and_durable_evidence(
    exported, evidence, state, approval, expected
):
    assert (
        plugin_cleanup_disposition(
            exported=exported,
            evidence_persisted=evidence,
            stopped_owned_verified=state,
            preservation_approved=approval,
        )
        == expected
    )
