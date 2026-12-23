"""Synthetic ROS 2 fixture. ROS imports occur only inside explicitly run node roles."""

import argparse
import errno
import hashlib
import json
import os
import resource
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path


def emit(value):
    print(json.dumps(value, sort_keys=True, allow_nan=False), flush=True)


def node(role, config):
    started = time.monotonic()
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
    from rclpy.utilities import get_rmw_implementation_identifier
    from std_msgs.msg import String

    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    rclpy.init(args=[])
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    instance = Node("aah_synthetic_" + role)
    qos = QoSProfile(
        depth=64, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE
    )
    startup = time.monotonic() - started
    events, health, invalid = [], False, 0
    sent = 0
    discovery = None
    deadline = time.monotonic() + 20
    subscriptions = []
    try:
        if role == "subscriber":

            def receive(message):
                nonlocal invalid
                try:
                    data = json.loads(message.data)
                    if (
                        set(data) != {"message_id", "sequence", "sent_ns", "workload_id"}
                        or data["workload_id"] != config["workload_id"]
                        or type(data["sequence"]) is not int
                        or not 0 <= data["sequence"] < config["messages"]
                        or data["message_id"]
                        != config["workload_id"].replace("-", "") + ":" + str(data["sequence"])
                        or type(data["sent_ns"]) is not int
                        or data["sent_ns"] < 0
                    ):
                        raise ValueError("MESSAGE_INVALID")
                    if len(events) >= 2 * config["messages"]:
                        raise ValueError("EVENT_LIMIT")
                    events.append(
                        {k: data[k] for k in ("message_id", "sequence", "sent_ns")}
                        | {"received_ns": time.monotonic_ns()}
                    )
                except (ValueError, KeyError, TypeError):
                    invalid += 1

            def receive_health(message):
                nonlocal health, invalid
                try:
                    data = json.loads(message.data)
                    if data != {"workload_id": config["workload_id"], "status": "READY"}:
                        raise ValueError("HEALTH_INVALID")
                    health = True
                except (ValueError, TypeError):
                    invalid += 1

            subscriptions.append(
                instance.create_subscription(String, "/aah/synthetic_sensor", receive, qos)
            )
            subscriptions.append(
                instance.create_subscription(String, "/aah/health", receive_health, qos)
            )
            while not stopped and time.monotonic() < deadline:
                rclpy.spin_once(instance, timeout_sec=0.01)
                if len(events) >= config["messages"] and health:
                    break
            result = {
                "role": role,
                "events": events,
                "health_received": health,
                "invalid_messages": invalid,
                "startup_seconds": startup,
                "pid": os.getpid(),
            }
        else:
            publisher = instance.create_publisher(String, "/aah/synthetic_sensor", qos)
            status = instance.create_publisher(String, "/aah/health", qos)
            discovery_start = time.monotonic()
            while not stopped and time.monotonic() - discovery_start < 5:
                rclpy.spin_once(instance, timeout_sec=0.01)
                if publisher.get_subscription_count() == 1 and status.get_subscription_count() == 1:
                    discovery = time.monotonic() - discovery_start
                    break
            if discovery is None:
                raise RuntimeError("DDS_DISCOVERY_TIMEOUT")

            def tick():
                nonlocal sent
                if sent >= config["messages"]:
                    return
                status.publish(
                    String(
                        data=json.dumps({"workload_id": config["workload_id"], "status": "READY"})
                    )
                )
                publisher.publish(
                    String(
                        data=json.dumps(
                            {
                                "workload_id": config["workload_id"],
                                "message_id": config["workload_id"].replace("-", "")
                                + ":"
                                + str(sent),
                                "sequence": sent,
                                "sent_ns": time.monotonic_ns(),
                            }
                        )
                    )
                )
                sent += 1

            timer = instance.create_timer(1 / config["rate_hz"], tick)
            while not stopped and time.monotonic() < deadline and sent < config["messages"]:
                rclpy.spin_once(instance, timeout_sec=0.01)
            instance.destroy_timer(timer)
            # Keep the DDS writer alive while reliable acknowledgements drain.
            drain = time.monotonic() + 2
            while not stopped and time.monotonic() < drain:
                rclpy.spin_once(instance, timeout_sec=0.01)
            result = {
                "role": role,
                "published": sent,
                "discovery_seconds": discovery,
                "startup_seconds": startup,
                "pid": os.getpid(),
            }
    finally:
        instance.destroy_node()
        rclpy.shutdown()
    result["rmw_identifier"] = get_rmw_implementation_identifier()
    result["graceful_shutdown"] = not stopped
    emit(result)
    return 0 if not stopped else 143


def probe(config):
    def read(path):
        return Path(path).read_text().strip()

    def denied(path):
        try:
            Path(path).write_bytes(b"probe")
            return False
        except OSError as exc:
            return exc.errno in (errno.EROFS, errno.EPERM, errno.EACCES)

    status = dict(row.split(":", 1) for row in read("/proc/self/status").splitlines())
    quota, period = read("/sys/fs/cgroup/cpu.max").split()
    checks = {
        "nonroot": os.getuid() == 65532 and os.getgid() == 65532,
        "no_capabilities": int(status["CapEff"], 16) == 0,
        "no_new_privileges": int(status["NoNewPrivs"]) == 1,
        "cpu_affinity": sorted(os.sched_getaffinity(0)) == config["cpu_affinity"],
        "cpu_quota": quota != "max" and int(quota) / int(period) == 2,
        "memory_max": int(read("/sys/fs/cgroup/memory.max")) == config["ram_bytes"],
        "swap_max": read("/sys/fs/cgroup/memory.swap.max") == "0",
        "pids_max": int(read("/sys/fs/cgroup/pids.max")) == config["pids"],
        "readonly_root": denied("/aah-forbidden"),
        "readonly_agent": denied("/opt/agent/aah-forbidden"),
        "network_interfaces": sorted(p.name for p in Path("/sys/class/net").iterdir()) == ["lo"],
        "rmw": os.environ.get("RMW_IMPLEMENTATION") == "rmw_fastrtps_cpp",
    }
    with socket.socket() as channel:
        channel.settimeout(1)
        try:
            channel.connect(("192.0.2.1", 9))
            checks["network_denied"] = False
        except OSError as exc:
            checks["network_denied"] = exc.errno in (errno.ENETUNREACH, errno.EPERM, errno.EACCES)
    mounts = [
        line for line in read("/proc/self/mountinfo").splitlines() if line.split()[4] == "/work"
    ]
    checks["work_tmpfs"] = (
        len(mounts) == 1
        and " - tmpfs " in mounts[0]
        and all(item in mounts[0].split()[5].split(",") for item in ("noexec", "nosuid", "nodev"))
    )
    stats = os.statvfs("/work")
    checks["work_size"] = stats.f_blocks * stats.f_frsize == config["scratch_bytes"]
    return checks


def supervisor(config, profile_sha):
    checks = probe(config)
    if not all(checks.values()):
        raise ValueError("ROS2_GUEST_POLICY_MISMATCH")

    def terminate(*_):
        raise TimeoutError("ROS2_TERMINATION_REQUESTED")

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    started_ns = time.monotonic_ns()
    deadline = time.monotonic() + 24
    processes = []
    peak = [0]
    udp_ports = set()
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            total = 0
            for directory in Path("/proc").iterdir():
                if directory.name.isdecimal():
                    try:
                        fields = dict(
                            row.split(":", 1)
                            for row in (directory / "status").read_text().splitlines()
                        )
                        total += sum(
                            int(fields.get(key, "0 kB").split()[0]) * 1024
                            for key in ("VmRSS", "VmSwap")
                        )
                    except (OSError, ValueError):
                        pass  # Descriptive sampled metric only; cgroup limit remains enforced.
            peak[0] = max(peak[0], total)
            for table in ("/proc/net/udp", "/proc/net/udp6"):
                try:
                    for line in Path(table).read_text().splitlines()[1:]:
                        udp_ports.add(int(line.split()[1].split(":")[1], 16))
                except (OSError, ValueError, IndexError):
                    pass  # Empty/unknown socket evidence is rejected by the parent validator.
            stop.wait(0.05)

    monitor = threading.Thread(target=sample)
    monitor.start()
    child_results = {}
    try:
        for role in ("subscriber", "publisher"):
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-u",
                        __file__,
                        "--role",
                        role,
                        "--profile",
                        sys.argv[sys.argv.index("--profile") + 1],
                        "--profile-sha256",
                        profile_sha,
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
            )
        # communicate drains each bounded synthetic child report and reaps direct children.
        for process in reversed(processes):
            out, error = process.communicate(timeout=max(0.001, deadline - time.monotonic()))
            if process.returncode != 0 or len(out) > 131072 or len(error) > 65536:
                raise ValueError("ROS2_CHILD_FAILED")
            value = json.loads(out)
            if value["role"] in child_results:
                raise ValueError("ROS2_DUPLICATE_ROLE")
            child_results[value["role"]] = value
    finally:
        # Fixed child roles cannot spawn arbitrary applications. Never signal an unrelated PID.
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        cleanup = time.monotonic() + 1
        for process in processes:
            try:
                process.wait(timeout=max(0.001, cleanup - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=1)
        stop.set()
        monitor.join(timeout=1)
    pub, sub = child_results["publisher"], child_results["subscriber"]
    if pub["rmw_identifier"] != "rmw_fastrtps_cpp" or sub["rmw_identifier"] != "rmw_fastrtps_cpp":
        raise ValueError("ROS2_ACTUAL_RMW_MISMATCH")
    finished_ns = time.monotonic_ns()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    own_usage = resource.getrusage(resource.RUSAGE_SELF)
    emit(
        {
            "protocol": "AAH_ROS2_TOPIC_V1",
            "workload_id": config["workload_id"],
            "profile_sha256": profile_sha,
            "published": pub["published"],
            "events": sub["events"],
            "invalid_messages": sub["invalid_messages"],
            "health_received": sub["health_received"],
            "discovery_seconds": pub["discovery_seconds"],
            "publisher_startup_seconds": pub["startup_seconds"],
            "subscriber_startup_seconds": sub["startup_seconds"],
            "elapsed_seconds": (finished_ns - started_ns) / 1e9,
            "started_ns": started_ns,
            "finished_ns": finished_ns,
            "cpu_seconds": usage.ru_utime
            + usage.ru_stime
            + own_usage.ru_utime
            + own_usage.ru_stime,
            "sampled_tree_rss_swap_bytes": peak[0],
            "cgroup_memory_peak_charged_bytes": int(Path("/sys/fs/cgroup/memory.peak").read_text()),
            "graceful_shutdown": pub["graceful_shutdown"] and sub["graceful_shutdown"],
            "children_reaped": all(p.returncode == 0 for p in processes),
            "publisher_pid": pub["pid"],
            "subscriber_pid": sub["pid"],
            "observed_udp_local_ports": sorted(udp_ports),
            "probe": checks,
        }
    )
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--role", choices=("supervisor", "publisher", "subscriber"), default="supervisor"
    )
    parser.add_argument("--profile", required=True)
    parser.add_argument("--profile-sha256", required=True)
    args = parser.parse_args()
    raw = Path(args.profile).read_bytes()
    if len(raw) > 8192:
        raise ValueError("ROS2_PROFILE_LIMIT")
    if sys.version_info[:2] != (3, 12):
        raise ValueError("ROS2_PYTHON_ABI_MISMATCH")
    config = json.loads(raw)
    canonical = {k: v for k, v in config.items() if k != "created_at"}
    actual_hash = hashlib.sha256(
        (
            json.dumps(canonical, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            + "\n"
        ).encode()
    ).hexdigest()
    if actual_hash != args.profile_sha256:
        raise ValueError("ROS2_PROFILE_HASH_MISMATCH")
    if not (10 <= config["messages"] <= 256 and 10 <= config["rate_hz"] <= 100):
        raise ValueError("ROS2_WORKLOAD_LIMIT")
    if args.role != "supervisor":
        return node(args.role, config)
    return supervisor(config, args.profile_sha256)


if __name__ == "__main__":
    raise SystemExit(main())
