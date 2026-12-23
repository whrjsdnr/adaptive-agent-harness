"""Camera Reader/Agent glue over existing adapters and original Supervisor lifecycle.

No ROS imports, process creation or filesystem writes occur on import.
"""

import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path


def binding(path=Path("/opt/harness/vision-binding.json")):
    from adaptive_agent_harness.harness._utils import read_regular

    raw, _ = read_regular(path.parent, path.name, 1024**2, reject_hardlinks=True)
    value = json.loads(raw)
    if (
        value.get("execution_enabled") is not True
        or not value.get("session_id")
        or not value.get("review_sha256")
    ):
        raise ValueError("VISION_FRESH_APPROVED_BINDING_REQUIRED")
    if (
        value.get("image_id")
        != "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"
    ):
        raise ValueError("VISION_IMAGE_IDENTITY")
    if not re.fullmatch(r"[0-9a-f]{64}", value["review_sha256"]):
        raise ValueError("VISION_REVIEW_SHA_REQUIRED")
    argv = value.get("bridge_argv")
    if (
        not isinstance(argv, list)
        or len(argv) != 8
        or argv[0] != "/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge"
        or argv[3] != "--ros-args"
        or argv[4] != "-r"
        or argv[6] != "-r"
    ):
        raise ValueError("VISION_BRIDGE_COMMAND_UNBOUND")
    for index, kind, gz_kind, target in (
        (1, "Image", "Image", "/aah/camera/image"),
        (2, "CameraInfo", "CameraInfo", "/aah/camera/camera_info"),
    ):
        match = re.fullmatch(
            r"(/[A-Za-z_][A-Za-z0-9_/]*)@sensor_msgs/msg/" + kind + r"\[gz.msgs." + gz_kind,
            argv[index],
        )
        if not match or argv[3 + 2 * index] != match[1] + ":=" + target:
            raise ValueError("VISION_BRIDGE_MAPPING_INVALID")
    if value.get("agent_timeout_seconds") != 60:
        raise ValueError("VISION_AGENT_TIMEOUT_CONTRACT")
    # Host approval manager remains authoritative. These are guest identity guards.
    if (os.geteuid(), os.getegid()) != (65532, 65532) or os.environ.get("PYTHONSAFEPATH") != "1":
        raise ValueError("VISION_GUEST_IDENTITY")
    cg = Path("/sys/fs/cgroup")
    required = {
        "memory.max": "3221225472",
        "memory.swap.max": "0",
        "pids.max": "128",
        "cpu.max": "200000 100000",
    }
    if (
        any((cg / name).read_text().strip() != expected for name, expected in required.items())
        or os.sched_getaffinity(0) != {0, 1}
        or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}
        or not os.statvfs("/").f_flag & os.ST_RDONLY
    ):
        raise ValueError("VISION_KERNEL_ISOLATION_REQUIRED")
    return value


def verify_runtime_versions(file_agent=None):
    import importlib
    import importlib.metadata

    from packaging.version import Version

    if file_agent is not None:
        from adaptive_agent_harness.contracts.vision_input import CameraFileAgent

        contract = CameraFileAgent.model_validate(file_agent)
        observed = {"distributions": {}, "modules": {}}
        for name, expected in contract.distribution_versions.items():
            actual = importlib.metadata.version(name)
            if actual != expected:
                raise ValueError("VISION_EXACT_DISTRIBUTION_VERSION:" + name)
            observed["distributions"][name] = actual
        for name, expected in contract.module_versions.items():
            actual = importlib.import_module(name).__version__
            if Version(actual) != Version(expected):
                raise ValueError("VISION_EXACT_MODULE_VERSION:" + name)
            observed["modules"][name] = actual
        pydantic = importlib.import_module("pydantic")
        if not Version("2.13.5") <= Version(pydantic.__version__) < Version("3"):
            raise ValueError("VISION_PYDANTIC_VERSION")
        observed["support_pydantic"] = pydantic.__version__
        return observed

    expected = {"cv2": "4.10.0", "numpy": "1.26.4", "pandas": "2.2.2", "matplotlib": "3.8.4"}
    observed = {}
    for name, version in expected.items():
        module = importlib.import_module(name)
        observed[name] = module.__version__
        if Version(observed[name]) != Version(version):
            raise ValueError("VISION_DEPENDENCY_VERSION:" + name)
    pydantic = importlib.import_module("pydantic")
    if not Version("2.13.5") <= Version(pydantic.__version__) < Version("3"):
        raise ValueError("VISION_PYDANTIC_VERSION")
    observed["pydantic"] = pydantic.__version__
    # cv2.__version__ omits the wheel build suffix (.84); check distribution too.
    distribution = importlib.metadata.version("opencv-contrib-python")
    if distribution != "4.10.0.84":
        raise ValueError("VISION_OPENCV_DISTRIBUTION_PIN")
    return observed


def capture_adapter(value):
    from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
    from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
    from adaptive_agent_harness.porting.sensors import SensorAdapter
    from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter

    policy = VisionFilePolicy.model_validate(value["capture_policy"])
    if (policy.fps, policy.max_frames, policy.max_storage_bytes) != (30, 120, 64 * 1024**2):
        raise ValueError("VISION_CAPTURE_BUDGET_CHANGED")
    requirement = SensorRequirement.model_validate(value["image_requirement"])
    provision = SensorProvision.model_validate(value["observed_image_provision"])
    if (requirement.width.value, requirement.height.value) != (384, 288):
        raise ValueError("VISION_FRAME_CONTRACT")
    return VisionFileInputAdapter(
        Path("/work/input"), SensorAdapter(requirement, provision), policy
    )


def offer_message(adapter, topic, message):
    accepted = adapter.offer_ros(topic, message)
    adapter.drain_one()
    return accepted


def run_agent(value, adapter, *, clock=time.monotonic):
    """Execute unchanged native CLI only after a sealed AVI, retaining owned logs."""
    # Standalone callers must meet the same strict Agent pins as the ROS reader.
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.vision_input import camera_file_agent

    profile = camera_file_agent(value)
    if profile:
        verify_runtime_versions(profile)
    else:
        verify_runtime_versions()
    from adaptive_agent_harness.harness._utils import read_regular
    from adaptive_agent_harness.porting.vision_results import collect_vision_result

    sealed = adapter.seal()
    if profile:
        from adaptive_agent_harness.data.local import validate_record

        validate_record(
            {
                "format": "AVI",
                "encoding": sealed["encoding"],
                "width": sealed["width"],
                "height": sealed["height"],
                "fps": sealed["fps"],
                "frame_count": len(sealed["frames"]),
            },
            profile.input_schema,
            csv_input=False,
        )
    decoder = verify_captured_avi(adapter, sealed) if value.get("verify_avi_before_agent") else None
    for name, expected in value["agent_files"].items():
        raw, _ = read_regular(Path("/opt/agent"), name, 8 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("VISION_AGENT_SOURCE_CHANGED")
    if profile:
        if value["agent_files"] != profile.binding.source_files:
            raise ValueError("VISION_FILE_AGENT_SOURCE_BINDING")
        for name, digest in profile.binding.model_files.items():
            raw, _ = read_regular(
                Path("/opt/agent/models"), name, 128 * 1024**2, reject_hardlinks=True
            )
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("VISION_FILE_AGENT_MODEL_CHANGED")
    else:
        raw, _ = read_regular(Path("/opt/harness"), "zones.json", 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != value["zones_sha256"]:
            raise ValueError("VISION_ZONES_CHANGED")
    argv = [
        "/usr/bin/python3",
        "-B",
        "/opt/agent/src/main.py",
        "--source",
        "/work/input/input.avi",
        "--zones",
        "/opt/harness/zones.json",
        "--no-display",
        "--duration",
        "0",
        "--mode",
        "baseline",
        "--output-dir",
        "/work/results",
    ]
    if profile:
        argv = list(profile.binding.argv)
    work = Path("/work")
    results = work / "results"
    results.mkdir(mode=0o700)
    child = None
    deadline = clock() + min(60, value["agent_timeout_seconds"])
    with (work / "agent.output").open("xb") as stdout, (work / "agent.stderr").open("xb") as stderr:
        try:
            child = subprocess.Popen(
                argv,
                cwd=work,
                env=os.environ.copy(),
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
            while child.poll() is None:
                if (
                    measure_work_storage(
                        work, camera_runtime=value.get("camera_runtime_storage") is True
                    )
                    > 64 * 1024**2
                ):
                    raise ValueError("VISION_TOTAL_STORAGE_LIMIT")
                if clock() >= deadline:
                    raise TimeoutError("VISION_AGENT_TIMEOUT")
                time.sleep(0.05)
            if child.returncode != 0:
                raise ValueError("VISION_AGENT_EXIT:" + str(child.returncode))
        finally:
            if child is not None:
                cleanup = _base().reap([("vision-agent", child)], seconds=3)
                if not cleanup or not all(r["clean"] for r in cleanup):
                    raise ValueError("VISION_AGENT_CLEANUP_FAILED")
    # The original CLI also writes aggregate CSV/metrics alongside runs/.
    # Only the one owned native run is passed to the existing bounded collector.
    # AVI SHA is measured from sealed file, never supplied as Agent output.
    with (adapter.root / "input.avi").open("rb") as video:
        video_sha = hashlib.file_digest(video, "sha256").hexdigest()
    if profile:
        from adaptive_agent_harness.porting.vision_results import collect_camera_file_result

        result = collect_camera_file_result(results, profile, captured_frames=sealed["frames"])
    else:
        runs_root = results / "runs"
        if runs_root.is_symlink() or not runs_root.is_dir():
            raise ValueError("VISION_RESULT_RUN_DIRECTORY")
        runs = list(runs_root.iterdir())
        if len(runs) != 1 or not runs[0].is_dir():
            raise ValueError("VISION_RESULT_RUN_DIRECTORY")
        result = collect_vision_result(
            runs[0],
            expected_video_sha256=video_sha,
            expected_frames=120,
            columns={k: tuple(v) for k, v in value["output_columns"].items()},
        )
    return {
        "adapter": sealed,
        "agent_argv": argv,
        "input_SHA256": video_sha,
        "output": result,
        "decoder": decoder,
        "agent_exit_code": child.returncode,
        **({"file_agent_sha256": content_hash(profile.model_dump(mode="json"))} if profile else {}),
    }


def measure_work_storage(work: Path, *, camera_runtime=False) -> int:
    """Never follow PX4's immutable Runtime references when charging shared tmpfs.

    Standalone retains its original no-symlink boundary. Camera permits references
    only below the launcher's fixed /work/px4, resolving into immutable Runtime.
    """
    total = 0
    for parent, directories, files in os.walk(work, followlinks=False):
        for name in (*directories, *files):
            p = Path(parent) / name
            info = p.lstat()
            if stat.S_ISLNK(info.st_mode):
                target = p.resolve(strict=True)
                if (
                    not camera_runtime
                    or not p.is_relative_to(work / "px4")
                    or not target.is_relative_to("/opt/aah-runtime")
                    or not os.statvfs(target).f_flag & os.ST_RDONLY
                ):
                    raise ValueError("VISION_WORK_SYMLINK")
                total += info.st_size
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise ValueError("VISION_WORK_HARDLINK")
                total += info.st_size
    return total


def verify_captured_avi(adapter, sealed):
    """Decode the actual received capture against every adapted frame hash."""
    import cv2

    if len(sealed["frames"]) != 120:
        raise ValueError("VISION_CAPTURE_FRAME_COUNT")
    capture = cv2.VideoCapture(str(adapter.root / "input.avi"), cv2.CAP_FFMPEG)
    try:
        if not capture.isOpened() or capture.getBackendName() != "FFMPEG":
            raise ValueError("VISION_CAPTURE_DECODER_BACKEND")
        fps = capture.get(cv2.CAP_PROP_FPS)
        count = 0
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if (
                count >= 120
                or frame.shape != (288, 384, 3)
                or hashlib.sha256(frame.tobytes()).hexdigest() != sealed["frames"][count]["sha256"]
            ):
                raise ValueError("VISION_CAPTURE_DECODE_PIXEL_MISMATCH")
            count += 1
        if count != 120 or abs(fps - 30.0) > 1e-6:
            raise ValueError("VISION_CAPTURE_DECODE_FRAME_RATE")
        return {
            "frames": count,
            "width": 384,
            "height": 288,
            "fps": fps,
            "backend": "FFMPEG",
            "all_adapted_frame_hashes_match": True,
        }
    finally:
        capture.release()


def _base():
    spec = importlib.util.spec_from_file_location(
        "qualified_camera_base", "/opt/harness/simulation_supervisor_base.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reader_main():
    from adaptive_agent_harness.contracts.vision_input import camera_file_agent

    value = binding()
    verify_runtime_versions(camera_file_agent(value))
    import signal

    def stop(*_):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, stop)
    import rclpy
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import Image

    from adaptive_agent_harness.runtime.sensor_discovery import SensorDiscovery

    adapter = capture_adapter(value)
    observer = None
    errors = []
    node = None
    initialized = False
    try:
        rclpy.init()
        initialized = True
        node = rclpy.create_node("aah_vision_capture")
        observer = SensorDiscovery(node)

        def receive(message):
            if len(adapter.rows) >= 120 or errors:
                return
            try:
                offer_message(adapter, value["image_requirement"]["topic"]["value"], message)
            except Exception as error:
                errors.append(error)

        node.create_subscription(
            Image, value["image_requirement"]["topic"]["value"], receive, qos_profile_sensor_data
        )
        while len(adapter.rows) < 120 and not errors:
            if adapter.clock() >= adapter.deadline:
                raise TimeoutError("VISION_CAPTURE_TIMEOUT")
            observer.discover()
            rclpy.spin_once(node, timeout_sec=0.05)
        if errors:
            raise errors[0]
        observed = observer.snapshot()
        info = observed["ros_topics"].get("/aah/camera/camera_info", {})
        if info.get("received", 0) < 1:
            raise ValueError("VISION_CAMERA_INFO_NOT_RECEIVED")
        result = run_agent(value, adapter)
        result["sensor_observation"] = observed
        print(json.dumps({"vision": result, "failure": None}), flush=True)
        return 0
    finally:
        if observer is not None:
            observer.close()
        if node is not None:
            node.destroy_node()
        try:
            if initialized:
                rclpy.shutdown()
        finally:
            adapter.cleanup()


def supervisor_main():
    value = binding()
    verify_runtime_versions()  # Never start simulator if dependencies cannot import.
    base = _base()
    base.gazebo_tool = lambda: "/opt/harness/gz-camera"
    original = base.commands

    def commands(digest):
        result = []
        for name, argv in original(digest):
            if name == "ros":
                result.append(("bridge", value["bridge_argv"]))
                argv = ["/usr/bin/python3", "-B", "-u", "/opt/harness/vision_reader.py"]
            result.append((name, argv))
        return tuple(result)

    base.commands = commands
    return base.main()
