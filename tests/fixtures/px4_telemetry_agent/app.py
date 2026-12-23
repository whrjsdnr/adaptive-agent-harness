"""Read-only ROS telemetry fixture. No imports, processes or files at module import."""

import argparse
import hashlib
import importlib
import importlib.util
import json
import math
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

TYPES = {
    "vehicle_status": "VehicleStatus",
    "vehicle_local_position": "VehicleLocalPosition",
    "vehicle_attitude": "VehicleAttitude",
    "battery_status": "BatteryStatus",
}


def canonical_sha(data):
    def clean(v):
        if isinstance(v, dict):
            return {
                k: clean(x) for k, x in v.items() if k != "created_at" or "schema_version" not in v
            }
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v

    return hashlib.sha256(
        (
            json.dumps(clean(data), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            + "\n"
        ).encode()
    ).hexdigest()


def summarize(key, message):
    if key == "vehicle_status":
        data = {k: getattr(message, k) for k in ("arming_state", "nav_state")}
        valid = all(type(v) is int and 0 <= v <= 255 for v in data.values())
        state = data
    elif key == "vehicle_local_position":
        data = {k: getattr(message, k) for k in ("x", "y", "z", "xy_valid", "z_valid")}
        valid = all(math.isfinite(data[k]) for k in ("x", "y", "z"))
        state = {k: data[k] for k in ("xy_valid", "z_valid")}
    elif key == "vehicle_attitude":
        # ROS generated fixed arrays can contain NumPy float32 scalars.
        data = {"q": [float(value) for value in message.q]}
        valid = len(data["q"]) == 4 and all(math.isfinite(v) for v in data["q"])
        valid = valid and abs(sum(v * v for v in data["q"]) - 1) <= 0.1
        state = {"valid_quaternion": valid}
    elif key == "battery_status":
        data = {"connected": message.connected, "voltage_v": message.voltage_v}
        valid = math.isfinite(message.voltage_v) and message.voltage_v >= 0
        state = {"connected": message.connected}
    else:
        raise ValueError("TOPIC_NOT_ALLOWED")
    # Invalid values must not prevent a bounded validity record or escape as NaN JSON.
    safe = {k: v if not isinstance(v, float) or math.isfinite(v) else None for k, v in data.items()}
    if "q" in safe:
        safe["q"] = [v if math.isfinite(v) else None for v in safe["q"]]
    return valid, canonical_sha(safe), canonical_sha(state)


def read_installed_message(root, relative, *, owner_uid=0, require_readonly=True):
    """Read one bounded message through trusted, descriptor-relative ROS install links.

    This is a PX4 fixture policy only. It does not change Managed file validation.
    Both traversals must identify the same directories, links and final inode.
    """
    root = Path(root)
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("PX4_MESSAGE_ROOT_INVALID")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW

    def identity(s):
        return (
            s.st_dev,
            s.st_ino,
            s.st_mode,
            s.st_uid,
            s.st_gid,
            s.st_size,
            s.st_mtime_ns,
            s.st_ctime_ns,
            s.st_nlink,
        )

    def trusted(s):
        if s.st_uid != owner_uid or (not stat.S_ISLNK(s.st_mode) and s.st_mode & 0o022):
            raise ValueError("PX4_MESSAGE_UNTRUSTED_OWNER_OR_MODE")

    def normalized(parts):
        result = []
        for part in parts:
            if part in ("", "."):
                continue
            if part == "..":
                if not result:
                    raise ValueError("PX4_MESSAGE_PATH_ESCAPE")
                result.pop()
            else:
                result.append(part)
        return result

    # No symlink in the trusted root's ancestry, including the root itself.
    root_fd = os.open("/", flags | os.O_DIRECTORY)
    try:
        for part in root.parts[1:]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=root_fd)
            os.close(root_fd)
            root_fd = child
        trusted(os.fstat(root_fd))
        if require_readonly and not os.fstatvfs(root_fd).f_flag & os.ST_RDONLY:
            raise ValueError("PX4_MESSAGE_ROOT_NOT_READONLY")

        def walk():
            pending = list(Path(relative).parts)
            if Path(relative).is_absolute() or ".." in pending or not pending:
                raise ValueError("PX4_MESSAGE_PATH_ESCAPE")
            fd = os.dup(root_fd)
            current, seen, trace = [], set(), [(".", identity(os.fstat(fd)))]
            try:
                while pending:
                    name = pending.pop(0)
                    s = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    trusted(s)
                    trace.append(("/".join([*current, name]), identity(s)))
                    if stat.S_ISLNK(s.st_mode):
                        key = (s.st_dev, s.st_ino)
                        if key in seen or len(seen) >= 32:
                            raise ValueError("PX4_MESSAGE_SYMLINK_CYCLE")
                        seen.add(key)
                        target = Path(os.readlink(name, dir_fd=fd))
                        if target.is_absolute():
                            try:
                                parts = target.relative_to(root).parts
                            except ValueError as exc:
                                raise ValueError("PX4_MESSAGE_PATH_ESCAPE") from exc
                        else:
                            parts = (*current, *target.parts)
                        pending = [*normalized(parts), *pending]
                        current = []
                        os.close(fd)
                        fd = os.dup(root_fd)
                        continue
                    if not pending:
                        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > 65536:
                            raise ValueError("PX4_MESSAGE_FILE_INVALID")
                        final = os.open(name, flags | os.O_NONBLOCK, dir_fd=fd)
                        if identity(os.fstat(final)) != identity(s):
                            os.close(final)
                            raise ValueError("PX4_MESSAGE_FILE_REPLACED")
                        return final, trace
                    if not stat.S_ISDIR(s.st_mode):
                        raise ValueError("PX4_MESSAGE_PATH_INVALID")
                    child = os.open(name, flags | os.O_DIRECTORY, dir_fd=fd)
                    if identity(os.fstat(child)) != identity(s):
                        os.close(child)
                        raise ValueError("PX4_MESSAGE_FILE_REPLACED")
                    os.close(fd)
                    fd = child
                    current.append(name)
                raise ValueError("PX4_MESSAGE_FILE_INVALID")
            finally:
                os.close(fd)

        fd, trace = walk()
        try:
            before = identity(os.fstat(fd))
            raw = os.read(fd, 65537)
            if len(raw) != before[5] or len(raw) > 65536 or identity(os.fstat(fd)) != before:
                raise ValueError("PX4_MESSAGE_FILE_CHANGED")
            other, after = walk()
            try:
                if trace != after or identity(os.fstat(other)) != before:
                    raise ValueError("PX4_MESSAGE_FILE_REPLACED")
            finally:
                os.close(other)
            return raw
        finally:
            os.close(fd)
    finally:
        os.close(root_fd)


def verify_message_files(profile):
    from ament_index_python.packages import get_package_share_directory

    root = Path("/opt/px4_ros2")
    directory = Path(get_package_share_directory("px4_msgs")) / "msg"
    try:
        relative = directory.relative_to(root)
    except ValueError as exc:
        raise ValueError("PX4_MESSAGE_PATH_ESCAPE") from exc
    for binding in profile["topics"]:
        raw = read_installed_message(root, relative / (TYPES[binding["key"]] + ".msg"))
        lines = raw.decode("utf-8").splitlines()
        normalized = (
            "\n".join(x.split("#", 1)[0].strip() for x in lines if x.split("#", 1)[0].strip())
            + "\n"
        )
        if hashlib.sha256(normalized.encode()).hexdigest() != binding["definition_sha256"]:
            raise ValueError("PX4_MESSAGE_DEFINITION_CHANGED")


def reader(profile, profile_hash):
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data

    verify_message_files(profile)
    messages = importlib.import_module("px4_msgs.msg")
    rclpy.init(args=[])
    node = Node("aah_readonly_telemetry", enable_rosout=False, start_parameter_services=False)
    start = time.monotonic_ns()
    records, subscriptions = [], []
    dropped = 0
    failure = None
    ready = set()
    receive_id = 0
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for binding in profile["topics"]:
            key = binding["key"]
            topic = (
                "/fmu/out/"
                + key
                + ("_v" + str(binding["message_version"]) if binding["message_version"] else "")
            )
            ros_type = "px4_msgs/msg/" + TYPES[key]
            cls = getattr(messages, TYPES[key])
            if getattr(cls, "MESSAGE_VERSION", 0) != binding["message_version"]:
                raise ValueError("MESSAGE_VERSION_MISMATCH")

            def receive(message, key=key, topic=topic, ros_type=ros_type):
                nonlocal dropped, receive_id
                receive_id += 1
                if len(records) >= profile["max_events"]:
                    dropped += 1
                    return
                valid, payload, state = summarize(key, message)
                records.append(
                    {
                        "topic": topic,
                        "ros_type": ros_type,
                        "receive_id": receive_id,
                        "timestamp_us": int(message.timestamp),
                        "received_monotonic_ns": time.monotonic_ns(),
                        "payload_sha256": payload,
                        "state_sha256": state,
                        "valid": valid,
                        "publisher_sequence": None,
                    }
                )

            subscriptions.append(
                node.create_subscription(cls, topic, receive, qos_profile_sensor_data)
            )
            ready.add((topic, ros_type))
        discovery_started = time.monotonic()
        discovery_seconds = None
        discovery_deadline = discovery_started + profile["startup_seconds"]
        while not stopped and time.monotonic() < discovery_deadline:
            available = dict(node.get_topic_names_and_types())
            mismatch = any(t in available and set(available[t]) != {ty} for t, ty in ready)
            if mismatch:
                failure = "TYPE_MISMATCH"
                break
            # Own subscriptions also appear in the graph: require actual publishers.
            if all(
                t in available and ty in available[t] and node.count_publishers(t) > 0
                for t, ty in ready
            ):
                discovery_seconds = time.monotonic() - discovery_started
                break
            rclpy.spin_once(node, timeout_sec=0.05)
        else:
            failure = "TOPIC_TIMEOUT"
        end = time.monotonic() + profile["observation_seconds"]
        while not failure and not stopped and time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.05)
    finally:
        for subscription in subscriptions:
            node.destroy_subscription(subscription)
        node.destroy_node()
        rclpy.shutdown()
    return {
        "workload_id": profile["workload_id"],
        "profile_sha256": profile_hash,
        "evidence": "MEASURED",
        "start_ns": start,
        "finish_ns": time.monotonic_ns(),
        "events": records,
        "dropped_after_capture_limit": dropped,
        "discovery_seconds": discovery_seconds,
        "failure": failure or ("ROS_NODE_CRASH" if stopped else None),
    }


def cleanup(children, seconds=5):
    deadline = time.monotonic() + seconds
    for p in children:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGTERM)  # Owned, unreaped Popen session leader only.
    for p in children:
        try:
            p.wait(timeout=max(0.001, min(1, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=max(0.001, deadline - time.monotonic()))
    if not all(p.returncode is not None for p in children):
        return False
    for p in children:
        try:
            os.killpg(p.pid, 0)  # Observation only; never signal an unverified residual group.
        except ProcessLookupError:
            continue
        except PermissionError:
            return False
        return False
    return True


def supervise(profile, args):
    children = []
    work = Path("/work")
    log_files = []
    try:
        for name, argv in (
            ("dds", ["MicroXRCEAgent", "udp4", "-p", "8888"]),
            ("px4", ["px4-gazebo"]),
            (
                "ros",
                [
                    sys.executable,
                    "-B",
                    "-u",
                    __file__,
                    "--role",
                    "reader",
                    "--profile",
                    args.profile,
                    "--profile-sha256",
                    args.profile_sha256,
                ],
            ),
        ):
            # Existing files are never overwritten; no shell, interactive PX4 stdin or control tool.
            output = (work / (name + ".output")).open("xb", buffering=0)
            log_files.append(output)
            error = subprocess.STDOUT
            if name == "ros":
                error = (work / "ros.stderr").open("xb", buffering=0)
                log_files.append(error)
            p = subprocess.Popen(
                argv,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=error,
                start_new_session=True,
            )
            children.append(p)
        deadline = time.monotonic() + profile["timeout_seconds"] - profile["cleanup_seconds"]
        while time.monotonic() < deadline:
            if children[0].poll() is not None:
                raise RuntimeError("DDS_AGENT_EXITED")
            if children[1].poll() is not None:
                raise RuntimeError("PX4_EXITED")
            if children[2].poll() is not None:
                break
            if any(Path(f.name).stat().st_size > 1024**2 for f in log_files):
                raise RuntimeError("OUTPUT_LIMIT")
            time.sleep(0.05)
        else:
            raise TimeoutError("CONTAINER_TIMEOUT")
        children[2].wait(timeout=1)
        if children[2].returncode != 0:
            raise RuntimeError("ROS_NODE_CRASH")
        raw = (work / "ros.output").read_bytes()
        if len(raw) > 1024**2:
            raise ValueError("OUTPUT_LIMIT")
        # Result is data; parent performs Schema/hash/approval/runtime acceptance.
        report = json.loads(raw)
    finally:
        reaped = cleanup(children, profile["cleanup_seconds"])
        for f in log_files:
            f.close()
    if not reaped:
        raise RuntimeError("CLEANUP_FAILED")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=("supervisor", "reader"), default="supervisor")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--profile-sha256", required=True)
    args = parser.parse_args()
    path = Path(args.profile)
    if path.is_symlink() or path.stat().st_size > 16384:
        raise ValueError("PROFILE_INVALID")
    profile = json.loads(path.read_bytes())
    if canonical_sha(profile) != args.profile_sha256:
        raise ValueError("PROFILE_HASH_CHANGED")
    if profile["flight_control"] or profile["network"] != "SINGLE_CONTAINER_LOOPBACK":
        raise ValueError("READONLY_PROFILE_REQUIRED")
    verify_message_files(profile)
    spec = importlib.util.spec_from_file_location(
        "aah_ros2_policy", "/opt/harness/ros2_policy_probe.py"
    )
    policy_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy_module)
    resource_probes = policy_module.probe(profile)
    if not all(resource_probes.values()):
        raise ValueError("PX4_GUEST_POLICY_UNVERIFIED")
    result = (
        reader(profile, args.profile_sha256) if args.role == "reader" else supervise(profile, args)
    )
    result["resource_probes"] = resource_probes
    try:
        result["kernel_memory_peak_charged_bytes"] = int(
            Path("/sys/fs/cgroup/memory.peak").read_text()
        )
    except (OSError, ValueError):
        result["kernel_memory_peak_charged_bytes"] = None
    print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
