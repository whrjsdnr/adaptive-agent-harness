"""Approved Camera orchestration over existing Supervisor, SensorAdapter and Agent runner.

No native/ROS import, process launch or write on module import.
"""

import hashlib
import importlib.util
import json
import os
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from adaptive_agent_harness.porting.camera_e2e import (
    bridge_command,
    camera_topics,
    observed_contract,
)


def plan():
    value = json.loads(Path("/opt/harness/camera-live-plan.json").read_bytes())
    if value.get("execution_enabled") is not True or not value.get("session_id"):
        raise ValueError("CAMERA_FRESH_SESSION_BINDING_REQUIRED")
    from adaptive_agent_harness.contracts.vision_input import camera_guest_ids

    if (os.getuid(), os.getgid()) != camera_guest_ids(value) or os.environ.get(
        "PYTHONSAFEPATH"
    ) != "1":
        raise ValueError("CAMERA_UID_SAFE_PATH")
    if {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}:
        raise ValueError("CAMERA_LOOPBACK_ONLY")
    if not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise ValueError("CAMERA_READONLY_ROOTFS_REQUIRED")
    for name, expected in {
        "memory.max": "3221225472",
        "memory.swap.max": "0",
        "pids.max": "128",
        "cpu.max": "200000 100000",
    }.items():
        if Path("/sys/fs/cgroup", name).read_text().strip() != expected:
            raise ValueError("CAMERA_KERNEL_RESOURCE_LIMIT")
    from adaptive_agent_harness.porting.camera_live_review import camera_reader_contract

    if value.get("reader_contract") != camera_reader_contract():
        raise ValueError("CAMERA_READER_CONTRACT_CHANGED")
    return value


def base_module():
    spec = importlib.util.spec_from_file_location(
        "camera_existing_supervisor", "/opt/harness/simulation_supervisor_base.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _property(value, name):
    member = getattr(value, name)
    return member() if callable(member) else member


def graph_rows(node):
    topics = node.topic_list()
    if len(topics) > 256:
        raise ValueError("CAMERA_GZ_TOPIC_LIMIT")
    rows = []
    for topic in topics:
        info = node.topic_info(topic)
        if isinstance(info, tuple) and len(info) == 3 and isinstance(info[0], bool):
            if not info[0]:
                continue
            publishers = info[1]
        elif isinstance(info, tuple) and len(info) == 2:
            publishers = info[0]
        else:
            raise ValueError("CAMERA_GZ_TOPIC_INFO_API_UNVERIFIED")
        if len(publishers) > 16:
            raise ValueError("CAMERA_GZ_PUBLISHER_LIMIT")
        rows.append(
            {
                "topic": topic,
                "publishers": [{"type": str(_property(p, "msg_type_name"))} for p in publishers],
            }
        )
    return rows


def gz_metadata(message):
    begin = time.monotonic_ns()
    payload = bytes(message.data)
    if len(payload) > 16 * 1024**2:
        raise ValueError("CAMERA_GZ_IMAGE_LIMIT")
    return {
        "stamp_ns": message.header.stamp.sec * 10**9 + message.header.stamp.nsec,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
        "width": message.width,
        "height": message.height,
        "pixel_format": int(message.pixel_format_type),
        "message_type": message.DESCRIPTOR.full_name,
        "receive_ns": begin,
        "metadata_done_ns": time.monotonic_ns(),
    }


def qos_rows(node, topic, *, subscriber=False):
    infos = (
        node.get_subscriptions_info_by_topic(topic)
        if subscriber
        else node.get_publishers_info_by_topic(topic)
    )
    if len(infos) > 16:
        raise ValueError("CAMERA_ROS_ENDPOINT_LIMIT")
    return [
        {
            "node": p.node_name,
            "message_type": p.topic_type,
            "namespace": p.node_namespace,
            "reliability": getattr(
                p.qos_profile.reliability, "name", str(p.qos_profile.reliability)
            ),
            "durability": getattr(p.qos_profile.durability, "name", str(p.qos_profile.durability)),
            "depth": int(p.qos_profile.depth),
        }
        for p in infos
    ]


def subscribe_raw_message(
    node, kind, topic, callback, *, options, retained, errors, timing_rows=None
):
    """Keep the callback alive and retain decoding failures across the native boundary."""

    def receive(raw, *_message_info):
        begin = time.monotonic_ns()
        decoded = None
        try:
            message = kind()
            message.ParseFromString(raw)
            decoded = time.monotonic_ns()
            callback(message)
        except Exception as exc:
            errors[:] = errors[:1] or [exc]
        finally:
            if timing_rows is not None and len(timing_rows) < 256:
                timing_rows.append(
                    {
                        "begin_ns": begin,
                        "decoded_ns": decoded,
                        "done_ns": time.monotonic_ns(),
                        "type": kind.DESCRIPTOR.full_name,
                    }
                )

    retained.append(receive)
    return node.subscribe_raw(topic, receive, kind.DESCRIPTOR.full_name, options)


class CameraReaderQueue:
    """One bounded consumer; ROS callback retains a message without copying pixels.

    Capacity includes the active message. Overflow fails rather than silently
    dropping. No thread or I/O starts on import; ownership ends at close().
    """

    def __init__(self, process, errors, *, max_frames=2, max_bytes=16 * 1024**2):
        from queue import Queue

        if not 1 <= max_frames <= 2 or not 1 <= max_bytes <= 16 * 1024**2:
            raise ValueError("CAMERA_READER_QUEUE_BUDGET")
        self.process, self.errors = process, errors
        self.max_frames, self.max_bytes = max_frames, max_bytes
        self.queue = Queue(maxsize=max_frames)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.frames = self.bytes = self.enqueued = self.processed = self.rejected = 0
        self.peak_frames = self.peak_bytes = self.cancelled = self.failed = 0
        self.closed = False
        self.thread = threading.Thread(target=self._run, name="camera-frame-consumer", daemon=True)
        self.thread.start()

    def offer(self, message, *, capture, callback_enter_ns):
        size = len(message.data)
        with self.lock:
            if (
                self.closed
                or self.errors
                or self.frames >= self.max_frames
                or self.bytes + size > self.max_bytes
            ):
                self.rejected += 1
                raise ValueError("CAMERA_READER_BACKPRESSURE_OR_CLOSED")
            self.frames += 1
            self.bytes += size
            self.enqueued += 1
            self.peak_frames = max(self.peak_frames, self.frames)
            self.peak_bytes = max(self.peak_bytes, self.bytes)
            self.queue.put_nowait((message, capture, callback_enter_ns, size))

    def _run(self):
        from queue import Empty

        while not self.stop.is_set() or not self.queue.empty():
            try:
                message, capture, entered, size = self.queue.get(timeout=0.05)
            except Empty:
                continue
            try:
                if self.errors:
                    with self.lock:
                        self.cancelled += 1
                else:
                    self.process(message, capture, entered)
                    with self.lock:
                        self.processed += 1
            except Exception as exc:
                self.errors[:] = self.errors[:1] or [exc]
                with self.lock:
                    self.failed += 1
            finally:
                with self.lock:
                    self.frames -= 1
                    self.bytes -= size
                self.queue.task_done()
                del message

    def snapshot(self):
        with self.lock:
            return dict(
                enqueued=self.enqueued,
                processed=self.processed,
                rejected=self.rejected,
                cancelled=self.cancelled,
                failed=self.failed,
                pending_frames=self.frames,
                pending_bytes=self.bytes,
                peak_frames=self.peak_frames,
                peak_bytes=self.peak_bytes,
                max_frames=self.max_frames,
                max_bytes=self.max_bytes,
                overflow="FAIL",
                silent_drops=0,
            )

    def close(self):
        with self.lock:
            self.closed = True
        self.stop.set()
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            raise ValueError("CAMERA_READER_CLEANUP_FAILED")
        return self.snapshot()


def worker():
    value = plan()
    from adaptive_agent_harness.runtime.vision_camera import (
        capture_adapter,
        offer_message,
        run_agent,
        verify_runtime_versions,
    )

    verify_runtime_versions(value.get("file_agent"))
    import rclpy
    from gz.msgs10.camera_info_pb2 import CameraInfo as GzInfo
    from gz.msgs10.image_pb2 import Image as GzImage
    from gz.transport13 import Node, SubscribeOptions
    from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy

    qos_profile_sensor_data = QoSProfile(
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.VOLATILE,
        history=HistoryPolicy.KEEP_LAST,
        depth=2,
    )
    from sensor_msgs.msg import CameraInfo, Image

    gz = Node()
    bridge = None
    node = None
    adapter = None
    initialized = False
    selected = None
    ring = deque(maxlen=128)
    infos = deque(maxlen=8)
    errors = []
    retained_callbacks = []
    native_callback_timings = []
    lock = threading.Lock()
    counts = {"image": 0, "camera_info": 0}
    ros_counts = {"image": 0, "camera_info": 0}
    received = []
    ros_info = []
    capture = [False]
    result = None
    reader_queue = None
    callback_samples = []
    lifecycle_times = {}
    cleanup = []
    started = time.monotonic()
    stage_evidence = []

    def evidence(stage, command, output):
        raw = json.dumps(output, sort_keys=True).encode()
        stage_evidence.append(
            {
                "stage": stage,
                "command": command,
                "exit_code": 0,
                "elapsed_seconds": time.monotonic() - started,
                "output": output,
                "output_sha256": hashlib.sha256(raw).hexdigest(),
                "status": "PASS",
            }
        )

    def stop(*_):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        until = time.monotonic() + 30
        while time.monotonic() < until:
            graph = graph_rows(gz)
            try:
                selected = camera_topics(graph, instance=value["camera_instance"])
                break
            except ValueError as exc:
                if str(exc) != "CAMERA_OBSERVED_PAIR_MISSING_OR_AMBIGUOUS":
                    raise
            time.sleep(0.2)
        if selected is None:
            raise ValueError("CAMERA_GZ_DISCOVERY_TIMEOUT")

        evidence("gazebo-discovery", ["gz.transport13.Node.topic_list/topic_info"], selected)

        def gz_image(message):
            try:
                row = gz_metadata(message)
                with lock:
                    counts["image"] += 1
                    ring.append(row)
            except Exception as exc:
                errors[:] = errors[:1] or [exc]

        def gz_info(message):
            with lock:
                counts["camera_info"] += 1
                infos.append(
                    {
                        "type": message.DESCRIPTOR.full_name,
                        "receive_ns": time.monotonic_ns(),
                        "stamp_ns": message.header.stamp.sec * 10**9 + message.header.stamp.nsec,
                    }
                )

        for kind, key, callback in ((GzImage, "image", gz_image), (GzInfo, "camera_info", gz_info)):
            if (
                subscribe_raw_message(
                    gz,
                    kind,
                    selected[key]["topic"],
                    callback,
                    options=SubscribeOptions(),
                    retained=retained_callbacks,
                    errors=errors,
                    timing_rows=native_callback_timings,
                )
                is False
            ):
                raise ValueError("CAMERA_GZ_SUBSCRIBE_FAILED")
        lifecycle_times["bridge_start_ns"] = time.monotonic_ns()
        argv = bridge_command(selected)
        with (
            Path("/work/bridge.output").open("xb") as out,
            Path("/work/bridge.stderr").open("xb") as err,
        ):
            bridge = subprocess.Popen(
                argv,
                cwd="/work",
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
        rclpy.init()
        initialized = True
        node = rclpy.create_node("aah_camera_capture")

        def process_image(message, should_capture, callback_enter_ns):
            process_begin = time.monotonic_ns()
            stamp = message.header.stamp.sec * 10**9 + message.header.stamp.nanosec
            hash_begin = time.monotonic_ns()
            payload = memoryview(message.data)
            row = {
                "stamp_ns": stamp,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "width": message.width,
                "height": message.height,
                "frame_id": message.header.frame_id,
                "encoding": message.encoding,
                "receive_ns": callback_enter_ns,
                "callback_enter_ns": callback_enter_ns,
                "processing_begin_ns": process_begin,
                "queue_wait_ns": process_begin - callback_enter_ns,
                "hash_ns": time.monotonic_ns() - hash_begin,
                "adapter_ns": None,
            }
            if len(received) < 256:
                received.append(row)
            try:
                if should_capture and len(adapter.rows) < 120:
                    adapter_begin = time.monotonic_ns()
                    try:
                        offer_message(adapter, "/aah/camera/image", message)
                    finally:
                        row["adapter_ns"] = time.monotonic_ns() - adapter_begin
            finally:
                row["processing_end_ns"] = time.monotonic_ns()

        reader_queue = CameraReaderQueue(process_image, errors)

        def image(message):
            begin = time.monotonic_ns()
            try:
                ros_counts["image"] += 1
                if len(message.data) > 16 * 1024**2:
                    raise ValueError("CAMERA_ROS_IMAGE_LIMIT")
                reader_queue.offer(message, capture=capture[0], callback_enter_ns=begin)
            except Exception as exc:
                errors[:] = errors[:1] or [exc]
            finally:
                if len(callback_samples) < 256:
                    callback_samples.append(
                        {"begin_ns": begin, "elapsed_ns": time.monotonic_ns() - begin}
                    )

        def info(message):
            ros_counts["camera_info"] += 1
            if len(ros_info) < 8:
                ros_info.append(
                    {
                        "stamp_ns": message.header.stamp.sec * 10**9 + message.header.stamp.nanosec,
                        "frame_id": message.header.frame_id,
                        "width": message.width,
                        "height": message.height,
                        "receive_ns": time.monotonic_ns(),
                        "k": list(message.k),
                        "d": list(message.d),
                        "native_calibration_not_resized": True,
                    }
                )

        lifecycle_times["reader_subscription_start_ns"] = time.monotonic_ns()
        node.create_subscription(Image, "/aah/camera/image", image, qos_profile_sensor_data)
        node.create_subscription(
            CameraInfo, "/aah/camera/camera_info", info, qos_profile_sensor_data
        )
        until = time.monotonic() + 20
        while (len(received) < 31 or not ros_info) and time.monotonic() < until:
            if bridge.poll() is not None:
                raise ValueError("CAMERA_BRIDGE_EXIT")
            if errors:
                raise errors[0]
            rclpy.spin_once(node, timeout_sec=0.05)
        if len(received) < 31 or not ros_info:
            raise ValueError("CAMERA_ROS_MESSAGES_MISSING")
        if not ring or not infos:
            raise ValueError("CAMERA_NATIVE_MESSAGES_MISSING")
        evidence(
            "gazebo-native-messages",
            ["gz.transport13.Node.subscribe_raw"],
            {"image": list(ring), "camera_info": list(infos)},
        )
        lifecycle_times["warmup_end_ns"] = time.monotonic_ns()
        pubs = qos_rows(node, "/aah/camera/image")
        subs = qos_rows(node, "/aah/camera/image", subscriber=True)
        received_view = list(received)
        with lock:
            native_view = list(ring)
        latest = received_view[-1]
        observation = {
            **latest,
            "stamps_ns": [r["stamp_ns"] for r in received_view],
            "received": len(received_view),
            "publishers": pubs,
            "subscribers": subs,
        }
        from adaptive_agent_harness.porting.camera_e2e import (
            camera_frame_correspondence,
            camera_rate_measurements,
        )

        evidence(
            "reader-timing",
            ["monotonic_ns", "ROS Header"],
            {
                "lifecycle": lifecycle_times,
                "executor": "rclpy SingleThreadedExecutor spin_once",
                "requested_qos": {
                    "reliability": "RELIABLE",
                    "durability": "VOLATILE",
                    "depth": 2,
                },
                "callback_samples": callback_samples,
                "queue": reader_queue.snapshot(),
                "native": camera_rate_measurements(native_view),
                "ros": camera_rate_measurements(received_view),
                "correspondence": camera_frame_correspondence(native_view, received_view),
                "native_callback_timings": list(native_callback_timings),
                "world_clock_rtf": None,
                "bridge_callback_timings": None,
            },
        )
        # Persist observations before compatibility validation can reject the input.
        evidence("ros-observation", argv, {"observations": observation, "CameraInfo": ros_info})
        req, provision = observed_contract(observation, run_id=value["session_id"])
        camera_binding = {
            **value,
            "image_requirement": req.model_dump(mode="json"),
            "observed_image_provision": provision.model_dump(mode="json"),
        }
        adapter = capture_adapter(camera_binding)
        capture[0] = True
        while len(adapter.rows) < 120:
            if errors:
                raise errors[0]
            if bridge.poll() is not None:
                raise ValueError("CAMERA_BRIDGE_EXIT")
            if adapter.clock() >= adapter.deadline:
                raise TimeoutError("CAMERA_CAPTURE_TIMEOUT")
            rclpy.spin_once(node, timeout_sec=0.05)
        capture[0] = False
        reader_queue.close()
        if errors:
            raise errors[0]
        # Compare native GZ and ROS bytes from the same simulated timestamp.
        with lock:
            native = list(ring)
        correlated = [
            r
            for r in received
            if any(
                n["stamp_ns"] == r["stamp_ns"]
                and n["sha256"] == r["sha256"]
                and n["width"] == r["width"]
                and n["height"] == r["height"]
                for n in native
            )
        ]
        if not correlated:
            raise ValueError("CAMERA_GZ_ROS_PAYLOAD_NOT_CORRELATED")
        evidence(
            "sensor-capture",
            ["VisionFileInputAdapter.offer_ros/drain_one"],
            {"frames": list(adapter.rows), "correlated_samples": len(correlated)},
        )
        evidence(
            "reader-final-timing",
            ["bounded frame consumer"],
            {
                "queue": reader_queue.snapshot(),
                "callback_samples": callback_samples,
                "processing_samples": list(received),
                "ros_counts": dict(ros_counts),
                "adapter": {
                    "written_frames": len(adapter.rows),
                    "received": adapter.received,
                    "dropped": adapter.dropped,
                    "throttled": adapter.throttled,
                },
            },
        )
        result = run_agent(camera_binding, adapter)
        evidence(
            "real-agent-and-decoder",
            result["agent_argv"],
            {
                "input_sha256": result["input_SHA256"],
                "decoder": result["decoder"],
                "output": result["output"],
            },
        )
        result.update(
            stage_evidence=stage_evidence,
            selected_topics=selected,
            gz_image_received=counts["image"],
            gz_camera_info_received=counts["camera_info"],
            gz_samples=native,
            gz_info_samples=list(infos),
            ros_image_received=ros_counts["image"],
            ros_camera_info_received=ros_counts["camera_info"],
            ros_image_samples=received,
            ros_camera_info_samples=ros_info,
            publishers=pubs,
            subscribers=subs,
            CameraInfo_publishers=qos_rows(node, "/aah/camera/camera_info"),
            CameraInfo_subscribers=qos_rows(node, "/aah/camera/camera_info", subscriber=True),
            bridge_argv=argv,
            gz_ros_payload_correlated=True,
            correlated_samples=len(correlated),
            requirement=req.model_dump(mode="json"),
            provision=provision.model_dump(mode="json"),
            simulation_stamp_rate_scope="ROS header time; wall receive rate recorded separately; not real-hardware30FPS",
        )
    except BaseException as exc:
        print(
            json.dumps(
                {
                    "camera": {
                        "selected_topics": selected,
                        "gz_image_received": counts["image"],
                        "gz_camera_info_received": counts["camera_info"],
                        "gz_samples": list(ring),
                        "ros_image_samples": received,
                        "ros_camera_info_samples": ros_info,
                        "reader_queue": reader_queue.snapshot() if reader_queue else None,
                        "ros_counts": ros_counts,
                        "callback_samples": callback_samples,
                        "native_callback_timings": native_callback_timings,
                        "lifecycle_times": lifecycle_times,
                        "completed": False,
                        "stage_evidence": stage_evidence,
                    },
                    "failure": {"type": type(exc).__name__, "reason": str(exc)},
                }
            ),
            flush=True,
        )
        raise
    finally:
        actions = []
        if reader_queue is not None:
            actions.append(("reader-queue", reader_queue.close))
        if adapter is not None:
            actions.append(("adapter", adapter.cleanup))
        if node is not None:
            actions.append(("ros-node", node.destroy_node))
        if initialized:
            actions.append(("rclpy", rclpy.shutdown))
        if selected is not None:
            for key in ("image", "camera_info"):
                actions.append(
                    ("gz-" + key, lambda key=key: gz.unsubscribe(selected[key]["topic"]))
                )
        if bridge is not None:
            actions.append(("bridge", lambda: base_module().reap([("bridge", bridge)], seconds=3)))
        cleanup = cleanup_all(actions)
    if result is not None:
        result["bridge_cleanup"] = cleanup
        print(json.dumps({"camera": result, "failure": None}), flush=True)
    return 0


def cleanup_all(actions):
    """Attempt every owned finalizer, preserving cleanup failures separately."""
    rows = []
    for name, action in actions:
        try:
            result = action()
            if name == "bridge" and (not result or not all(r["clean"] for r in result)):
                raise ValueError("CAMERA_BRIDGE_CLEANUP_FAILED")
            rows.append({"name": name, "clean": True, "result": result})
        except BaseException as exc:
            rows.append({"name": name, "clean": False, "error": str(exc)})
    if not all(r["clean"] for r in rows):
        print(
            json.dumps({"stage": "camera-cleanup", "status": "FAILED", "results": rows}), flush=True
        )
        raise ValueError("CAMERA_CLEANUP_FAILED")
    return rows


def probe_px4_lock(path=Path("/tmp/px4_lock-0"), *, uid=65532, gid=65532):
    """Exclusive owned test file only; never overwrite an existing PX4 lock."""
    import fcntl
    import stat

    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    identity = None
    try:
        st = os.fstat(fd)
        identity = st.st_dev, st.st_ino
        if not stat.S_ISREG(st.st_mode) or (
            st.st_uid,
            st.st_gid,
            stat.S_IMODE(st.st_mode),
            st.st_nlink,
        ) != (uid, gid, 0o600, 1):
            raise ValueError("CAMERA_PX4_LOCK_DAC")
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(fd, b"aah-lock-probe")
        os.fsync(fd)
        fcntl.lockf(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
        st = path.lstat()
        if identity != (st.st_dev, st.st_ino) or st.st_nlink != 1:
            raise ValueError("CAMERA_PX4_LOCK_CHANGED")
        path.unlink()
    return {
        "path": str(path),
        "exclusive_create": True,
        "record_lock": True,
        "write_fsync": True,
        "removed_before_PX4_start": True,
        "uid": uid,
        "gid": gid,
    }


def verify_px4_tmpfs(value, guest):
    """Observe the approved kernel mount/DAC/size before starting Gazebo or PX4."""
    import stat

    from adaptive_agent_harness.contracts.vision_input import camera_guest_ids
    from adaptive_agent_harness.porting.camera_live_review import px4_tmpfs_contract

    if value.get("px4_tmpfs_bytes") != 1048576:
        raise ValueError("CAMERA_PX4_TMPFS_APPROVAL_REQUIRED")
    helper = guest.load_helper(Path(value["mount_helper_path"]), value["mount_helper_sha256"])
    record = helper.mount_record(Path("/proc/self/mountinfo").read_text(), "/tmp")
    path = Path("/tmp")
    if path.is_symlink():
        raise ValueError("CAMERA_PX4_TMPFS_CONTRACT_MISMATCH")
    st, fs = path.stat(), os.statvfs(path)
    result = px4_tmpfs_contract(
        record,
        uid=st.st_uid,
        gid=st.st_gid,
        mode=stat.S_IMODE(st.st_mode),
        size_bytes=fs.f_blocks * fs.f_frsize,
        expected_ids=camera_guest_ids(value),
    )
    try:
        uid, gid = camera_guest_ids(value)
        result["lock_create_delete"] = probe_px4_lock(uid=uid, gid=gid)
    except Exception as exc:
        raise ValueError("CAMERA_PX4_TMPFS_CONTRACT_MISMATCH:LOCK_PROBE:" + str(exc)) from exc
    return result


def supervisor():
    value = plan()
    for name in ("tmp", "mpl"):
        Path("/work", name).mkdir(mode=0o700, exist_ok=True)
    spec = importlib.util.spec_from_file_location(
        "camera_existing_guest", "/opt/harness/vision_standalone_guest.py"
    )
    guest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guest)
    if "file_agent" in value:
        guest.record(
            "agent-runtime-bytes",
            ["verify-files"],
            lambda: guest.check_files(Path("/opt/agent-runtime"), value["agent_runtime_files"]),
        )
        guest.record(
            "agent-model-bytes",
            ["verify-models"],
            lambda: guest.check_files(Path("/opt/agent/models"), value["agent_model_files"]),
        )
    for stage, command, operation in (
        (
            "runtime-bytes",
            ["verify-files"],
            lambda: guest.check_files(Path("/opt/vision-runtime"), value["runtime_files"]),
        ),
        (
            "camera-helper-bytes",
            ["verify-support-files"],
            lambda: guest.check_files(Path("/opt/harness"), value["support_files"]),
        ),
        (
            "camera-model-bytes",
            ["verify-camera-resources"],
            lambda: guest.check_files(Path("/opt/aah-runtime"), value["resource_manifest"]),
        ),
        (
            "agent-bytes",
            ["verify-files"],
            lambda: guest.check_files(Path("/opt/agent"), value["agent_manifest"]),
        ),
        ("imports-mounts", ["mountinfo"], lambda: guest.mounts(value)),
        ("versions", ["strict-versions"], lambda: guest.versions(value)),
        ("dynamic-loader", ["readelf", "ldd"], lambda: guest.native_loader(value["native_paths"])),
        ("schema", ["pydantic-schema"], guest.schema),
    ):
        guest.record(stage, command, operation)
    if value.get("px4_tmpfs_bytes"):
        guest.record(
            "px4-lock-mount",
            ["mountinfo", "stat", "statvfs"],
            lambda: verify_px4_tmpfs(value, guest),
        )
    base = base_module()
    base.gazebo_tool = lambda: "/opt/harness/gz-camera"
    base.commands = lambda digest: (
        (
            "gazebo",
            [
                "/opt/harness/gz-camera",
                "sim",
                "-s",
                "-r",
                "--headless-rendering",
                "/opt/aah-runtime/worlds/default.sdf",
            ],
        ),
        ("px4", ["/usr/local/bin/px4-gazebo"]),
        ("dds", ["/opt/aah-runtime/bin/MicroXRCEAgent", "udp4", "-p", "8888"]),
        ("ros", ["/usr/bin/python3", "-B", "-u", "/opt/harness/camera-live-entry.py", "worker"]),
    )
    stopped = [False]

    def stop(*_):
        stopped[0] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    result = base.run(
        value["simulation_profile"],
        value["profile_sha256"],
        stop_requested=lambda: stopped[0],
        resource_gate=base.ResourceGate(value["resource_policy"]),
    )
    result["execution_logs"] = {}
    for name in ("agent.output", "agent.stderr", "bridge.output", "bridge.stderr"):
        path = Path("/work", name)
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
                stream.seek(0)
                first = stream.read(65536).decode(errors="replace")
            result["execution_logs"][name] = {
                "bytes": path.stat().st_size,
                "sha256": sha,
                "first_65536_bytes": first,
                "full_log_exported": False,
            }
    reader_log = Path("/work/ros.output")
    if reader_log.is_file():
        raw = reader_log.read_bytes()
        if len(raw) > 1024**2:
            raise ValueError("CAMERA_READER_OUTPUT_LIMIT")
        result["worker_evidence"] = {
            "stdout_sha256": hashlib.sha256(raw).hexdigest(),
            "non_json_stdout_first_65536": "\n".join(
                line
                for line in raw.decode(errors="replace").splitlines()
                if not line.startswith("{")
            )[:65536],
            "records": [
                json.loads(line) for line in raw.decode().splitlines() if line.startswith("{")
            ],
        }
    print(json.dumps({"stage": "camera-supervisor", "result": result}), flush=True)
    if (
        result["first_failure"]
        or not result["cleanup"]
        or not all(r["clean"] for r in result["cleanup"])
    ):
        return 1
    # Existing bounded output protocol; never export the40MiB temporary input AVI.
    import base64

    total = 0
    for path in sorted(Path("/work/results").rglob("*")):
        if path.is_dir():
            continue
        if path.is_symlink() or path.stat().st_nlink != 1:
            raise ValueError("CAMERA_OUTPUT_LINK")
        if path.stat().st_size > 8 * 1024**2 - total:
            raise ValueError("CAMERA_OUTPUT_BUDGET")
        raw = path.read_bytes()
        total += len(raw)
        if total > 8 * 1024**2:
            raise ValueError("CAMERA_OUTPUT_BUDGET")
        print(
            json.dumps(
                {
                    "stage": "output-file",
                    "path": str(path.relative_to("/work/results")),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                    "base64": base64.b64encode(raw).decode(),
                }
            ),
            flush=True,
        )
    return 0
