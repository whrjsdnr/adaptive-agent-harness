"""Explicit ARM child command/ownership guards; QEMU and Agent are never executed."""

import hashlib
import struct
from copy import deepcopy
from types import SimpleNamespace

import pytest

from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.vision_standalone_review import execution_command
from adaptive_agent_harness.runtime.child_measurement import (
    MeasuredChild,
    agent_execution_argv,
    verify_qemu_child_files,
)


def elf(machine):
    raw = bytearray(64)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, machine)
    return bytes(raw)


def binding():
    return QemuPythonBinding(
        base_manifest_digest="sha256:" + "a" * 64,
        image_id="sha256:" + "b" * 64,
        dependency_lock_sha256="c" * 64,
        system_dependency_manifest_sha256="d" * 64,
        emulator_sha256=hashlib.sha256(elf(62)).hexdigest(),
        python_sha256=hashlib.sha256(elf(183)).hexdigest(),
        loader_sha256=hashlib.sha256(elf(183)).hexdigest(),
    ).model_dump(mode="json")


def plan():
    return PortingManager().bind_arm64_child_execution(
        {
            "agent_argv": [
                "/usr/bin/python3",
                "-B",
                "/opt/agent/src/main.py",
                "--video",
                "/work/input.avi",
            ]
        },
        binding(),
    )["plan"]


def test_manager_preserves_original_arguments_and_explicit_emulator_is_not_authority():
    original = {"agent_argv": ["/usr/bin/python3", "-B", "/opt/agent/src/main.py"]}
    prior = deepcopy(original)
    bound = PortingManager().bind_arm64_child_execution(original, binding())
    assert original == prior
    assert bound["argv"] == [
        "/opt/aah/emulator/qemu-aarch64-static",
        "-L",
        "/",
        "/usr/local/bin/python3.12",
        *original["agent_argv"][1:],
    ]
    assert not bound["execution_authority"] and not bound["runtime_verified"]


@pytest.mark.parametrize("attack", ["hash", "architecture", "python"])
def test_changed_child_binding_cannot_fall_back_to_foreign_exec(attack):
    p = plan()
    if attack == "hash":
        p["qemu_runtime_sha256"] = "0" * 64
    elif attack == "architecture":
        p["target_architecture"] = "x86_64"
    else:
        p["agent_argv"][0] = "/usr/bin/python3"
    with pytest.raises(ValueError, match="CONTRACT_CHANGED"):
        agent_execution_argv(p)
    with pytest.raises(ValueError, match="BINDING_REQUIRED"):
        agent_execution_argv({"agent_argv": ["python"], "target_architecture": "aarch64"})


@pytest.mark.parametrize("attack", ["bytes", "machine", "mode", "uid"])
def test_file_guards_fail_before_popen(monkeypatch, attack):
    import adaptive_agent_harness.harness._utils as paths

    p = plan()
    monkeypatch.setenv("LD_LIBRARY_PATH", p["qemu_runtime"]["system_library_path"])
    monkeypatch.setattr("os.geteuid", lambda: 0 if attack == "uid" else 65532)
    monkeypatch.setattr("os.getegid", lambda: 65532)

    def read(root, name, *args, **kwargs):
        raw = elf(62 if name == "qemu-aarch64-static" else 183)
        if attack == "bytes":
            raw += b"changed"
        if attack == "machine":
            raw = elf(62)
        return raw, 0o777 if attack == "mode" else 0o555

    monkeypatch.setattr(paths, "read_regular", read)
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: pytest.fail("must not launch"))
    with pytest.raises(ValueError):
        MeasuredChild.from_agent_plan(p, start_new_session=True)


def test_child_uses_existing_measured_process_and_own_group(monkeypatch):
    import adaptive_agent_harness.harness._utils as paths

    p = plan()
    monkeypatch.setenv("LD_LIBRARY_PATH", p["qemu_runtime"]["system_library_path"])
    monkeypatch.setattr("os.geteuid", lambda: 65532)
    monkeypatch.setattr("os.getegid", lambda: 65532)
    monkeypatch.setattr(
        paths,
        "read_regular",
        lambda root, name, *a, **k: (elf(62 if name == "qemu-aarch64-static" else 183), 0o555),
    )
    verify_qemu_child_files(p)
    observed = []

    def popen(argv, **kwargs):
        observed.append((argv, kwargs))
        return SimpleNamespace(pid=12345, args=argv, returncode=None)

    monkeypatch.setattr("subprocess.Popen", popen)
    child = MeasuredChild.from_agent_plan(p, cwd="/work", start_new_session=True)
    assert child.pid == 12345 and observed[0][0] == agent_execution_argv(p)
    assert observed[0][1]["start_new_session"] is True
    with pytest.raises(ValueError, match="PROCESS_GROUP_REQUIRED"):
        MeasuredChild.from_agent_plan(p)
    assert len(observed) == 1


def test_parent_and_child_use_same_explicit_layout_and_container_limits():
    p = plan()
    scope = {
        "session_id": "fixture",
        "mounts": {"/staged/qemu": p["qemu_runtime"]["emulator"]},
        "image_id": p["qemu_runtime"]["image_id"],
        "qemu_runtime": p["qemu_runtime"],
        "qemu_runtime_sha256": content_hash(p["qemu_runtime"]),
    }
    argv = execution_command(scope, "probe")
    assert argv[argv.index("--entrypoint") + 1] == p["qemu_runtime"]["emulator"]
    assert ["-L", "/", p["qemu_runtime"]["python"]] == argv[argv.index(scope["image_id"]) + 1 :][:3]
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--pids-limit") + 1] == "128"
    assert "noexec" in argv[argv.index("--tmpfs") + 1]
    assert "readonly" in argv[argv.index("--mount") + 1]
    scope["qemu_runtime_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="QEMU_SCOPE_CHANGED"):
        execution_command(scope, "probe")


def test_arm_loader_uses_in_process_dlopen_without_foreign_ldd(monkeypatch, tmp_path):
    from scripts import vision_standalone_guest as guest

    native = tmp_path / "native.so"
    native.write_bytes(elf(183))
    monkeypatch.setattr("platform.machine", lambda: "aarch64")
    monkeypatch.setattr("ctypes.CDLL", lambda *a, **k: SimpleNamespace(_handle=1))
    monkeypatch.setattr(
        guest.subprocess, "run", lambda *a, **k: pytest.fail("foreign exec forbidden")
    )
    assert guest.native_loader([str(native)])[0]["dlopen"]["mapped"]


def test_arm_content_environment_changes_with_mount_and_native_manifest():
    from adaptive_agent_harness.porting.vision_standalone_review import arm64_environment_sha256

    scope = {"qemu_runtime": binding(), "mounts": {"/new/arm64": "/opt/vision-runtime"}}
    review = {
        "runtime_manifest": {"pydantic/networks.py": {"sha256": "1" * 64}},
        "support_manifest": {},
    }
    initial = arm64_environment_sha256(scope, review)
    review["runtime_manifest"]["pydantic/networks.py"]["sha256"] = "2" * 64
    assert arm64_environment_sha256(scope, review) != initial
    scope["mounts"]["/new/arm64"] = "/different"
    assert arm64_environment_sha256(scope, review) != initial


@pytest.mark.parametrize(
    "attack", ["writable", "noexec", "root_rw", "work_exec", "work_suid", "work_dev", "valid"]
)
def test_guest_arm_mount_boundary_cannot_be_inferred_from_argv(monkeypatch, attack):
    from scripts import vision_standalone_guest as guest

    p = plan()
    p["mount_helper_sha256"] = "a" * 64

    def mount_record(raw, target):
        flags = {"ro"}
        if target == "/work":
            flags = {"rw", "noexec", "nosuid", "nodev"}
            if attack in {"work_exec", "work_suid", "work_dev"}:
                flags.remove(
                    {"work_exec": "noexec", "work_suid": "nosuid", "work_dev": "nodev"}[attack]
                )
        if target == p["qemu_runtime"]["emulator"]:
            flags = (
                {"rw"}
                if attack == "writable"
                else {"ro", "noexec"}
                if attack == "noexec"
                else {"ro"}
            )
        if target == "/" and attack == "root_rw":
            flags = {"rw"}
        return {"flags": flags, "mount_options": ",".join(flags)}

    monkeypatch.setattr(guest, "load_helper", lambda *a: SimpleNamespace(mount_record=mount_record))
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.child_measurement.verify_qemu_child_files", lambda p: None
    )
    monkeypatch.setattr("os.getuid", lambda: 65532)
    monkeypatch.setattr("os.getgid", lambda: 65532)
    monkeypatch.setattr("platform.machine", lambda: "aarch64")
    monkeypatch.setattr(guest.sys, "version_info", (3, 12, 15))
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    if attack == "valid":
        assert guest.mounts(p)["python"] == [3, 12, 15]
    else:
        with pytest.raises(ValueError, match="MOUNT"):
            guest.mounts(p)


def test_arm_controller_is_explicit_context_and_preserves_native_policy(monkeypatch, tmp_path):
    import runpy

    from adaptive_agent_harness.runtime.vision_standalone import (
        Arm64VisionStandaloneSessionPolicy,
        VisionStandaloneSessionPolicy,
    )

    monkeypatch.delenv("AAH_CAMERA_REVIEW_PATH", raising=False)
    monkeypatch.delenv("AAH_EDGE_REVIEW_PATH", raising=False)
    monkeypatch.setenv("AAH_ARM64_REVIEW_PATH", str(tmp_path / "UNUSED"))
    monkeypatch.setenv("AAH_ARM64_REVIEW_SHA256", "a" * 64)
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: pytest.fail("import must not dispatch"))
    context = runpy.run_path(
        "scripts/run_vision_integrated_review.py", run_name="offline_context_fixture"
    )
    assert (
        context["ARM64"]
        and context["VisionStandaloneSessionPolicy"] is Arm64VisionStandaloneSessionPolicy
    )
    assert (
        VisionStandaloneSessionPolicy.model_fields["image_id"].default
        != Arm64VisionStandaloneSessionPolicy.model_fields["image_id"].default
    )
    monkeypatch.setenv("AAH_EDGE_REVIEW_PATH", "/conflict")
    with pytest.raises(ValueError, match="MULTIPLE_EXECUTION"):
        runpy.run_path(
            "scripts/run_vision_integrated_review.py", run_name="offline_context_fixture"
        )


def test_signal_forwarding_targets_only_unreaped_owned_group(monkeypatch):
    import signal

    child = MeasuredChild.__new__(MeasuredChild)
    child.pid, child.owns_group = 12345, True
    child._process = SimpleNamespace(returncode=None)
    monkeypatch.setattr(child, "poll", lambda: child.returncode)
    sent = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: sent.append((pid, sig)))
    assert child.signal_group(signal.SIGTERM)
    assert sent == [(12345, signal.SIGTERM)]
    child._process.returncode = 0
    assert not child.signal_group(signal.SIGTERM) and len(sent) == 1
    with pytest.raises(ValueError, match="TERMINATION_SIGNAL"):
        child.signal_group(0)
    child.owns_group = False
    with pytest.raises(ValueError, match="OWNED_PROCESS_GROUP"):
        child.signal_group(signal.SIGTERM)
