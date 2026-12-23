"""Offline Docker policy translation and Edge review, never a live runtime test."""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessSpecification,
    ContainerPlacement,
)
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.porting.edge import edge_review, edge_targets, progress
from adaptive_agent_harness.runtime.docker import DockerCLI, RuntimeFailure


@pytest.fixture
def placed(container_inputs):
    agent, target, host, report, request = container_inputs
    request = type(request).model_validate(
        {
            **request.model_dump(),
            "working_directory": known("/work", "explicit fixture"),
            "placement": ContainerPlacement(cpu_affinity=(0, 1), scratch_bytes=8 * 1024**2),
            "security": {
                **request.security.model_dump(),
                "read_only_rootfs_compatible": known(True, "fixture declaration"),
            },
        }
    )
    return HarnessSpecificationGenerator().generate(agent, target, host, report, request)


def inspection(spec):
    return {
        "HostConfig": {
            "NanoCpus": round(spec.resource_limits.cpu_cores * 1e9),
            "Memory": spec.resource_limits.ram_bytes,
            "MemorySwap": spec.resource_limits.ram_bytes,
            "PidsLimit": spec.security.pids_limit,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "LogConfig": {"Type": "none"},
            "CpusetCpus": "0,1",
            "Tmpfs": spec.placement.tmpfs_options(spec.security.user_id, spec.security.group_id),
        },
        "Config": {
            "User": f"{spec.security.user_id}:{spec.security.group_id}",
            "WorkingDir": "/work",
            "Entrypoint": [spec.argv[0]],
            "Cmd": list(spec.argv[1:]),
        },
        "Mounts": [{"Type": "tmpfs", "Destination": "/work", "RW": True}],
    }


def test_placement_roundtrip_and_inspect(placed, monkeypatch):
    assert ContainerHarnessSpecification.model_validate_json(placed.model_dump_json()) == placed
    adapter = DockerCLI()
    args = adapter.create_arguments("aah-test", "sha256:" + "a" * 64, placed, {})
    assert args[args.index("--cpuset-cpus") + 1] == "0,1"
    assert args[args.index("--tmpfs") + 1].startswith("/work:rw,noexec,nosuid,nodev,size=")
    assert "--read-only" in args and "--mount" not in args
    monkeypatch.setattr(adapter, "inspect", lambda name: inspection(placed))
    adapter.verify_policy("aah-test", placed)


@pytest.mark.parametrize("mutation", ["quota", "affinity", "tmpfs", "bind", "network"])
def test_inspection_rejects_policy_tamper(placed, monkeypatch, mutation):
    data = inspection(placed)
    if mutation == "quota":
        data["HostConfig"]["Memory"] *= 2
    if mutation == "affinity":
        data["HostConfig"]["CpusetCpus"] = "0-3"
    if mutation == "tmpfs":
        data["HostConfig"]["Tmpfs"]["/work"] = "rw,size=999999999"
    if mutation == "bind":
        data["Mounts"][0]["Type"] = "bind"
    if mutation == "network":
        data["HostConfig"]["NetworkMode"] = "host"
    adapter = DockerCLI()
    monkeypatch.setattr(adapter, "inspect", lambda name: data)
    with pytest.raises(RuntimeFailure, match="POLICY_MISMATCH"):
        adapter.verify_policy("aah-test", placed)


@pytest.mark.parametrize(
    "changes",
    [
        {"cpu_affinity": [1, 1]},
        {"cpu_affinity": [2, 1]},
        {"cpu_affinity": [True]},
        {"scratch_bytes": 2**30},
    ],
)
def test_invalid_placement(changes):
    with pytest.raises(ValidationError):
        ContainerPlacement(**changes)


def test_scratch_cannot_bypass_readonly_or_budget(placed):
    for changes in (
        {"working_directory": known("/opt/agent", "test")},
        {"resource_limits": {"cpu_cores": 2, "ram_bytes": 16 * 1024**2}},
        {
            "security": {
                **placed.security.model_dump(),
                "read_only_rootfs_compatible": known(False, "test"),
            }
        },
    ):
        with pytest.raises(ValidationError):
            ContainerHarnessSpecification.model_validate({**placed.model_dump(), **changes})


def test_builder_renders_placement_without_mutating_agent(container_inputs, placed):
    agent, target, host, _, _ = container_inputs
    files, manifest = ContainerHarnessBuilder().render(placed, agent, target, host)
    service = json.loads(files["compose.yaml"][0])["services"]["agent"]
    assert service["cpuset"] == "0,1" and service["read_only"] is True
    assert service["tmpfs"][0].startswith("/work:rw,noexec,nosuid,nodev,")
    assert not manifest.execution_verified and not manifest.image_built


def test_legacy_serialization_omits_new_fields(container_inputs):
    agent, target, host, report, request = container_inputs
    spec = HarnessSpecificationGenerator().generate(agent, target, host, report, request)
    assert "placement" not in spec.model_dump(mode="json")
    args = DockerCLI().create_arguments("aah-test", "image", spec, {})
    assert "--tmpfs" not in args and "--cpuset-cpus" not in args


def test_edge_review_is_not_execution_authority(placed):
    # Unknown image/config/platform stay blocked; no manufactured target evidence.
    result = edge_review(placed, image_inspect={}, daemon_info={}, buildkit_available=False)
    assert result["status"] == "BLOCKED_NOT_EXECUTABLE"
    assert "BUILDKIT_UNAVAILABLE" in result["blockers"]
    assert result["create_argv_template"] is None
    assert "NOT_EXECUTED" in progress(result)
    assert all(
        not row["runtime_verified"] and row["image_digest"] is None for row in edge_targets()
    )


@pytest.mark.parametrize(
    "key,value,code",
    [
        ("Architecture", "arm64", "IMAGE_ARCHITECTURE_MISMATCH"),
        ("RepoDigests", [], "LOCAL_IMAGE_DIGEST_UNVERIFIED"),
        ("Config", {"OnBuild": ["RUN unsafe"]}, "INHERITED_EXECUTION_OR_VOLUMES_FORBIDDEN"),
    ],
)
def test_edge_image_mismatch(placed, key, value, code):
    image = {
        "Os": "linux",
        "Architecture": "amd64",
        "RepoDigests": [placed.image.reference],
        "Config": {},
    }
    image[key] = deepcopy(value)
    result = edge_review(
        placed,
        image_inspect=image,
        daemon_info={"OSType": "linux", "CgroupVersion": "2", "NCPU": 4, "MemTotal": 4 * 2**30},
        buildkit_available=True,
    )
    assert code in result["blockers"]


def test_missing_tmpfs_mount_blocks(placed, monkeypatch):
    data = inspection(placed)
    data["Mounts"] = []
    adapter = DockerCLI()
    monkeypatch.setattr(adapter, "inspect", lambda name: data)
    with pytest.raises(RuntimeFailure, match="POLICY_MISMATCH"):
        adapter.verify_policy("aah-test", placed)


def test_offline_cli_and_manager_reuse(placed, tmp_path, capsys):
    from adaptive_agent_harness.cli import main
    from adaptive_agent_harness.porting.manager import PortingManager

    paths = []
    for name, value in (("spec", placed.model_dump(mode="json")), ("image", {}), ("daemon", {})):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        paths.append(str(path))
    assert (
        main(
            [
                "porting",
                "inspect",
                "--specification",
                paths[0],
                "--image-evidence",
                paths[1],
                "--daemon-evidence",
                paths[2],
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "BLOCKED_NOT_EXECUTABLE"
    result = PortingManager().review_edge_porting(
        placed, image_inspect={}, daemon_info={}, buildkit_available=False
    )
    assert not result["execution_verified"]


def test_offline_cli_symlink_rejected(tmp_path, capsys):
    from adaptive_agent_harness.cli import main

    actual = tmp_path / "actual"
    actual.write_text("{}")
    link = tmp_path / "link"
    link.symlink_to(actual)
    assert (
        main(
            [
                "porting",
                "inspect",
                "--specification",
                str(link),
                "--image-evidence",
                str(actual),
                "--daemon-evidence",
                str(actual),
            ]
        )
        == 2
    )
    assert "PORTING_REVIEW_INVALID" in capsys.readouterr().out


def test_created_tmpfs_is_configured_before_mount_is_materialized(placed, monkeypatch):
    data = inspection(placed)
    data["Mounts"] = []
    data["State"] = {"Status": "created", "Running": False}
    adapter = DockerCLI()
    monkeypatch.setattr(adapter, "inspect", lambda name: data)
    adapter.verify_policy("aah-test", placed)
    data["State"] = {"Status": "running", "Running": True}
    with pytest.raises(RuntimeFailure, match="POLICY_MISMATCH"):
        adapter.verify_policy("aah-test", placed)
