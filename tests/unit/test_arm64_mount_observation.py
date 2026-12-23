from copy import deepcopy

import pytest
from tests.unit.test_qemu_child_execution import binding

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.vision_standalone_review import (
    execution_command,
    verify_created_runtime,
)


def context():
    qemu = binding()
    scope = {
        "qemu_runtime": qemu,
        "qemu_runtime_sha256": content_hash(qemu),
        "image_id": qemu["image_id"],
        "session_id": "fixture-only",
        "mounts": {"/source/emulator": qemu["emulator"], "/source/native": "/opt/vision-runtime"},
        "guest_plan": "/opt/vision-support/plan.json",
    }
    # execution_command also binds the same ABI entrypoint and tmpfs contract.
    scope["probe_command"] = ["-B", "/opt/vision-support/guest.py"]
    scope["agent_command"] = scope["probe_command"]
    argv = execution_command(scope, "probe")
    tmpfs = dict(argv[i + 1].split(":", 1) for i, a in enumerate(argv) if a == "--tmpfs")
    observed = {
        "HostConfig": {
            "NanoCpus": 2000000000,
            "Memory": 3221225472,
            "MemorySwap": 3221225472,
            "PidsLimit": 128,
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Tmpfs": tmpfs,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges:true"],
        },
        "Config": {"User": "65532:65532", "Entrypoint": [qemu["emulator"]]},
        "Image": qemu["image_id"],
        "Mounts": [
            {"Type": "bind", "Source": s, "Destination": d, "RW": False}
            for s, d in scope["mounts"].items()
        ],
    }
    return scope, observed


def test_observed_configuration_never_claims_guest_kernel_mount_success():
    scope, observed = context()
    saved = deepcopy(observed)
    result = verify_created_runtime(observed, scope, entrypoint=scope["qemu_runtime"]["emulator"])
    assert observed == saved and result["host_inspect_verified"]
    assert result["guest_mount_verified"] is False


@pytest.mark.parametrize(
    "attack",
    [
        "ram",
        "swap",
        "pid",
        "net",
        "rw_root",
        "uid",
        "rw_native",
        "duplicate",
        "tmpfs",
        "caps",
        "nnp",
        "image",
    ],
)
def test_observed_isolation_mismatch_blocks(attack):
    scope, x = context()
    h = x["HostConfig"]
    if attack == "ram":
        h["Memory"] = 4 * 1024**3
    if attack == "swap":
        h["MemorySwap"] += 1
    if attack == "pid":
        h["PidsLimit"] = 129
    if attack == "net":
        h["NetworkMode"] = "bridge"
    if attack == "rw_root":
        h["ReadonlyRootfs"] = False
    if attack == "uid":
        x["Config"]["User"] = "0:0"
    if attack == "rw_native":
        x["Mounts"][1]["RW"] = True
    if attack == "duplicate":
        x["Mounts"].append(x["Mounts"][0])
    if attack == "tmpfs":
        h["Tmpfs"]["/work"] = h["Tmpfs"]["/work"].replace("noexec,", "")
    if attack == "caps":
        h["CapAdd"] = ["SYS_ADMIN"]
    if attack == "nnp":
        h["SecurityOpt"] = []
    if attack == "image":
        x["Image"] = "sha256:" + "f" * 64
    with pytest.raises(ValueError):
        verify_created_runtime(x, scope, entrypoint=scope["qemu_runtime"]["emulator"])
