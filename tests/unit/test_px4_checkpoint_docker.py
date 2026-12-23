"""Exercise real adapter argv/receipt paths with an inert command boundary."""

import hashlib
import json
import time
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.px4_build_checkpoint import PX4BuildBindings
from adaptive_agent_harness.runtime.px4_checkpoint_docker import PX4CheckpointDocker


def test_structured_compile_guard_runs_before_create(docker_case, tmp_path):
    from adaptive_agent_harness.contracts.px4_compile import PX4CompilePaths, PX4SourceMount

    backend, *_ = docker_case
    backend.output = tmp_path / "artifacts"
    backend.output.mkdir()
    for name in ("source", "prepared", "execution"):
        (tmp_path / name).mkdir()
    paths = PX4CompilePaths(
        run_id=backend.bindings.run_id,
        image_id="sha256:" + "a" * 64,
        source_mounts=(
            PX4SourceMount(source=tmp_path / "source", destination="/opt/aah-input/sources/PX4"),
        ),
        artifact_root=backend.output,
        execution_root=tmp_path / "execution",
        prepared_root=tmp_path / "prepared",
        owner_uid=__import__("os").getuid(),
    )
    backend.compile_paths = paths
    backend.argv = {"compile_create": paths.create_argv() + ["--privileged"]}
    calls = []
    backend.command = lambda *args: calls.append(args)
    with pytest.raises(ValueError, match="ARGV_CHANGED"):
        backend._run("compile", paths.image_id, time.monotonic() + 10)
    assert calls == []
    assert backend.owned == []


def test_compile_only_cleanup_proves_absence_after_rejected_create(docker_case):
    backend, _, calls, _ = docker_case
    backend.compile_paths = object()  # This case exercises only the scoped cleanup boundary.
    backend.owned = ["compile"]

    def command(label, argv, deadline):
        calls.append((label, argv, deadline))
        assert label.endswith("cleanup-presence")
        return b""

    backend.command = command
    backend.cleanup(time.monotonic() + 5)
    assert len(calls) == 1
    assert calls[0][1][-3:] == [
        "name=^/" + backend._name("compile") + "$",
        "--format",
        "{{json .}}",
    ]


def test_compile_only_cleanup_does_not_infer_absence_on_daemon_error(docker_case):
    backend, *_ = docker_case
    backend.compile_paths = object()
    backend.owned = ["compile"]

    def denied(*args):
        raise PermissionError("daemon access denied")

    backend.command = denied
    with pytest.raises(RuntimeError, match="daemon access denied"):
        backend.cleanup(time.monotonic() + 5)


@pytest.fixture
def docker_case(tmp_path):
    bindings = PX4BuildBindings(
        run_id=uuid4(),
        base_digest="sha256:" + "1" * 64,
        package_lock_sha256="2" * 64,
        recipe_sha256="3" * 64,
        probe_sha256="4" * 64,
        source_manifest_sha256="5" * 64,
        policy_sha256="6" * 64,
    )
    packages = [
        {"package": f"fixture{i}", "version": "1.0", "architecture": "amd64"} for i in range(646)
    ]
    calls = []
    labels = {}
    controls = {"fail": None, "bad_image": False}
    status = b"installed dpkg state"
    binary = bytearray(20)
    binary[:6] = b"\x7fELF\x02\x01"
    binary[18:20] = (62).to_bytes(2, "little")
    binary = bytes(binary)

    def sha(raw):
        return hashlib.sha256(raw).hexdigest()

    def command(label, argv, deadline):
        kind = label.split("-", 1)[1]
        calls.append((kind, argv, deadline))
        if kind == "base-inspect":
            return json.dumps(
                [
                    {
                        "RepoDigests": ["base@" + bindings.base_digest],
                        "RootFS": {"Layers": ["sha256:" + "7" * 64]},
                    }
                ]
            ).encode()
        if kind.endswith("-start") and controls["fail"]:
            raise RuntimeError(controls["fail"])
        if kind in ("install-inspect", "compile-inspect", "cleanup-inspect"):
            name = argv[-1]
            return json.dumps(
                [
                    {
                        "Name": "/" + name,
                        "Id": "a" * 64,
                        "Config": {
                            "Labels": {"org.adaptive-harness.phase13-build": str(bindings.run_id)}
                        },
                        "State": {
                            "Running": False,
                            "Pid": 0,
                            "ExitCode": 1 if controls["fail"] else 0,
                            "OOMKilled": False,
                        },
                    }
                ]
            ).encode()
        if kind.endswith("-evidence"):
            directory = __import__("pathlib").Path(argv[-1])
            directory.mkdir(parents=True)
            phase = "install" if kind.startswith("install") else "compile"
            if phase == "install":
                receipt = {
                    "status": "INSTALL_ENVIRONMENT_READY_PENDING_HOST_VALIDATION",
                    "installed_status_sha256": sha(status),
                    "package_lock_sha256": bindings.package_lock_sha256,
                    "installed_packages": {
                        row["package"]: ["1.0", "amd64", "ii "] for row in packages
                    },
                }
                stages = ["OFFLINE_IMAGE_DEPENDENCY_INSTALL", "DPKG_AUDIT", "APT_DEPENDENCY_CHECK"]
            else:
                receipt = {
                    "status": "BUILD_COMPLETED_PENDING_HOST_VALIDATION",
                    "px4_binary_path": "/opt/aah-build/px4_sitl_default/bin/px4",
                    "px4_binary_bytes": len(binary),
                    "px4_binary_sha256": sha(binary),
                }
                stages = [
                    "CPPZMQ_TARGET_CONFIGURE",
                    "CPPZMQ_COMPILE_LINK",
                    "CPPZMQ_SHARED_LIBRARY_CHECK",
                    "CMAKE_CONFIGURE",
                    "PX4_AND_GAZEBO_PLUGIN_BUILD",
                    "PX4_SHARED_LIBRARY_CHECK",
                ]
            (directory / "build-receipt.json").write_text(json.dumps(receipt))
            (directory / "after-dpkg-status").write_bytes(status)
            files = {p.name: {"sha256": sha(p.read_bytes())} for p in directory.iterdir()}
            (directory / "guest-receipt.json").write_text(
                json.dumps(
                    {
                        "files": files,
                        "evidence_errors": [],
                        "stages": [{"stage": s, "returncode": 0} for s in stages],
                    }
                )
            )
        if kind == "image-tag-preflight":
            return b""
        if kind == "image-capture":
            for i, part in enumerate(argv):
                if part == "--change":
                    key, value = argv[i + 1].removeprefix("LABEL ").split("=", 1)
                    labels[key] = value
        if kind == "image-inspect":
            result = {
                "Id": "sha256:" + "8" * 64,
                "Config": {"Labels": dict(labels)},
                "RootFS": {"Layers": ["sha256:" + "7" * 64, "sha256:" + "9" * 64]},
                "RepoTags": [argv[-1]],
            }
            if controls["bad_image"]:
                result["Config"]["Labels"]["org.adaptive-harness.install.lock"] = "0" * 64
            return json.dumps([result]).encode()
        if kind == "binary-export":
            __import__("pathlib").Path(argv[-1]).write_bytes(binary)
        return b""

    adapter = PX4CheckpointDocker(
        bindings=bindings,
        base_image="base@" + bindings.base_digest,
        output=tmp_path,
        argv={
            "install_create": ["docker", "create", "install-fixture"],
            "compile_create": ["docker", "create", "@INSTALL_IMAGE_ID@"],
        },
        package_lock=packages,
        command=command,
        audit=lambda row: None,
        evidence_deadline=time.monotonic() + 1795,
    )
    return adapter, bindings, calls, controls


def test_install_capture_and_compile_use_immutable_image(docker_case):
    adapter, bindings, calls, _ = docker_case
    installed = adapter.install(bindings, 999999)
    image = adapter.retain_image(bindings, installed, 999999)
    built = adapter.compile(image, 999999)
    assert built.image_id == image.image_id
    create = next(argv for kind, argv, deadline in calls if kind == "compile-create")
    assert image.image_id in create and "@INSTALL_IMAGE_ID@" not in create
    assert (
        json.loads((adapter.output / "checkpoint-binding.json").read_text())["image_id"]
        == image.image_id
    )
    assert image.registry_manifest_digest is None
    assert image.qualification == "INSTALLATION_ONLY"
    adapter.cleanup(time.monotonic() + 5)
    removed = [argv[-1] for kind, argv, deadline in calls if kind == "cleanup-remove"]
    assert set(removed) == {adapter._name("install"), adapter._name("compile")}


def test_failed_install_exports_evidence_without_retaining(docker_case):
    adapter, bindings, calls, controls = docker_case
    controls["fail"] = "APT_EXIT100"
    with pytest.raises(RuntimeError, match="APT_EXIT100"):
        adapter.install(bindings, 999999)
    assert (adapter.output / "install/evidence/guest-receipt.json").exists()
    assert not any(kind == "image-capture" for kind, argv, deadline in calls)
    adapter.cleanup(time.monotonic() + 5)


def test_failed_probe_keeps_installed_image_and_avoids_second_apt(docker_case):
    adapter, bindings, calls, controls = docker_case
    installed = adapter.install(bindings, 999999)
    image = adapter.retain_image(bindings, installed, 999999)
    controls["fail"] = "PROBE_EXIT1"
    with pytest.raises(RuntimeError, match="PROBE_EXIT1"):
        adapter.compile(image, 999999)
    assert adapter.retained_image == image.image_id
    assert len([kind for kind, argv, deadline in calls if kind == "install-start"]) == 1
    assert (adapter.output / "compile/evidence/guest-receipt.json").exists()
    adapter.cleanup(time.monotonic() + 5)


def test_image_provenance_change_blocked(docker_case):
    adapter, bindings, _, controls = docker_case
    installed = adapter.install(bindings, 999999)
    controls["bad_image"] = True
    with pytest.raises(ValueError, match="PROVENANCE"):
        adapter.retain_image(bindings, installed, 999999)
    assert adapter.retained_image is None


def retention_case(docker_case, *, capture_fails=True, preserve=True):
    from adaptive_agent_harness.contracts.px4_build_checkpoint import PX4RetentionPolicy

    adapter, bindings, calls, controls = docker_case
    policy = PX4RetentionPolicy(retain_stopped_install_on_capture_failure=preserve)
    adapter.bindings = bindings.model_copy(update={"policy_sha256": policy.sha256})
    adapter.retention_policy = policy
    ticks = [100.0]
    adapter.clock = lambda: ticks[0]
    original = adapter.command

    def command(label, argv, deadline):
        kind = label.split("-", 1)[1]
        if kind == "image-size-inspect":
            return json.dumps(
                [{"Id": "a" * 64, "SizeRw": 1818000000, "SizeRootFs": 4000000000}]
            ).encode()
        if kind == "image-capture" and capture_fails:
            calls.append((kind, argv, deadline))
            ticks[0] += policy.budget.image_export_seconds
            raise TimeoutError("IMAGE_EXPORT_DEADLINE")
        return original(label, argv, deadline)

    adapter.command = command
    return adapter, policy, calls, ticks


def test_export_timeout_preserves_verified_stopped_installation(docker_case):
    adapter, policy, calls, ticks = retention_case(docker_case)
    events = []
    adapter.audit = events.append
    installed = adapter.install(adapter.bindings, 10000)
    with pytest.raises(TimeoutError, match="IMAGE_EXPORT_DEADLINE"):
        adapter.retain_image(adapter.bindings, installed, 10000)
    adapter.cleanup(time.monotonic() + 5)
    adapter.cleanup(time.monotonic() + 5)
    checkpoint = adapter.stopped_checkpoint
    assert adapter.retained_image is None
    assert checkpoint.verified_image is False and checkpoint.execution_authority is False
    assert checkpoint.size_rw_bytes == 1818000000
    assert checkpoint.installation_receipt_sha256 == installed.receipt_sha256
    assert checkpoint.policy_sha256 == policy.sha256
    assert not any(k == "cleanup-remove" for k, _, _ in calls)
    capture = [c for c in calls if c[0] == "image-capture"]
    assert len(capture) == 1 and capture[0][2] == 460.0
    timing = next(
        e for e in events if e["kind"] == "COMMAND_TIMING" and e["label"] == "image-capture"
    )
    assert timing["elapsed_seconds"] == 360
    assert (adapter.output / "stopped-install-checkpoint.json").stat().st_mode & 0o777 == 0o600


def test_no_retention_without_explicit_new_policy(docker_case):
    adapter, _, calls, _ = retention_case(docker_case, preserve=False)
    installed = adapter.install(adapter.bindings, 10000)
    with pytest.raises(TimeoutError):
        adapter.retain_image(adapter.bindings, installed, 10000)
    adapter.cleanup(time.monotonic() + 5)
    assert adapter.stopped_checkpoint is None
    assert any(k == "cleanup-remove" for k, _, _ in calls)


def test_stopped_checkpoint_write_failure_remains_blocked(docker_case, monkeypatch):
    from pathlib import Path

    adapter, _, _, _ = retention_case(docker_case)
    installed = adapter.install(adapter.bindings, 10000)
    with pytest.raises(TimeoutError):
        adapter.retain_image(adapter.bindings, installed, 10000)
    original = Path.open

    def open_path(path, *args, **kwargs):
        if path.name == "stopped-install-checkpoint.json":
            raise OSError("RECEIPT_STORAGE_FULL")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="RECEIPT_STORAGE_FULL"):
            adapter.cleanup(time.monotonic() + 5)
        assert adapter.stopped_checkpoint is None


def test_duplicate_cleanup_detects_checkpoint_tampering(docker_case):
    adapter, _, _, _ = retention_case(docker_case)
    installed = adapter.install(adapter.bindings, 10000)
    with pytest.raises(TimeoutError):
        adapter.retain_image(adapter.bindings, installed, 10000)
    adapter.cleanup(time.monotonic() + 5)
    path = adapter.output / "stopped-install-checkpoint.json"
    d = json.loads(path.read_text())
    d["container_id"] = "b" * 64
    path.write_text(json.dumps(d))
    with pytest.raises(RuntimeError, match="PX4_STOPPED_CHECKPOINT_CHANGED"):
        adapter.cleanup(time.monotonic() + 5)


def test_failed_installation_can_never_be_retained(docker_case):
    adapter, _, calls, _ = retention_case(docker_case)
    docker_case[3]["fail"] = "APT_ERROR"
    with pytest.raises(RuntimeError, match="APT_ERROR"):
        adapter.install(adapter.bindings, 10000)
    adapter.cleanup(time.monotonic() + 5)
    assert adapter.stopped_checkpoint is None
    assert any(k == "cleanup-remove" for k, _, _ in calls)


@pytest.mark.parametrize(
    "change", [{"Pid": 42}, {"Running": True}, {"OOMKilled": True}, {"ExitCode": 137}]
)
def test_unverified_state_cannot_become_stopped_checkpoint(docker_case, change):
    adapter, _, calls, _ = retention_case(docker_case)
    installed = adapter.install(adapter.bindings, 10000)
    with pytest.raises(TimeoutError):
        adapter.retain_image(adapter.bindings, installed, 10000)
    original = adapter.command

    def command(label, argv, deadline):
        raw = original(label, argv, deadline)
        if label.endswith("install-inspect"):
            row = json.loads(raw)[0]
            row["State"].update(change)
            return json.dumps([row]).encode()
        return raw

    adapter.command = command
    with pytest.raises(RuntimeError, match="PX4_STOPPED_CHECKPOINT_UNSAFE"):
        adapter.cleanup(time.monotonic() + 5)
    assert adapter.stopped_checkpoint is None
    assert not any(k == "cleanup-remove" for k, _, _ in calls)


def test_image_success_still_removes_install_container(docker_case):
    adapter, _, calls, _ = retention_case(docker_case, capture_fails=False)
    installed = adapter.install(adapter.bindings, 10000)
    adapter.retain_image(adapter.bindings, installed, 10000)
    adapter.cleanup(time.monotonic() + 5)
    assert adapter.stopped_checkpoint is None
    assert any(k == "cleanup-remove" for k, _, _ in calls)


def test_secondary_timing_audit_failure_does_not_replace_timeout(docker_case):
    adapter, _, _, _ = retention_case(docker_case)
    installed = adapter.install(adapter.bindings, 10000)

    def audit(event):
        if event["kind"] == "COMMAND_TIMING" and event["status"] == "FAILED":
            raise OSError("AUDIT_STORAGE_FULL")

    adapter.audit = audit
    with pytest.raises(TimeoutError, match="IMAGE_EXPORT_DEADLINE"):
        adapter.retain_image(adapter.bindings, installed, 10000)


def test_phase_budgets_are_partitioned_and_bound_to_new_policy(docker_case):
    from pydantic import ValidationError

    from adaptive_agent_harness.contracts.px4_build_checkpoint import (
        PX4RetentionBudget,
        PX4RetentionPolicy,
    )
    from adaptive_agent_harness.runtime.px4_checkpoint_docker import retention_command_cap

    p = PX4RetentionPolicy()
    assert (
        sum(
            v
            for k, v in p.budget.model_dump().items()
            if k.endswith("_seconds") and k != "total_seconds"
        )
        == 1800
    )
    assert retention_command_cap("0007-image-capture", p) == 360
    assert retention_command_cap("0010-image-inspect", p) == 60
    assert retention_command_cap("0003-install-start", p) == 240
    assert retention_command_cap("0003-compile-start", p) == 900
    with pytest.raises(ValidationError, match="PX4_RETENTION_BUDGET_EXCEEDS_TOTAL"):
        PX4RetentionBudget(image_export_seconds=361)
    adapter, bindings, _, _ = docker_case
    with pytest.raises(ValueError, match="PX4_RETENTION_POLICY_BINDING_MISMATCH"):
        PX4CheckpointDocker(
            bindings=bindings,
            base_image=adapter.base_image,
            output=adapter.output,
            argv=adapter.argv,
            package_lock=adapter.package_lock,
            command=adapter.command,
            audit=lambda e: None,
            evidence_deadline=10000,
            retention_policy=p,
        )
