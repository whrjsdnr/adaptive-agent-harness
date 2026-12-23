"""Offline fixtures only: declarations/graph/receipt and durable acceptance stay distinct."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from adaptive_agent_harness.porting.camera_e2e import (
    bridge_command,
    camera_acceptance,
    camera_topics,
    observed_contract,
    validate_camera_journal,
)
from adaptive_agent_harness.porting.camera_live_review import camera_command
from adaptive_agent_harness.runtime.camera_live import cleanup_all, graph_rows, gz_metadata
from adaptive_agent_harness.runtime.camera_live_session import (
    CameraLiveAuthority,
    CameraLiveSessionPolicy,
)


@pytest.fixture
def graph():
    parent = "/world/default/model/x500_mono_cam_0/link/camera_link/sensor/imager"
    return [
        {"topic": parent + "/" + tail, "publishers": [{"type": "gz.msgs." + kind}]}
        for tail, kind in [("image", "Image"), ("camera_info", "CameraInfo")]
    ]


def test_only_actual_graph_pair_builds_oneway_bridge(graph):
    pair = camera_topics(graph, instance="x500_mono_cam_0")
    argv = bridge_command(pair)
    assert argv[1].endswith("@sensor_msgs/msg/Image[gz.msgs.Image")
    assert argv[2].endswith("@sensor_msgs/msg/CameraInfo[gz.msgs.CameraInfo")
    assert ":=/aah/camera/image" in argv[5]
    assert pair["evidence_scope"] == "GAZEBO_GRAPH_OBSERVED_NOT_MESSAGE_RECEIPT"
    assert not camera_acceptance({"selected_topics": pair})["GAZEBO_IMAGE_RECEIVED"]


@pytest.mark.parametrize(
    "fault", ["missing", "no-publisher", "wrong-type", "other-model", "ambiguous", "escape"]
)
def test_discovery_never_falls_back_to_declared_topic(graph, fault):
    if fault == "missing":
        graph.pop()
    if fault == "no-publisher":
        graph[0]["publishers"] = []
    if fault == "wrong-type":
        graph[0]["publishers"][0]["type"] = "gz.msgs.StringMsg"
    if fault == "other-model":
        graph[0]["topic"] = graph[0]["topic"].replace("x500_mono_cam_0", "other")
    if fault == "ambiguous":
        graph += [{**r, "topic": r["topic"].replace("imager", "second")} for r in graph]
    if fault == "escape":
        graph[0]["topic"] = "/bad/../image"
    with pytest.raises(ValueError):
        camera_topics(graph, instance="x500_mono_cam_0")


@pytest.fixture
def observation():
    ep = {
        "reliability": "BEST_EFFORT",
        "durability": "VOLATILE",
        "message_type": "sensor_msgs/msg/Image",
    }
    return {
        "received": 10,
        "publishers": [ep],
        "subscribers": [dict(ep)],
        "stamps_ns": [round(n * 1e9 / 30) for n in range(10)],
        "frame_id": "camera_link",
        "encoding": "rgb8",
        "width": 1280,
        "height": 960,
    }


def test_contract_measured_resolution_encoding_and_time(observation):
    req, provision = observed_contract(observation, run_id="test")
    assert (req.width.value, req.height.value, req.rate_hz.value) == (384, 288, 30)
    assert (provision.width.value, provision.height.value, provision.encoding.value) == (
        1280,
        960,
        "rgb8",
    )


@pytest.mark.parametrize("fault", ["time", "rate", "frame", "qos", "type", "missing", "encoding"])
def test_actual_schema_gates(observation, fault):
    if fault == "time":
        observation["stamps_ns"][1] = 0
    if fault == "rate":
        observation["stamps_ns"] = [round(n * 1e9 / 29.9) for n in range(10)]
    if fault == "frame":
        observation["frame_id"] = ""
    if fault == "qos":
        observation["publishers"].append(
            {**observation["publishers"][0], "reliability": "RELIABLE"}
        )
    if fault == "type":
        observation["subscribers"][0]["message_type"] = "std_msgs/msg/String"
    if fault == "missing":
        observation["received"] = 0
    if fault == "encoding":
        observation["encoding"] = "invented"
    with pytest.raises(ValueError):
        observed_contract(observation, run_id="test")


def test_gz_binding_shape_is_checked_not_guessed():
    pub = SimpleNamespace(msg_type_name="gz.msgs.Image")
    n = SimpleNamespace(topic_list=lambda: ["/observed"], topic_info=lambda _: ([pub], []))
    assert graph_rows(n)[0]["publishers"] == [{"type": "gz.msgs.Image"}]
    n.topic_info = lambda _: (True, [pub], [])
    assert graph_rows(n)[0]["topic"] == "/observed"
    n.topic_info = lambda _: {"publishers": [pub]}
    with pytest.raises(ValueError, match="API_UNVERIFIED"):
        graph_rows(n)


def test_native_message_metadata_hashes_real_bytes():
    msg = SimpleNamespace(
        data=b"abc",
        width=1,
        height=1,
        pixel_format_type=3,
        header=SimpleNamespace(stamp=SimpleNamespace(sec=2, nsec=4)),
        DESCRIPTOR=SimpleNamespace(full_name="gz.msgs.Image"),
    )
    row = gz_metadata(msg)
    assert row["stamp_ns"] == 2000000004 and row["bytes"] == 3
    assert len(row["sha256"]) == 64


def test_all_owned_finalizers_attempted_even_after_failure():
    calls = []

    def fail():
        calls.append("failed")
        raise OSError("fsync")

    with pytest.raises(ValueError, match="CLEANUP"):
        cleanup_all(
            [("adapter", fail), ("bridge", lambda: calls.append("bridge") or [{"clean": True}])]
        )
    assert calls == ["failed", "bridge"]


def test_acceptance_needs_every_stage_and_durable_cleanup(graph):
    e = dict(
        selected_topics=camera_topics(graph, instance="x500_mono_cam_0"),
        gz_image_received=121,
        gz_camera_info_received=4,
        ros_image_received=130,
        ros_camera_info_received=3,
        avi_frames=120,
        decoder_verified=True,
        processed_frames=120,
        agent_exit_code=0,
        output_schema_verified=True,
        mock_detection=False,
        gz_ros_payload_correlated=True,
        timestamps_preserved=True,
        publishers_subscribers_verified=True,
        receipt_audit_sqlite_restored=True,
        owned_cleanup_verified=True,
    )
    assert camera_acceptance(e)["CAMERA_AGENT_E2E_VERIFIED"]
    for key in e:
        if key == "mock_detection":
            continue
        changed = {**e, key: None}
        if key.endswith("received"):
            changed[key] = 0
        assert not camera_acceptance(changed)["CAMERA_AGENT_E2E_VERIFIED"], key


def test_missing_supervisor_or_cleanup_cannot_be_verified():
    with pytest.raises(ValueError, match="EVIDENCE_MISSING"):
        validate_camera_journal([])
    with pytest.raises(ValueError, match="CLEANUP_FAILED"):
        validate_camera_journal(
            [
                {
                    "stage": "camera-supervisor",
                    "result": {"first_failure": None, "cleanup": [{"clean": False}]},
                }
            ]
        )


def policy(tmp_path):
    now = datetime.now(UTC)
    return CameraLiveSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
    )


def test_camera_budget_pending_restart_and_halt(tmp_path):
    p = policy(tmp_path)
    path = tmp_path / "session.sqlite"
    a = CameraLiveAuthority(path, p, create=True)
    run = a.reserve_camera(rationale="fixture", revision_sha256="c" * 64)
    a.close()
    a = CameraLiveAuthority(path, p)
    assert a.snapshot()["used"] == 1
    with pytest.raises(ValueError):
        a.reserve_camera(rationale="fixture", revision_sha256="c" * 64)
    a.settle_phase(run, "d" * 64, accepted=False, safety_failure="AUDIT")
    with pytest.raises(ValueError):
        a.reserve_camera(rationale="fixture", revision_sha256="c" * 64)
    assert a.snapshot()["halted"]
    a.close()


def test_three_camera_attempts_no_budget_reset(tmp_path):
    p = policy(tmp_path)
    a = CameraLiveAuthority(tmp_path / "ledger.sqlite", p, create=True)
    for _ in range(3):
        run = a.reserve_camera(rationale="new analyzed revision", revision_sha256="c" * 64)
        a.settle_phase(run, "d" * 64, accepted=False)
    assert a.snapshot()["used"] == 3
    with pytest.raises(ValueError):
        a.reserve_camera(rationale="again", revision_sha256="c" * 64)
    a.close()


def test_expiry_and_revision_reject_before_reservation(tmp_path):
    p = policy(tmp_path)
    a = CameraLiveAuthority(tmp_path / "ledger.sqlite", p, create=True)
    for kwargs in ({"revision_sha256": "bad"}, {"revision_sha256": "c" * 64, "now": p.expires_at}):
        with pytest.raises(ValueError):
            a.reserve_camera(rationale="fixture", **kwargs)
    assert a.snapshot()["used"] == 0
    a.close()


def test_docker_contract_no_host_network_or_build_mounts(tmp_path):
    s = dict(
        session_id="fixture",
        environment={"PYTHONSAFEPATH": "1"},
        mounts={str(tmp_path): "/opt/harness"},
    )
    argv = camera_command(s)
    assert argv[argv.index("--network") + 1] == "none"
    assert "--entrypoint" in argv and "noexec" in argv[argv.index("--tmpfs") + 1]
    assert "privileged" not in " ".join(argv) and "docker.sock" not in " ".join(argv)
    assert all("readonly" in argv[i + 1] for i, v in enumerate(argv) if v == "--mount")


def test_actual_adapted_avi_decode_matches_every_frame_offline_fixture(tmp_path, observation):
    """Synthetic local frames only; does not assert Camera or Agent success."""
    pytest.importorskip("cv2")
    from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
    from adaptive_agent_harness.porting.sensors import ImageFrame, SensorAdapter
    from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter
    from adaptive_agent_harness.runtime.vision_camera import verify_captured_avi

    observation.update(width=384, height=288)
    req, provision = observed_contract(observation, run_id="fixture")
    adapter = VisionFileInputAdapter(
        tmp_path / "input", SensorAdapter(req, provision), VisionFilePolicy()
    )
    try:
        for n in range(120):
            raw = bytes([n % 256, 83, 227]) * (384 * 288)
            adapter.offer(
                ImageFrame(
                    "/aah/camera/image",
                    "camera_link",
                    round(n * 1e9 / 30),
                    384,
                    288,
                    "rgb8",
                    384 * 3,
                    raw,
                )
            )
            adapter.drain_one()
        sealed = adapter.seal()
        verified = verify_captured_avi(adapter, sealed)
        assert verified["frames"] == 120 and verified["all_adapted_frame_hashes_match"]
        assert (adapter.root / "input.avi").stat().st_size < 64 * 1024**2
        sealed["frames"][42]["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="PIXEL_MISMATCH"):
            verify_captured_avi(adapter, sealed)
    finally:
        adapter.cleanup()
    assert not adapter.root.exists()


@pytest.mark.parametrize(
    "failure, expected",
    [
        ("ordinary ImportError", None),
        ("CAMERA_CLEANUP_FAILED", "CLEANUP"),
        ("SIMULATION_PRESSURE_EXCEEDED", "RESOURCE"),
        ("HOST_OOM_COUNTER_CHANGED", "OOM"),
        ("VISION_AGENT_SOURCE_CHANGED", "INTEGRITY"),
    ],
)
def test_guest_exit_never_hides_protective_stop(failure, expected):
    from adaptive_agent_harness.porting.camera_e2e import camera_protection_failure

    rows = [
        {
            "stage": "camera-supervisor",
            "result": {
                "first_failure": "ROS_NODE_CRASH",
                "cleanup": [{"clean": True}],
                "logs": {"ros": {"stderr": failure}},
            },
        }
    ]
    outcome = camera_protection_failure(rows)
    assert outcome is None if expected is None else outcome.startswith(expected)


def test_exact_camera_review_rejects_expiry_changed_bytes_and_claimed_session(tmp_path):
    import json

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting.camera_live_review import validate_camera_review
    from adaptive_agent_harness.porting.vision_standalone_review import (
        IMAGE,
        LOCK_SHA256,
        digest,
        seal_tree,
        stage_member,
    )
    from adaptive_agent_harness.runtime.managed import implementation_hash

    runtime, support, resources = (tmp_path / n for n in ("runtime", "support", "resources"))
    for p in (runtime, support, resources):
        p.mkdir()
    inventory = {}
    for p in (runtime, support):
        inventory[p.name] = {"data": stage_member(p, "data", b"opaque", digest(b"opaque"))}
        seal_tree(p)
    model = resources / "model.sdf"
    model.write_bytes(b"<sdf/>")
    scope = {
        "protocol": "CAMERA_VISION_E2E_DEV_TEST_V1",
        "session_id": "fixture",
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "execution_root": str(tmp_path / "execution"),
        "image_id": IMAGE,
        "static_lock_sha256": LOCK_SHA256,
        "runtime_root": str(runtime),
        "support_root": str(support),
        "resource_root": str(resources),
        "resource_files": {"model.sdf": digest(model.read_bytes())},
        "environment": {},
        "mounts": {},
        "implementation_sha256": implementation_hash(),
    }
    value = {
        "scope": scope,
        "runtime_manifest": inventory["runtime"],
        "support_manifest": inventory["support"],
        "bound_files": {},
        "executables": {},
        "environment_sha256": content_hash(scope),
        "commands": {"camera": camera_command(scope)},
    }
    path = tmp_path / "review.json"
    path.write_text(json.dumps(value))
    sha = digest(path.read_bytes())
    try:
        assert validate_camera_review(path, sha)["scope"]["session_id"] == "fixture"
        with pytest.raises(ValueError, match="SHA_CHANGED"):
            validate_camera_review(path, "0" * 64)
        with pytest.raises(ValueError, match="EXPIRED"):
            validate_camera_review(path, sha, now=datetime.now(UTC) + timedelta(days=1))
        model.write_bytes(b"<tampered/>")
        with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
            validate_camera_review(path, sha)
        model.write_bytes(b"<sdf/>")
        (tmp_path / "execution").mkdir()
        with pytest.raises(ValueError, match="ALREADY_CLAIMED"):
            validate_camera_review(path, sha)
    finally:
        for p in (runtime, support):
            p.chmod(0o755)


def test_camera_journal_cannot_finish_before_host_durability(graph):
    camera = {
        "selected_topics": camera_topics(graph, instance="x500_mono_cam_0"),
        "bridge_cleanup": [{"clean": True}],
        "gz_image_received": 130,
        "gz_camera_info_received": 10,
        "ros_image_received": 130,
        "ros_camera_info_received": 8,
        "ros_image_samples": [
            {"stamp_ns": n, "sha256": "a" * 64, "width": 384, "height": 288} for n in range(120)
        ],
        "gz_samples": [{"stamp_ns": 0, "sha256": "a" * 64, "width": 384, "height": 288}],
        "adapter": {"frames": [{"stamp_ns": n} for n in range(120)]},
        "decoder": {"all_adapted_frame_hashes_match": True},
        "agent_exit_code": 0,
        "output": {
            "frames_processed": 120,
            "status": "OUTPUT_SCHEMA_VALIDATED_NOT_EXECUTION_PROOF",
        },
        "gz_ros_payload_correlated": True,
        **{
            k: [
                {
                    "message_type": "sensor_msgs/msg/CameraInfo"
                    if k.startswith("CameraInfo")
                    else "sensor_msgs/msg/Image"
                }
            ]
            for k in (
                "publishers",
                "subscribers",
                "CameraInfo_publishers",
                "CameraInfo_subscribers",
            )
        },
    }
    result = validate_camera_journal(
        [
            {
                "stage": "camera-supervisor",
                "result": {
                    "first_failure": None,
                    "cleanup": [{"clean": True}],
                    "telemetry": {"camera": camera},
                },
            }
        ]
    )
    assert result["final_acceptance_pending"]
    assert not result["stage_verdicts"]["CAMERA_AGENT_E2E_VERIFIED"]
    assert result["stage_verdicts"]["REAL_AGENT_OUTPUT_VERIFIED"]


def test_shared_work_symlinks_never_escape_to_writable_files(tmp_path):
    from adaptive_agent_harness.runtime.vision_camera import measure_work_storage

    work = tmp_path / "work"
    (work / "px4").mkdir(parents=True)
    (work / "video").write_bytes(b"123")
    (work / "px4/foreign").symlink_to(tmp_path)
    for camera in (False, True):
        with pytest.raises(ValueError, match="SYMLINK"):
            measure_work_storage(work, camera_runtime=camera)
    (work / "px4/foreign").unlink()
    assert measure_work_storage(work, camera_runtime=True) == 3


def test_only_px4_immutable_image_reference_is_allowed(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    from adaptive_agent_harness.runtime import vision_camera

    work = tmp_path / "work"
    (work / "px4").mkdir(parents=True)
    (work / "px4/etc").symlink_to("/opt/aah-runtime/etc")
    original = Path.resolve
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, **kw: (
            Path("/opt/aah-runtime/etc") if self.name == "etc" else original(self, **kw)
        ),
    )
    monkeypatch.setattr(vision_camera.os, "statvfs", lambda p: SimpleNamespace(f_flag=os.ST_RDONLY))
    assert vision_camera.measure_work_storage(work, camera_runtime=True) == len(
        "/opt/aah-runtime/etc"
    )
    with pytest.raises(ValueError, match="SYMLINK"):
        vision_camera.measure_work_storage(work)
    monkeypatch.setattr(vision_camera.os, "statvfs", lambda p: SimpleNamespace(f_flag=0))
    with pytest.raises(ValueError, match="SYMLINK"):
        vision_camera.measure_work_storage(work, camera_runtime=True)


def test_px4_tmpfs_requires_new_scope_and_never_widens_work(tmp_path):
    scope = {"session_id": "fixture", "environment": {}, "mounts": {str(tmp_path): "/opt/harness"}}
    before = camera_command(scope)
    assert not any(a.startswith("/tmp:") for a in before)
    after = camera_command({**scope, "px4_tmpfs_bytes": 1048576})
    extra = ["/tmp:rw,noexec,nosuid,nodev,size=1048576,mode=0700,uid=65532,gid=65532"]
    assert all(v in after for v in extra)
    assert [v for v in before if v.startswith("/work:")] == [
        v for v in after if v.startswith("/work:")
    ]
    assert "--read-only" in after and "readonly" in after[after.index("--mount") + 1]
    for bad in (1, 1048577, True, -1):
        with pytest.raises(ValueError, match="TMPFS_SCOPE"):
            camera_command({**scope, "px4_tmpfs_bytes": bad})


@pytest.mark.parametrize(
    "fault", [None, "inherited-root", "exec", "wrong-uid", "mode", "size", "readonly"]
)
def test_px4_tmpfs_kernel_dac_size_boundary(fault):
    from adaptive_agent_harness.porting.camera_live_review import px4_tmpfs_contract

    record = {
        "target": "/tmp",
        "mount_point": "/tmp",
        "filesystem": "tmpfs",
        "flags": ["rw", "noexec", "nosuid", "nodev"],
    }
    values = {"uid": 65532, "gid": 65532, "mode": 0o700, "size_bytes": 1048576}
    if fault == "inherited-root":
        record["mount_point"] = "/"
    if fault == "exec":
        record["flags"].remove("noexec")
    if fault == "wrong-uid":
        values["uid"] = 0
    if fault == "mode":
        values["mode"] = 0o777
    if fault == "size":
        values["size_bytes"] *= 2
    if fault == "readonly":
        record["flags"].append("ro")
    if fault:
        with pytest.raises(ValueError, match="TMPFS_CONTRACT"):
            px4_tmpfs_contract(record, **values)
    else:
        assert px4_tmpfs_contract(record, **values)["size_bytes"] == 1048576


def test_tmpfs_inspection_cannot_add_or_drop_a_mount():
    from adaptive_agent_harness.porting.camera_live_review import verify_tmpfs_options

    s = {"session_id": "fixture", "environment": {}, "mounts": {}, "px4_tmpfs_bytes": 1048576}
    command = camera_command(s)
    actual = dict(command[i + 1].split(":", 1) for i, arg in enumerate(command) if arg == "--tmpfs")
    verify_tmpfs_options(actual, s)
    for bad in (
        {"/work": actual["/work"]},
        {**actual, "/unapproved": "rw"},
        {**actual, "/tmp": "rw,exec"},
    ):
        with pytest.raises(ValueError, match="INTEGRITY_CAMERA_TMPFS"):
            verify_tmpfs_options(bad, s)


def test_raw_subscription_keeps_callback_and_requires_explicit_options():
    from adaptive_agent_harness.runtime.camera_live import subscribe_raw_message

    class Message:
        DESCRIPTOR = SimpleNamespace(full_name="gz.msgs.Image")

        def ParseFromString(self, raw):
            if raw != b"frame":
                raise ValueError("invalid protobuf")
            self.data = raw

    calls, retained, errors, output = [], [], [], []
    options = object()

    def subscribe(topic, callback, message_type, required_options):
        calls.append((topic, message_type, required_options))
        callback(b"frame", object())
        return True

    assert subscribe_raw_message(
        SimpleNamespace(subscribe_raw=subscribe),
        Message,
        "/actual",
        output.append,
        options=options,
        retained=retained,
        errors=errors,
    )
    assert calls == [("/actual", "gz.msgs.Image", options)]
    assert output[0].data == b"frame" and not errors
    retained[0](b"bad", object())
    first = errors[0]
    retained[0](b"bad-again", object())
    assert errors == [first] and str(first) == "invalid protobuf"


def test_received_rate_cannot_be_replaced_by_declared_camera_fps(observation):
    # Real Phase16L receipt interval: 31 images over 2.112 simulated seconds.
    observation.update(received=31, stamps_ns=[3268000000 + i * 70400000 for i in range(31)])
    observation["declared_fps"] = 30
    observation["native_publisher_fps"] = 30.52
    with pytest.raises(ValueError, match="SENSOR_ADAPTER_CONTRACT_NOT_READY"):
        observed_contract(observation, run_id="offline-rate-regression")
