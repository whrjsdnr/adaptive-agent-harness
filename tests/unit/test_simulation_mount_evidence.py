"""Replay the saved Engine tmpfs omission, without Docker or policy relaxation."""

import copy
import json
from pathlib import Path

import pytest
from tests.unit.test_edge_porting import inspection
from tests.unit.test_px4_local_runtime_image import local_case as local_case
from tests.unit.test_px4_simulation import simulation_case as simulation_case

from adaptive_agent_harness.runtime.docker import CommandResult, DockerCLI, RuntimeFailure
from adaptive_agent_harness.runtime.px4_simulation import (
    PX4SimulationDockerCLI,
    simulation_mount_probe_arguments,
    validate_simulation_work_mount,
)


def proof():
    return {
        "mounts": [
            "123 12 0:9 / /work rw,nosuid,nodev,noexec,relatime - tmpfs tmpfs rw,size=65536k,mode=700,uid=65532,gid=65532"
        ],
        "uid": 65532,
        "gid": 65532,
        "mode": 0o700,
        "mount_namespace": "mnt:[12345]",
        "effective_uid": 65532,
    }


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "missing",
        "double",
        "filesystem",
        "size",
        "exec",
        "uid",
        "mode",
        "namespace",
        "readonly",
        "truncated",
    ],
)
def test_real_mount_evidence_required(simulation_case, fault):
    spec = simulation_case[0].specification
    row = proof()
    if fault == "missing":
        row["mounts"] = []
    if fault == "double":
        row["mounts"] *= 2
    if fault == "filesystem":
        row["mounts"][0] = row["mounts"][0].replace("- tmpfs tmpfs", "- ext4 /dev/sda")
    if fault == "size":
        row["mounts"][0] = row["mounts"][0].replace("65536k", "65535k")
    if fault == "exec":
        row["mounts"][0] = row["mounts"][0].replace(",noexec", "")
    if fault == "readonly":
        row["mounts"][0] = row["mounts"][0].replace("/work rw,", "/work ro,")
    if fault == "uid":
        row["uid"] = 0
    if fault == "mode":
        row["mode"] = 0o777
    if fault == "namespace":
        row["mount_namespace"] = "unknown"
    if fault == "truncated":
        row["mounts"] = ["123 /work"]
    if fault:
        with pytest.raises(ValueError):
            validate_simulation_work_mount(row, spec)
    else:
        assert validate_simulation_work_mount(row, spec) == {
            "Type": "tmpfs",
            "Destination": "/work",
            "RW": True,
        }


def container_data(scope, runtime):
    data = inspection(scope.specification)
    data.update(
        Id="a" * 64,
        Image=scope.profile.local_runtime.image_id,
        State={
            "Running": True,
            "Status": "running",
            "Pid": 42,
            "StartedAt": "2026-10-22T00:00:00Z",
        },
    )
    data["Config"]["Labels"] = {
        "org.adaptive-harness.run": runtime.name,
        "org.adaptive-harness.simulation-session": str(scope.session_id),
    }
    data["HostConfig"].update(IpcMode="private", CgroupnsMode="private", Init=True)
    data["Mounts"] = [
        {"Type": "bind", "Source": scope.support_root, "Destination": "/opt/harness", "RW": False}
    ]
    return data


@pytest.mark.parametrize(
    "fault", [None, "bad_proof", "probe_error", "truncated", "identity", "memory", "foreign"]
)
def test_engine_mount_omission_uses_owned_kernel_proof_and_keeps_checks(
    simulation_case, monkeypatch, fault
):
    scope = simulation_case[0]
    runtime = PX4SimulationDockerCLI(scope)
    data = container_data(scope, runtime)
    original = copy.deepcopy(data)
    monkeypatch.setattr(runtime, "inspect", lambda _: data)
    calls = []

    def command(args, **kwargs):
        assert args == simulation_mount_probe_arguments(runtime.name)
        calls.append(args)
        if fault == "probe_error":
            raise RuntimeFailure("PROBE_ERROR", "fixture")
        if fault == "identity":
            data["State"]["Pid"] = 43
        row = proof()
        if fault == "bad_proof":
            row["mounts"] = []
        return CommandResult(json.dumps(row).encode(), b"", fault == "truncated")

    monkeypatch.setattr(runtime, "command", command)
    if fault == "memory":
        data["HostConfig"]["Memory"] *= 2
    if fault == "foreign":
        data["Config"]["Labels"] = {}
    if fault:
        with pytest.raises((RuntimeFailure, ValueError)):
            runtime.verify_policy(runtime.name, scope.specification)
    else:
        runtime.verify_policy(runtime.name, scope.specification)
        runtime.verify_policy(runtime.name, scope.specification)
        assert len(calls) == 1
        assert data == original  # Never rewrite the actual inspect evidence.
        assert runtime.work_mount_attestation["proof"] == proof()
        data["State"]["Pid"] = 43
        with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
            runtime.verify_policy(runtime.name, scope.specification)


def test_generic_managed_verifier_still_rejects_missing_running_mount(simulation_case):
    scope = simulation_case[0]
    runtime = PX4SimulationDockerCLI(scope)
    data = container_data(scope, runtime)
    data["Mounts"] = []
    from types import SimpleNamespace

    with pytest.raises(RuntimeFailure, match="POLICY_MISMATCH"):
        DockerCLI.verify_policy(
            SimpleNamespace(inspect=lambda _: data), "offline", scope.specification
        )


def test_probe_cannot_execute_arbitrary_commands_or_foreign_container(simulation_case):
    runtime = PX4SimulationDockerCLI(simulation_case[0])
    for argv in (
        ["exec", "foreign", "sh"],
        ["exec", runtime.name, "/usr/bin/python3", "-c", "pass"],
    ):
        with pytest.raises(ValueError, match="READONLY_PROBE_ONLY"):
            runtime.command(argv, cwd=Path("/"))


def test_fixed_kernel_probe_is_single_use_and_checks_ownership(simulation_case, monkeypatch):
    scope = simulation_case[0]
    runtime = PX4SimulationDockerCLI(scope)
    data = container_data(scope, runtime)
    monkeypatch.setattr(runtime, "inspect", lambda _: data)
    calls = []

    def backend(self, args, **kw):
        calls.append(args)
        return CommandResult(json.dumps(proof()).encode(), b"", False)

    monkeypatch.setattr(DockerCLI, "command", backend)
    args = simulation_mount_probe_arguments(runtime.name)
    runtime.command(args, cwd=Path("/"))
    with pytest.raises(ValueError, match="ALREADY_USED"):
        runtime.command(args, cwd=Path("/"))
    data["Config"]["Labels"] = {}
    with pytest.raises(RuntimeFailure, match="OWNERSHIP_UNKNOWN"):
        runtime.command(args, cwd=Path("/"))
    assert len(calls) == 1
