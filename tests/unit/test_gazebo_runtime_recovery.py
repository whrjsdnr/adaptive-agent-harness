"""Static and mocked recovery boundaries; no Gazebo, DDS, PX4 or Docker run."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from adaptive_agent_harness.porting.px4_runtime_bundle import inspect_gazebo_plugins


@pytest.fixture
def supervisor():
    path = Path(__file__).parents[1] / "fixtures/px4_simulation/supervisor.py"
    spec = importlib.util.spec_from_file_location("gazebo_recovery", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fuel_missing_directory_is_created_private_and_writable(supervisor, tmp_path):
    row = supervisor.prepare_fuel(tmp_path, cache=tmp_path / "fuel")
    assert row["writable"] and row["mode"] == "0700"
    assert list((tmp_path / "fuel").iterdir()) == []


@pytest.mark.parametrize("fault", ["mode", "file", "symlink", "escape", "denied"])
def test_fuel_bad_path_or_write_permission_blocks(supervisor, tmp_path, monkeypatch, fault):
    cache = tmp_path / "fuel"
    if fault == "mode":
        cache.mkdir(mode=0o755)
    elif fault == "file":
        cache.write_text("file")
    elif fault == "symlink":
        cache.symlink_to(tmp_path, target_is_directory=True)
    elif fault == "escape":
        cache = tmp_path.parent / "fuel"
    else:
        monkeypatch.setattr(
            supervisor.os,
            "open",
            lambda *a, **k: (_ for _ in ()).throw(PermissionError("readonly or denied")),
        )
    with pytest.raises((ValueError, OSError)):
        supervisor.prepare_fuel(tmp_path, cache=cache)


@pytest.fixture
def plugin(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "server.config").write_text(
        '<server_config><plugin filename="libGstCameraSystem.so" '
        'name="custom::GstCameraSystem"/></server_config>'
    )
    header = bytearray(20)
    header[:6] = b"\x7fELF\x02\x01"
    header[16:18] = (3).to_bytes(2, "little")
    header[18:20] = (62).to_bytes(2, "little")
    path = tmp_path / "lib/libGstCameraSystem.so"
    path.write_bytes(header)
    return tmp_path, path


@pytest.mark.parametrize(
    "fault", [None, "missing", "machine", "major", "hook", "needed", "unknown"]
)
def test_static_plugin_missing_elf_abi_symbols_and_dependencies(plugin, fault):
    root, path = plugin
    if fault == "missing":
        path.unlink()
    elif fault == "machine":
        raw = bytearray(path.read_bytes())
        raw[18:20] = (183).to_bytes(2, "little")
        path.write_bytes(raw)
    soname = "libgz-sim7.so.7" if fault == "major" else "libgz-sim8.so.8"
    text = f"(NEEDED) Shared library: [{soname}]\n"
    text += "1: 0000 100 FUNC GLOBAL DEFAULT " + ("UND" if fault == "hook" else "13")
    text += " GzPluginHook\n"
    inventory = None if fault == "unknown" else (set() if fault == "needed" else {soname})
    result = inspect_gazebo_plugins(root, readelf=lambda _: text, available_libraries=inventory)
    assert result["status"] == ("BLOCKED" if fault else "CUSTOM_PLUGIN_STATIC_CHECKS_PASSED")
    assert result["actual_loading"] == "NOT_RUN" and not result["execution_authority"]
    if fault == "missing":
        assert result["blockers"] == ["MISSING_PLUGIN:libGstCameraSystem.so"]


def test_guest_refuses_missing_plugin_before_server_start(supervisor, plugin):
    root, path = plugin
    path.unlink()
    with pytest.raises(ValueError, match="GAZEBO_PLUGIN_MISSING"):
        supervisor.require_custom_plugins(root)


@pytest.mark.parametrize("fault", [None, "host_network", "loopback_down", "partition", "ip"])
def test_network_none_loopback_and_partition_observation(supervisor, tmp_path, monkeypatch, fault):
    net, proc = tmp_path / "net", tmp_path / "self"
    (net / "lo").mkdir(parents=True)
    (net / "lo/flags").write_text("0x8" if fault == "loopback_down" else "0x9")
    if fault == "host_network":
        (net / "eth0").mkdir()
    (proc / "ns").mkdir(parents=True)
    (proc / "ns/net").symlink_to("net:[123]")
    monkeypatch.setenv("GZ_IP", "0.0.0.0" if fault == "ip" else "127.0.0.1")
    monkeypatch.setenv("GZ_PARTITION", "foreign" if fault == "partition" else "aah_abc")
    if fault:
        with pytest.raises(ValueError, match="LOCAL_TRANSPORT_CONTEXT"):
            supervisor.local_transport_context({"workload_id": "abc"}, net=net, proc=proc)
    else:
        row = supervisor.local_transport_context({"workload_id": "abc"}, net=net, proc=proc)
        assert not row["external_network"] and row["net_namespace"] == "net:[123]"


@pytest.mark.parametrize("fault", [None, "timeout", "nonzero", "cleanup", "output"])
def test_query_allows_initialization_records_failure_and_reaps(
    supervisor, tmp_path, monkeypatch, fault
):
    clock = [0.0]
    monkeypatch.setattr(
        supervisor.time, "sleep", lambda delta: clock.__setitem__(0, clock[0] + delta)
    )
    starts, ticks, rows = [], [], []

    class Query:
        returncode = 1 if fault == "nonzero" else 0

        def poll(self):
            return None if fault == "timeout" or clock[0] < 2.1 else self.returncode

    def start(argv, **kw):
        starts.append(argv)
        kw["stdout"].write(b"x" * 65537 if fault == "output" else b"/world/default/stats\n")
        kw["stderr"].write(b"query diagnostics")
        return Query()

    monkeypatch.setattr(supervisor.subprocess, "Popen", start)
    monkeypatch.setattr(supervisor, "reap", lambda *a, **k: [{"clean": fault != "cleanup"}])

    def call():
        return supervisor.graph_query(
            ["/usr/bin/gz", "topic", "-l"],
            tmp_path,
            0,
            30,
            lambda: ticks.append(clock[0]),
            rows,
            clock=lambda: clock[0],
        )

    if fault in ("timeout", "cleanup", "output"):
        with pytest.raises((RuntimeError, TimeoutError)):
            call()
    else:
        assert call()["status"] == ("NONZERO" if fault == "nonzero" else "OK")
        assert clock[0] >= 2.1
    assert len(starts) == 1 and ticks
    assert rows[0]["stderr"] == "query diagnostics"
    assert rows[0]["clean"] == (fault != "cleanup")


@pytest.mark.parametrize("fault", [None, "no_reply", "wrong_world", "early_exit", "stop"])
def test_ready_requires_stats_and_actual_readonly_world_reply(
    supervisor, tmp_path, monkeypatch, fault
):
    clock, records = [0.0], []
    monkeypatch.setattr(
        supervisor.time, "sleep", lambda delta: clock.__setitem__(0, clock[0] + delta)
    )
    child = SimpleNamespace(poll=lambda: 1 if fault == "early_exit" else None)

    def tick():
        if fault == "stop":
            raise RuntimeError("EXPLICIT_STOP")

    def query(argv, work, index, deadline, tick, rows, **kw):
        clock[0] += 2.5
        topic = argv[1] == "topic"
        stdout = "/world/default/stats\n" if topic else 'data: "default"\n'
        if fault == "wrong_world":
            stdout = stdout.replace("default", "foreign")
        row = dict(argv=argv, status="NONZERO" if fault == "no_reply" else "OK", stdout=stdout)
        rows.append(row)
        return row

    monkeypatch.setattr(supervisor, "graph_query", query)

    def call():
        return supervisor.wait_gazebo(child, tmp_path, 100, tick, records, clock=lambda: clock[0])

    if fault:
        with pytest.raises((RuntimeError, TimeoutError)):
            call()
        if fault == "no_reply":
            assert len(records) == 1  # CLI nonzero is not server-not-ready polling.
    else:
        call()
        assert len(records) == 2
        assert records[1]["argv"][3] == "/gazebo/worlds"
        assert "--req" in records[1]["argv"]
    assert clock[0] <= 30.1


def test_preparation_failure_prevents_any_gazebo_dispatch(supervisor, tmp_path, monkeypatch):
    monkeypatch.setattr(
        supervisor,
        "prepare_fuel",
        lambda _: (_ for _ in ()).throw(PermissionError("FUEL_WRITE_DENIED")),
    )
    monkeypatch.setattr(
        supervisor.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start")
    )
    result = supervisor.run({"timeout_seconds": 150, "cleanup_seconds": 5}, "a" * 64, work=tmp_path)
    assert result["first_failure"]["reason"] == "FUEL_WRITE_DENIED"
    assert result["cleanup"] == []


@pytest.mark.parametrize("missing", [False, True])
def test_required_plugins_need_real_owned_process_mappings(supervisor, tmp_path, missing):
    process = tmp_path / "12"
    process.mkdir()
    fields = ["S", "1", "8"] + ["0"] * 17
    fields[19] = "1234"
    (process / "stat").write_text("12 (gazebo) " + " ".join(fields))
    path = "/opt/aah-runtime/lib/libGstCameraSystem.so"
    (process / "maps").write_text("1000-2000 r-xp 0 00:00 1 " + path + "\n" if not missing else "")
    child = SimpleNamespace(pid=8)
    if missing:
        with pytest.raises(RuntimeError, match="NOT_MAPPED"):
            supervisor.loaded_gazebo_plugins(child, {"libGstCameraSystem.so"}, proc=tmp_path)
    else:
        rows = supervisor.loaded_gazebo_plugins(child, {"libGstCameraSystem.so"}, proc=tmp_path)
        assert rows[0]["loaded"] == [path]
