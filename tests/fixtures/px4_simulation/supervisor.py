"""Reviewed read-only session overlay; the accepted Agent and image are unchanged."""

import argparse
import base64
import importlib.util
import json
import math
import os
import re
import signal
import stat
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path


def gazebo_tool():
    return "/opt/harness/gz" if Path("/opt/harness/gz").is_file() else "/usr/bin/gz"


def loaded_gazebo_plugins(child, required, *, proc=Path("/proc")):
    """Read actual mappings in the owned Gazebo process group after Discovery."""
    records = []
    found = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            before = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            if int(before[2]) != child.pid:  # pgrp, not a guessed executable name
                continue
            maps = (entry / "maps").read_text()
            after = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            if before[19] != after[19]:
                raise RuntimeError("GAZEBO_PLUGIN_PROCESS_IDENTITY_CHANGED")
            paths = sorted({line.split()[-1] for line in maps.splitlines() if ".so" in line})
            loaded = [path for path in paths if Path(path).name in required]
            records.append({"pid": int(entry.name), "starttime": before[19], "loaded": loaded})
            found.update(Path(path).name for path in loaded)
        except FileNotFoundError:
            continue
    if set(required) != found:
        raise RuntimeError(
            "GAZEBO_REQUIRED_PLUGIN_NOT_MAPPED:" + ",".join(sorted(set(required) - found))
        )
    return records


def commands(profile_hash):
    return (
        ("gazebo", [gazebo_tool(), "sim", "-s", "-r", "/opt/aah-runtime/worlds/default.sdf"]),
        ("px4", ["/usr/local/bin/px4-gazebo"]),
        ("dds", ["/opt/aah-runtime/bin/MicroXRCEAgent", "udp4", "-p", "8888"]),
        (
            "ros",
            [
                "/usr/bin/python3",
                "-B",
                "-u",
                "/opt/harness/telemetry_reader.py"
                if Path("/opt/harness/telemetry_reader.py").is_file()
                else "/opt/agent/app.py",
                "--role",
                "reader",
                "--profile",
                "/opt/harness/px4-profile.json",
                "--profile-sha256",
                profile_hash,
            ],
        ),
    )


def prepare_fuel(work, *, cache=None):
    """Create only the reviewed private cache under the verified /work tmpfs."""
    cache = cache or Path(os.environ.get("GZ_FUEL_CACHE_PATH", "/work/fuel"))
    if cache != work / "fuel" or work.is_symlink() or cache.is_symlink():
        raise ValueError("GAZEBO_FUEL_PATH_INVALID")
    root = work.stat()
    if root.st_uid != os.geteuid() or root.st_gid != os.getegid():
        raise ValueError("GAZEBO_WORK_OWNER_INVALID")
    cache.mkdir(mode=0o700, exist_ok=True)
    info = cache.stat(follow_symlinks=False)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_gid != os.getegid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("GAZEBO_FUEL_PERMISSIONS_INVALID")
    probe = cache / ".aah-write-probe"
    fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, b"aah")
    finally:
        os.close(fd)
        probe.unlink()
    return dict(path=str(cache), uid=info.st_uid, gid=info.st_gid, mode="0700", writable=True)


def require_custom_plugins(root=Path("/opt/aah-runtime")):
    """Never start a server with missing custom plugins or an alien ELF ABI."""
    rows = []
    for plugin in ET.fromstring((root / "server.config").read_bytes()).iter("plugin"):
        name = plugin.get("filename", "")
        if not name.startswith("lib") or not name.endswith(".so"):
            continue  # Gazebo's own plugins are resolved by its installed loader.
        if Path(name).name != name:
            raise ValueError("GAZEBO_PLUGIN_PATH_INVALID")
        path = root / "lib" / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("GAZEBO_PLUGIN_MISSING:" + name)
        with path.open("rb") as stream:
            header = stream.read(20)
        if (
            header[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(header[16:18], "little") != 3
            or int.from_bytes(header[18:20], "little") != 62
        ):
            raise ValueError("GAZEBO_PLUGIN_ELF_ABI_INVALID:" + name)
        rows.append(dict(filename=name, path=str(path), elf="ELF64_LE_AMD64_SHARED"))
    return rows


def local_transport_context(profile, *, net=Path("/sys/class/net"), proc=Path("/proc/self")):
    """Observe isolated loopback; never change routes or host interfaces."""
    interfaces = sorted(p.name for p in net.iterdir())
    flags = int((net / "lo/flags").read_text().strip(), 16)
    partition = "aah_" + profile["workload_id"].replace("-", "")
    if (
        interfaces != ["lo"]
        or not flags & 1
        or os.environ.get("GZ_IP") != "127.0.0.1"
        or os.environ.get("GZ_PARTITION") != partition
    ):
        raise ValueError("GAZEBO_LOCAL_TRANSPORT_CONTEXT_INVALID")
    return dict(
        interfaces=interfaces,
        loopback_up=True,
        ip="127.0.0.1",
        partition=partition,
        net_namespace=os.readlink(proc / "ns/net"),
        discovery_multicast="239.255.0.7",
        message_port=10317,
        service_port=10318,
        external_network=False,
        multicast_delivery="UNVERIFIED_UNTIL_GRAPH_RESPONSE",
    )


def graph_query(argv, work, index, deadline, tick, records, *, clock=time.monotonic, seconds=4):
    """Allow discovery initialization inside the same 30s budget; reap each query.

    Transport13 TopicList waits two 1000ms heartbeat cycles. A fresh CLI killed
    at 1s cannot finish that initialization. Polling keeps resource gates active.
    """
    row = dict(argv=argv, status="STARTING", clean=False)
    records.append(row)
    child = None
    output = work / f"graph-{index}.output"
    error = work / f"graph-{index}.stderr"
    try:
        with output.open("xb", buffering=0) as stdout, error.open("xb", buffering=0) as stderr:
            child = subprocess.Popen(
                argv,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
            # This is a per-query bound, not an increase of Gazebo's 30s deadline.
            limit = min(deadline, clock() + seconds)
            while child.poll() is None:
                tick()
                if output.stat().st_size + error.stat().st_size > 65536:
                    raise RuntimeError("GAZEBO_QUERY_OUTPUT_LIMIT")
                if clock() >= limit:
                    row["status"] = "TIMEOUT"
                    raise TimeoutError("GAZEBO_QUERY_TIMEOUT")
                time.sleep(0.05)
            row.update(
                status="OK" if child.returncode == 0 else "NONZERO", exit_code=child.returncode
            )
            if output.stat().st_size + error.stat().st_size > 65536:
                raise RuntimeError("GAZEBO_QUERY_OUTPUT_LIMIT")
    except Exception as failure:
        row["first_failure"] = dict(type=type(failure).__name__, reason=str(failure))
        raise
    finally:
        if child is not None:
            cleanup = reap([("graph_query", child)], seconds=0.5)
            row["cleanup"] = cleanup
            row["clean"] = bool(cleanup) and all(r["clean"] for r in cleanup)
        for key, path in (("stdout", output), ("stderr", error)):
            if path.exists():
                with path.open("rb") as stream:
                    row[key] = stream.read(65536).decode(errors="replace")
        if child is not None and not row["clean"]:
            raise RuntimeError("GAZEBO_QUERY_CLEANUP_FAILED")
    return row


def wait_gazebo(child, work, deadline, tick, records, *, clock=time.monotonic):
    ready = min(deadline, clock() + 30)
    while clock() < ready:
        tick()
        if len(records) >= 8:
            raise RuntimeError("GAZEBO_QUERY_BUDGET_EXHAUSTED")
        if child.poll() is not None:
            raise RuntimeError("GAZEBO_EXITED")
        try:
            row = graph_query(
                [gazebo_tool(), "topic", "-l"],
                work,
                len(records),
                ready,
                tick,
                records,
                clock=clock,
            )
            if row["status"] == "NONZERO":
                raise RuntimeError("GAZEBO_CLI_CONTRACT_ERROR")
            if row["status"] != "OK" or "/world/default/stats" not in row["stdout"].splitlines():
                time.sleep(0.1)
                continue
            if len(records) >= 8:
                raise RuntimeError("GAZEBO_QUERY_BUDGET_EXHAUSTED")
            row = graph_query(
                [
                    gazebo_tool(),
                    "service",
                    "-s",
                    "/gazebo/worlds",
                    "--reqtype",
                    "gz.msgs.Empty",
                    "--reptype",
                    "gz.msgs.StringMsg_V",
                    "--timeout",
                    "1000",
                    "--req",
                    "",
                ],
                work,
                len(records),
                ready,
                tick,
                records,
                clock=clock,
            )
            if row["status"] == "NONZERO":
                raise RuntimeError("GAZEBO_CLI_CONTRACT_ERROR")
            if (
                row["status"] == "OK"
                and re.search(r'\bdata:\s*"default"', row["stdout"])
                and child.poll() is None
            ):
                return
        except TimeoutError as error:
            if str(error) != "GAZEBO_QUERY_TIMEOUT":
                raise
        time.sleep(0.1)
    raise TimeoutError("GAZEBO_DISCOVERY_TIMEOUT")


def reap(children, seconds=5):
    """Signal only owned, unreaped Popen leaders; record each component separately."""
    deadline = time.monotonic() + seconds
    rows = []
    for name, child in children:
        try:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError as error:
            rows.append({"component": name, "error": type(error).__name__, "clean": False})
    for name, child in children:
        row = {"component": name, "pid": child.pid, "clean": False}
        try:
            try:
                child.wait(timeout=max(0.001, min(0.5, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=max(0.001, deadline - time.monotonic()))
            row["exit_code"] = child.returncode
            try:
                os.killpg(child.pid, 0)
            except ProcessLookupError:
                row["clean"] = True
        except (OSError, subprocess.TimeoutExpired) as error:
            row["error"] = type(error).__name__
        rows.append(row)
    return rows


class ResourceGate:
    """Guest admission observations; parent independently monitors the WSL host.

    These are /proc namespace observations, never attributed Agent memory or
    proof of cgroup enforcement. The parent verifies limits and OOM separately.
    """

    def __init__(self, policy, *, proc=Path("/proc"), clock=time.monotonic):
        self.policy, self.proc, self.clock = policy, proc, clock
        self.low_since = self.last = self.swap_baseline = self.oom_baseline = None
        self.rows = []
        self.identity = self._identity()
        self.ready = False

    def _identity(self):
        return (self.proc / "self/stat").read_text().rsplit(")", 1)[1].split()[19]

    def check(self):
        p, now = self.policy, self.clock()
        if self._identity() != self.identity:
            raise RuntimeError("SIMULATION_OBSERVER_IDENTITY_CHANGED")
        if self.last is not None and now - self.last > p["maximum_sample_gap_seconds"]:
            raise RuntimeError("HOST_OBSERVATION_GAP")
        if self.last is not None and now - self.last < p["interval_seconds"]:
            return self.ready
        self.last = now
        mem = dict(line.split(":", 1) for line in (self.proc / "meminfo").read_text().splitlines())
        available = int(mem["MemAvailable"].split()[0]) * 1024
        swap = (int(mem["SwapTotal"].split()[0]) - int(mem["SwapFree"].split()[0])) * 1024
        vm = dict(line.split() for line in (self.proc / "vmstat").read_text().splitlines())
        oom = int(vm["oom_kill"])
        self.swap_baseline = swap if self.swap_baseline is None else self.swap_baseline
        self.oom_baseline = oom if self.oom_baseline is None else self.oom_baseline
        pressure = {}
        for kind in ("memory", "cpu"):
            for line in (self.proc / "pressure" / kind).read_text().splitlines():
                fields = line.split()
                pressure[kind + "_" + fields[0]] = float(
                    dict(x.split("=") for x in fields[1:])["avg10"]
                )
        if not all(math.isfinite(v) and 0 <= v <= 100 for v in pressure.values()):
            raise RuntimeError("INVALID_PRESSURE_SAMPLE")
        self.rows.append(
            dict(
                monotonic=now,
                available_bytes=available,
                swap_used_bytes=swap,
                oom_kill_count=oom,
                pressure=pressure,
            )
        )
        if oom != self.oom_baseline:
            raise RuntimeError("HOST_OOM_COUNTER_CHANGED")
        if available < p["critical_available_bytes"]:
            raise RuntimeError("HOST_MEMORY_CRITICAL")
        if available < p["minimum_available_bytes"]:
            self.low_since = now if self.low_since is None else self.low_since
            if now - self.low_since >= p["low_memory_seconds"]:
                raise RuntimeError("HOST_MEMORY_LOW_SUSTAINED")
        else:
            self.low_since = None
        if (
            pressure["memory_some"] > p["maximum_memory_some_avg10"]
            or pressure["memory_full"] > p["maximum_memory_full_avg10"]
            or pressure["cpu_some"] > p["maximum_cpu_some_avg10"]
        ):
            raise RuntimeError("SIMULATION_PRESSURE_EXCEEDED")
        if swap - self.swap_baseline > p["maximum_swap_growth_bytes"]:
            raise RuntimeError("HOST_SWAP_GROWTH")
        self.ready = available >= p["minimum_available_bytes"]
        return self.ready


def run(profile, digest, *, work=Path("/work"), stop_requested=lambda: False, resource_gate=None):
    children, files, events = [], [], []
    report, failure = None, None
    start = time.monotonic()
    deadline = start + profile["timeout_seconds"] - profile["cleanup_seconds"]
    identities = {}
    component_samples = []
    last_component_sample = None
    preparation, graph_queries = {}, []

    def sample_components():
        nonlocal last_component_sample
        now = time.monotonic()
        if last_component_sample is not None and now - last_component_sample < 0.5:
            return
        last_component_sample = now
        for name, child in children:
            if child.poll() is not None:
                continue
            root = Path("/proc") / str(child.pid)
            stat = (root / "stat").read_text().rsplit(")", 1)[1].split()
            identity = stat[19]
            if name in identities and identities[name] != identity:
                raise RuntimeError("SIMULATION_COMPONENT_IDENTITY_CHANGED")
            identities[name] = identity
            status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines())
            if (root / "stat").read_text().rsplit(")", 1)[1].split()[19] != identity:
                raise RuntimeError("SIMULATION_COMPONENT_IDENTITY_CHANGED")
            component_samples.append(
                dict(
                    component=name,
                    pid=child.pid,
                    starttime=identity,
                    elapsed_seconds=now - start,
                    cpu_ticks=int(stat[11]) + int(stat[12]),
                    clock_ticks_per_second=os.sysconf("SC_CLK_TCK"),
                    rss_bytes=int(status["VmRSS"].split()[0]) * 1024,
                    swap_bytes=int(status["VmSwap"].split()[0]) * 1024,
                    scope="COMPONENT_LEADER_NOT_PROCESS_TREE",
                )
            )

    def event(component, state):
        events.append(
            dict(component=component, state=state, elapsed_seconds=time.monotonic() - start)
        )

    def tick():
        if stop_requested():
            raise RuntimeError("EXPLICIT_STOP")
        if resource_gate:
            resource_gate.check()
            sample_components()

    try:
        for name, argv in commands(digest):
            if resource_gate:
                while not resource_gate.check():
                    if stop_requested() or time.monotonic() >= deadline:
                        raise RuntimeError("SIMULATION_STAGE_ADMISSION_STOPPED")
                    time.sleep(0.5)
                event(name, "RESOURCE_GATE_PASSED")
            if any(child.poll() is not None for _, child in children):
                raise RuntimeError("PREVIOUS_STAGE_EXITED")
            if stop_requested():
                raise RuntimeError("EXPLICIT_STOP")
            if name == "gazebo":
                preparation["fuel"] = prepare_fuel(work)
                preparation["transport"] = local_transport_context(profile)
                preparation["plugins"] = require_custom_plugins()
                if Path("/opt/harness/gazebo_cli.cc").is_file():
                    compiler = [
                        "/usr/bin/g++",
                        "-std=c++17",
                        "-O1",
                        "-I/usr/include/gz/transport13",
                        "-I/usr/include/gz/msgs10",
                        "-I/usr/include/gz/utils2",
                        "-I/usr/include/gz/math7",
                        "-I/usr/include/eigen3",
                        "/opt/harness/gazebo_cli.cc",
                        "-o",
                        str(work / "gz"),
                        "-lgz-transport13",
                        "-lgz-msgs10",
                        "-lprotobuf",
                        "-pthread",
                    ]
                    row = graph_query(
                        compiler,
                        work,
                        100,
                        min(deadline, time.monotonic() + 30),
                        tick,
                        graph_queries,
                        seconds=30,
                    )
                    preparation["cli_build"] = row
                    if row["status"] != "OK":
                        raise RuntimeError("GAZEBO_CLI_BUILD_FAILED")
                    binary = (work / "gz").read_bytes()
                    if len(binary) > 524288:
                        raise RuntimeError("GAZEBO_CLI_BUILD_OUTPUT_LIMIT")
                    preparation["cli_binary_base64"] = base64.b64encode(binary).decode()
                    raise RuntimeError("GAZEBO_CLI_HELPER_BUILT")
                if gazebo_tool() == "/opt/harness/gz":
                    os.environ["PATH"] = "/opt/harness:" + os.environ["PATH"]
                preparation["cli_files"] = {
                    "executable": os.path.realpath("/usr/bin/gz"),
                    "config_path": os.environ.get("GZ_CONFIG_PATH"),
                    "configs": {
                        str(p): p.read_text()[:16384]
                        for base in (Path("/usr/share/gz"), Path("/usr/lib/x86_64-linux-gnu/gz"))
                        if base.exists()
                        for p in base.rglob("*.yaml")
                    },
                    "transport_libraries": [
                        str(p) for p in Path("/usr/lib/x86_64-linux-gnu").glob("libgz-transport*")
                    ],
                }
            output = (work / (name + ".output")).open("xb", buffering=0)
            error = (work / (name + ".stderr")).open("xb", buffering=0)
            files.extend((output, error))
            child = subprocess.Popen(
                argv,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=error,
                start_new_session=True,
            )
            children.append((name, child))
            if resource_gate:
                last_component_sample = None
                sample_components()
            event(name, "PROCESS_STARTED_NOT_YET_READY")
            if name == "gazebo":
                wait_gazebo(child, work, deadline, tick, graph_queries)
                preparation["plugin_load_evidence"] = loaded_gazebo_plugins(
                    child, {p["filename"] for p in preparation["plugins"]}
                )
                event(name, "WORLD_DISCOVERED")
        while time.monotonic() < deadline:
            if resource_gate:
                resource_gate.check()
                sample_components()
            if stop_requested():
                raise RuntimeError("EXPLICIT_STOP")
            for name, child in children[:-1]:
                if child.poll() is not None:
                    raise RuntimeError(name.upper() + "_EXITED")
            if any(Path(f.name).stat().st_size > 1024**2 for f in files):
                raise RuntimeError("OUTPUT_LIMIT")
            if children[-1][1].poll() is not None:
                if children[-1][1].wait(timeout=1) != 0:
                    raise RuntimeError("ROS_NODE_CRASH")
                report = json.loads((work / "ros.output").read_bytes())
                if report.get("failure"):
                    raise RuntimeError(report["failure"])
                event("ros", "READER_COMPLETED")
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("CONTAINER_TIMEOUT")
    except Exception as error:
        failure = dict(type=type(error).__name__, reason=str(error))
    finally:
        cleanup = reap(children, profile["cleanup_seconds"])
        for f in files:
            f.close()
        event("supervisor", "DRAIN_FINISHED")
    logs = {}
    for name, _ in children:
        logs[name] = {}
        for suffix in ("output", "stderr"):
            path = work / (name + "." + suffix)
            if name == "ros" and suffix == "output":
                continue
            with path.open("rb") as f:
                logs[name][suffix] = f.read(65536).decode(errors="replace")
    return dict(
        telemetry=report,
        first_failure=failure,
        lifecycle=events,
        cleanup=cleanup,
        logs=logs,
        resource_observations=[] if resource_gate is None else resource_gate.rows,
        component_resource_samples=component_samples,
        runtime_preparation=preparation,
        graph_queries=graph_queries,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--profile-sha256", required=True)
    parser.add_argument("--resource-policy")
    args = parser.parse_args()
    if args.profile != "/opt/harness/px4-profile.json" or os.geteuid() != 65532:
        raise ValueError("SIMULATION_FIXED_PROFILE_REQUIRED")
    spec = importlib.util.spec_from_file_location("accepted_reader", "/opt/agent/app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    profile = json.loads(Path(args.profile).read_bytes())
    if module.canonical_sha(profile) != args.profile_sha256 or profile["flight_control"]:
        raise ValueError("SIMULATION_PROFILE_CHANGED")
    if profile["network"] != "SINGLE_CONTAINER_LOOPBACK":
        raise ValueError("SIMULATION_NETWORK_CHANGED")
    # No stdin/control channel, automatic arming or Offboard command exists.
    os.environ["PX4_SYS_AUTOSTART"] = "4001"
    stopped = [False]

    def stop(*_):
        stopped[0] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    gate = None
    if args.resource_policy:
        if args.resource_policy != "/opt/harness/simulation-resource-policy.json":
            raise ValueError("SIMULATION_FIXED_RESOURCE_POLICY_REQUIRED")
        gate = ResourceGate(json.loads(Path(args.resource_policy).read_bytes()))
    result = run(
        profile, args.profile_sha256, stop_requested=lambda: stopped[0], resource_gate=gate
    )
    print(json.dumps(result, allow_nan=False), flush=True)
    return int(
        bool(result["first_failure"])
        or not result["cleanup"]
        or not all(row["clean"] for row in result["cleanup"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
