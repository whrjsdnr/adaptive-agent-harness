"""Operator dispatch of the exact approved command set; no source/policy modifications."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts.prepare_bridge_runtime_review import validate_review

from adaptive_agent_harness.contracts.apt_repository import DebianPackageLock
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeConfigRecoveryWatchdogPolicy,
    BridgeDirectABIWatchdogPolicy,
    BridgeGoalWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
    DevTestBuildKitWatchdogPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting import apt_repository as apt
from adaptive_agent_harness.porting.bridge_integration import (
    parse_abi_journal,
    require_bridge_grants,
    verify_abi_stage_result,
    verify_deb_artifact,
    verify_derived_bridge_image,
    verify_install_stage_result,
)
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.porting.vision_dependencies import (
    OPERATION as VISION_OPERATION,
)
from adaptive_agent_harness.porting.vision_dependencies import (
    authorize_probe_dependencies,
    mount_access_contract,
    verify_vision_probe,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.buildx_session import (
    observe_owned_process,
    process_group_members,
)
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.runtime.oci_io import docker_load_memory_snapshot


def main(review_path, expected_sha256, approvals_path):
    PROJECT = Path.cwd()
    REVIEW = review_path.absolute()
    SHA = expected_sha256
    r = validate_review(REVIEW, SHA)
    s = r["scope"]
    root = Path(s["execution_root"])
    provided = json.loads(approvals_path.read_bytes())
    assert provided["review_sha256"] == SHA
    require_bridge_grants(r, SHA, provided["grants"])
    config_recovery = s.get("operation") == "BRIDGE_EXISTING_LAYER_CONFIG_RECOVERY_ABI"
    vision_probe = s.get("operation") == VISION_OPERATION
    direct_abi = s.get("operation") == "BRIDGE_EXISTING_INSTALL_DIRECT_ABI_PROBE" or vision_probe
    if vision_probe:
        authorize_probe_dependencies(s, provided.get("content_approvals", []))
        if mount_access_contract(s) != s["vision_dependencies"].get("mount_access_contract"):
            raise ValueError("VISION_MOUNT_ACCESS_CONTRACT_CHANGED")
    if (
        not (
            config_recovery
            or direct_abi
            or s.get("operation")
            == "BRIDGE_SAFE_PATH_IMPORT_RECOVERY_REUSE_INSTALL_DERIVED_OCI_ABI"
        )
        or s.get("acquisition", {}).get("requests_maximum") != 0
        or s.get("acquisition", {}).get("download_bytes_maximum") != 0
        or not s.get("reuse")
    ):
        raise ValueError("BRIDGE_ZERO_NETWORK_RECOVERY_SCOPE_REQUIRED")
    grants = [IntegrationApproval.model_validate(x) for x in provided["grants"]]
    policy_type = (
        BridgeConfigRecoveryWatchdogPolicy if config_recovery else DevTestBuildKitWatchdogPolicy
    )
    if s.get("goal_session_id"):
        policy_type = BridgeGoalWatchdogPolicy
    if direct_abi:
        policy_type = BridgeDirectABIWatchdogPolicy
    policy = policy_type.model_validate(s["resource_policy"])
    durability = (
        DevTestAuditDurabilityPolicy.model_validate(s["audit_durability_policy"])
        if s.get("goal_session_id") or direct_abi
        else None
    )
    sampler = LinuxBuildHostSampler((REVIEW.parent,), observe_oom=True)
    initial = sampler.sample()
    assert initial.available_bytes >= policy.minimum_available_bytes
    assert all(
        value >= s.get("minimum_initial_disk_bytes", policy.minimum_disk_free_bytes)
        for value in initial.disk_free_bytes.values()
    )
    assert BuildPressureGuard(policy).evaluate(initial, initial, initial.monotonic_seconds) is None
    assert {0, 1} <= os.sched_getaffinity(0)
    d = DockerCLI(binary="/usr/bin/docker")

    def quick(args, limit=4 * 1024**2):
        return d.command(args, cwd=PROJECT, timeout=10, limit=limit).stdout

    base = json.loads(quick(["image", "inspect", s["base_image_id"]]))[0]
    assert base["Id"] == s["base_image_id"] and base["Architecture"] == "amd64"
    assert (
        content_hash({"config": base["Config"], "rootfs": base["RootFS"]})
        == s["base_config_rootfs_sha256"]
    )
    foreign_before = quick(["ps", "-aq", "--no-trunc"]).decode().split()
    assert not quick(["image", "ls", "-q", s["image_tag"]]).strip()
    for name in s["commands"]["stages"]:
        assert not quick(["ps", "-aq", "--filter", "name=^/" + name + "$"]).strip()
    source_image = None
    if config_recovery or direct_abi:
        source_image = json.loads(quick(["image", "inspect", s["source_image_id"]]))[0]
        assert content_hash(source_image) == s["source_inspect_sha256"]
        assert source_image["RootFS"]["Layers"][:-1] == base["RootFS"]["Layers"]
    root.mkdir(mode=0o700)
    for n in ("commands", "claims", "debs", "quarantine"):
        (root / n).mkdir(mode=0o700)

    def sha(path):
        with Path(path).open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    def save(name, value):
        path = root / name
        with path.open("x") as f:
            json.dump(value, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    save(
        "claim.json",
        {
            "session_id": s["session_id"],
            "run_id": s["run_id"],
            "review_sha256": SHA,
            "claimed_at": datetime.now(UTC).isoformat(),
            "automatic_retries": 0,
        },
    )
    save("grants.json", provided)
    save(
        "preflight.json",
        {
            "image": base,
            "host": initial.model_dump(mode="json"),
            "foreign_container_ids": foreign_before,
            "scope_sha256": r["scope_sha256"],
            "review_sha256": SHA,
        },
    )
    save(
        "controller-source.json",
        {"sha256": sha(Path(__file__)), "source": Path(__file__).read_text()},
    )
    store = PersistentAttemptAudit(root / "audit.sqlite3", durability_policy=durability)
    obs = BuildObservation(
        sampler.sample,
        policy,
        lambda event: None,
        batch_sink=store,
        finish_storage=store.finish_storage,
        durability_policy=durability,
        recover_accepted_on_failure=durability is not None,
        batch_window_seconds=1 if durability else 0,
        load_memory_policy=s.get("load_memory_policy"),
        load_diagnostics=docker_load_memory_snapshot if s.get("load_memory_policy") else None,
    )
    started = time.monotonic()
    deadline = started + s["maximum_session_seconds"]
    critical = []
    counter = 0
    counts = {
        "requests_used": 0,
        "DEBs_verified": 0,
        "install_used": 0,
        "image_commits_used": 0,
        "ABI_probes_used": 0,
        "import_preflights_used": 0,
        "OCI_exports_used": 0,
        "config_repairs_used": 0,
        "image_loads_used": 0,
    }
    first = None
    secondary = []
    artifacts = []
    owned = {}
    descendants = {}
    resources = []
    install_result = None
    abi_result = None
    derived = None
    cleanup = {}
    stage = "SESSION_OPEN"
    ENV = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "PYTHONPATH": str(PROJECT) + ":" + str(PROJECT / "src"),
    }

    def gate(kind, identifier=None, payload=None):
        grant = next(g for g in grants if g.action.value == kind)
        grant.require(grant.action, r["scope_sha256"])
        ack = obs.audit.commit_barrier(
            {
                "kind": kind,
                "audit_event_id": s["run_id"] + ":" + (identifier or kind),
                "audit_class": "CRITICAL",
                "run_id": s["run_id"],
                "review_sha256": SHA,
                "scope_sha256": r["scope_sha256"],
                "payload": payload or {},
            },
            deadline=min(deadline, time.monotonic() + 5),
        )
        critical.append(ack)

    def command(argv, label, seconds=10, check_monitor=True, archive=None, maximum_bytes=33554432):
        nonlocal counter
        counter += 1
        stem = f"{counter:03d}-{label}"
        out = root / "commands" / (stem + ".stdout")
        err = root / "commands" / (stem + ".stderr")
        if check_monitor:
            obs.check()
            if time.monotonic() >= deadline:
                raise TimeoutError("BRIDGE_SESSION_DEADLINE")

        def observe():
            if out.stat().st_size + err.stat().st_size > s["maximum_guest_log_bytes"]:
                raise ValueError("BRIDGE_COMMAND_LOG_LIMIT")
            if check_monitor:
                obs.check()

        with out.open("xb") as f, err.open("xb") as e:
            proc = subprocess.Popen(
                argv,
                cwd=PROJECT,
                env=ENV,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=e,
                start_new_session=True,
            )
            proof = observe_owned_process(
                proc,
                deadline=min(deadline, time.monotonic() + seconds)
                if check_monitor
                else time.monotonic() + seconds,
                cleanup_seconds=5,
                observe=observe,
                archive=archive,
                maximum_bytes=maximum_bytes,
            )
        save(
            "commands/" + stem + ".json",
            {"argv": argv, "exit_code": proc.returncode, "process": proof},
        )
        if not proof["cleanup_verified"]:
            raise RuntimeError("COMMAND_DESCENDANTS_OR_EXIT_UNCONFIRMED:" + label)
        if proof["first_failure"]:
            raise RuntimeError(
                label
                + ":"
                + json.dumps(proof["first_failure"])
                + ":"
                + err.read_text(errors="replace")[-4096:]
            )
        return out.read_bytes()

    def docker(args, label, seconds=10, check_monitor=True):
        return command(
            ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args],
            label,
            seconds,
            check_monitor,
        )

    def owned_inspect(name, check_monitor=True):
        x = json.loads(docker(["inspect", name], "inspect-owned", check_monitor=check_monitor))[0]
        assert (
            x["Name"] == "/" + name
            and x["Config"]["Labels"].get("org.adaptive-harness.bridge-integration") == s["run_id"]
        ), "BRIDGE_CONTAINER_OWNERSHIP_MISMATCH"
        if name in owned:
            assert owned[name]["id"] == x["Id"], "BRIDGE_CONTAINER_ID_CHANGED"
        return x

    def observe_container(x):
        pid = x["State"]["Pid"]
        if not pid:
            return
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            descendants[pid] = fields[19]
            for child in process_group_members(pid):
                try:
                    descendants[child] = (
                        Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[19]
                    )
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass
        try:
            group = next(
                line.split(":", 2)[2]
                for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
                if line.startswith("0::")
            )
            directory = Path("/sys/fs/cgroup") / group.lstrip("/")
            values = {
                n: (directory / n).read_text()
                for n in [
                    "memory.current",
                    "memory.peak",
                    "memory.stat",
                    "memory.events",
                    "memory.swap.current",
                    "memory.pressure",
                    "cpu.stat",
                    "pids.current",
                    "pids.peak",
                    "cpu.max",
                    "memory.max",
                    "memory.swap.max",
                    "pids.max",
                ]
                if (directory / n).exists()
            }
            resources.append(
                {"stage": stage, "monotonic": time.monotonic(), "pid": pid, "values": values}
            )
            assert (
                values["memory.max"].strip() == "3221225472"
                and values["memory.swap.max"].strip() == "0"
                and values["pids.max"].strip() == "128"
                and values["cpu.max"].split() == ["200000", "100000"]
            )
            assert (
                int(values["memory.current"]) <= 3221225472 and int(values["pids.current"]) <= 128
            )
            assert not any(
                int(line.split()[1])
                for line in values["memory.events"].splitlines()
                if line.split()[0] in {"oom", "oom_kill"}
            )
        except FileNotFoundError:
            pass

    def container(argv, kind, seconds):
        name = argv[argv.index("--name") + 1]
        save(
            "claims/" + kind + ".json",
            {
                "name": name,
                "run_id": s["run_id"],
                "started_at": datetime.now(UTC).isoformat(),
                "create_argv": argv,
            },
        )
        cid = command(argv, "create-" + kind).decode().strip()
        owned[name] = {"id": cid, "kind": kind}
        x = owned_inspect(name)
        h = x["HostConfig"]
        assert (
            h["NanoCpus"] == 2000000000
            and h["CpusetCpus"] == "0,1"
            and h["Memory"] == h["MemorySwap"] == 3221225472
            and h["PidsLimit"] == 128
            and h["NetworkMode"] == "none"
        )
        assert h["ReadonlyRootfs"] == (kind == "abi") and x["Config"]["User"] == (
            "65532:65532" if kind == "abi" else "0:0"
        )
        if direct_abi:
            assert x["Image"] == s["source_image_id"]
            assert x["Config"]["Entrypoint"] == ["/usr/bin/python3"]
            assert x["Config"]["Cmd"] == ["-B", "-u", "/opt/harness/bridge_stage.py", "abi"]
            assert x["Config"]["WorkingDir"] == "/work"
            assert dict(v.split("=", 1) for v in x["Config"]["Env"]) == dict(
                v.split("=", 1) for v in source_image["Config"]["Env"]
            )
        assert all(m.get("RW") is False for m in x["Mounts"] if m["Type"] == "bind")
        expected_mounts = (
            set(s["vision_dependencies"]["bind_destinations"])
            if vision_probe
            else {"/opt/harness"}
            if kind == "abi"
            else {"/opt/harness", "/opt/bridge-repository"}
        )
        assert {m["Destination"] for m in x["Mounts"] if m["Type"] == "bind"} == expected_mounts
        if vision_probe:
            for m in x["Mounts"]:
                if m["Type"] == "bind":
                    assert m["Source"] == s["vision_dependencies"]["bind_sources"][m["Destination"]]
        save("created-" + kind + ".json", x)
        command(s["commands"]["stages"][name]["start"], "start-" + kind)
        end = min(deadline, time.monotonic() + seconds)
        while True:
            obs.check()
            x = owned_inspect(name)
            observe_container(x)
            if not x["State"]["Running"]:
                break
            if time.monotonic() >= end:
                raise TimeoutError("BRIDGE_CONTAINER_DEADLINE:" + kind)
            time.sleep(0.2)
        save("finished-" + kind + ".json", x)
        raw = command(s["commands"]["stages"][name]["logs"], "logs-" + kind)
        (root / (kind + ".stdout")).write_bytes(raw)
        if kind == "abi":
            errors = sorted((root / "commands").glob("*-logs-abi.stderr"))
            records = parse_abi_journal(errors[-1].read_text() if errors else "")
            save(
                "abi-stage-evidence.json",
                {
                    "records": records,
                    "container_exit_code": x["State"]["ExitCode"],
                    "complete": x["State"]["ExitCode"] == 0,
                    "scope": "Per-command evidence; final semantic result must also pass validation",
                },
            )
        if x["State"]["OOMKilled"] or x["State"]["ExitCode"] != 0:
            if kind == "abi":
                save(
                    "abi-result.json",
                    {
                        "mode": "abi",
                        "status": "FAILED",
                        "stages": records,
                        "container_exit_code": x["State"]["ExitCode"],
                        "loader": "UNKNOWN",
                        "bridge_traffic_verified": False,
                    },
                )
            errors = sorted((root / "commands").glob("*-logs-" + kind + ".stderr"))
            raise RuntimeError(
                "BRIDGE_GUEST_EXIT:"
                + json.dumps(
                    {
                        "kind": kind,
                        "state": x["State"],
                        "stderr_path": str(errors[-1]) if errors else None,
                        "stderr_tail": errors[-1].read_text(errors="replace")[-8192:]
                        if errors
                        else None,
                    }
                )
            )
        result = json.loads(raw)
        save(kind + "-result.json", result)
        return result

    obs.start()
    try:
        gate("SESSION_OPEN")
        if direct_abi:
            from adaptive_agent_harness.porting.bridge_integration import bridge_runtime_config

            lock = json.loads(Path(s["lock_path"]).read_bytes())
            install_result = json.loads(Path(s["prior_install_result"]).read_bytes())
            verify_install_stage_result(
                install_result, Path(lock["actual_status"]["path"]).read_bytes(), lock["packages"]
            )
            rootfs = json.loads(Path(s["virtual_rootfs_summary"]).read_bytes())
            static = json.loads(Path(s["static_package_assessment"]).read_bytes())
            assert (
                static["all_payloads_verified"]
                and static["refined_static_closure"]["static_paths_resolved"]
            )
            assert static["installed_status_sha256"] == install_result["installed_status_sha256"]
            assert rootfs["verdicts"]["OCI_ROOTFS_CONTENT_VERIFIED"]
            assert [layer["DiffID"] for layer in rootfs["layers"]] == source_image["RootFS"][
                "Layers"
            ]
            expected = bridge_runtime_config(
                base, s["run_id"], install_result["runtime_library_path"]
            )
            assert dict(v.split("=", 1) for v in expected["Env"]) == dict(
                v.split("=", 1) for v in source_image["Config"]["Env"]
            )
            assert (
                s["maximum_OCI_exports"]
                == s["maximum_image_loads"]
                == s["maximum_config_repairs"]
                == s["maximum_install_containers"]
                == 0
            )
            assert set(s["commands"]) == {"create_abi", "stages"}
            argv = s["commands"]["create_abi"]
            assert argv[argv.index("--entrypoint") + 1 :] == [
                "/usr/bin/python3",
                s["source_image_id"],
                "-B",
                "-u",
                "/opt/harness/bridge_stage.py",
                "abi",
            ]
            stage = "INVOKE_TOOL"
            if vision_probe:
                gate(
                    "INSTALL_ENVIRONMENT",
                    "DISPOSABLE_VISION_TMPFS_DEPENDENCIES",
                    {
                        "environment_sha256": s["vision_dependencies"]["environment_sha256"],
                        "persistent_install": False,
                    },
                )
                counts["install_used"] += 1
            gate(
                stage,
                "DIRECT_EXISTING_IMAGE_ABI",
                {
                    "source_image_id": source_image["Id"],
                    "virtual_rootfs_summary_sha256": sha(Path(s["virtual_rootfs_summary"])),
                },
            )
            counts["ABI_probes_used"] += 1
            abi_result = container(argv, "abi", s["ABI_container_seconds"])
            verify_abi_stage_result(abi_result, install_result["installed_status_sha256"])
            if vision_probe:
                verify_vision_probe(
                    abi_result, expected_overlay=s["vision_dependencies"].get("core_native_overlay")
                )
            assert abi_result["installed_package_files"]["packages"] == 13
            assert abi_result["installed_package_files"]["dpkg_verify_output"] == ""
            save(
                "direct-existing-image-abi.json",
                {
                    "source_image_id": source_image["Id"],
                    "source_manifest_digest": source_image["Descriptor"]["digest"],
                    "entrypoint_override": True,
                    "original_source_config_acceptance": False,
                    "new_image_created_or_accepted": False,
                },
            )
        elif config_recovery:
            from adaptive_agent_harness.porting.local_oci import (
                pack_repaired_oci_layout,
                repair_bridge_layout_config,
                stage_oci_archive,
            )
            from adaptive_agent_harness.runtime.oci_io import OCIIOControl

            lock = json.loads(Path(s["lock_path"]).read_bytes())
            install_result = json.loads(Path(s["prior_install_result"]).read_bytes())
            verify_install_stage_result(
                install_result, Path(lock["actual_status"]["path"]).read_bytes(), lock["packages"]
            )
            stage = "BUILD_IMAGE"
            gate(stage, "OCI_CONFIG_RECOVERY", {"source_image_id": s["source_image_id"]})
            counts["OCI_exports_used"] += (
                0 if (s.get("existing_source_layout") or s.get("verified_archive")) else 1
            )
            archive = root / "source-image.tar"

            def export_source():
                return command(
                    s["commands"]["export_source"],
                    "export-source",
                    s["export_seconds"],
                    archive=archive,
                    maximum_bytes=s["maximum_archive_bytes"],
                )

            if not (s.get("existing_source_layout") or s.get("verified_archive")):
                export_source()
                assert archive.stat().st_size <= s["maximum_archive_bytes"]
            io = OCIIOControl(
                deadline=min(deadline, time.monotonic() + s["OCI_IO_seconds"]),
                observe=obs.check,
                bytes_per_second=s["OCI_IO_bytes_per_second"],
            )
            try:
                if s.get("verified_load_artifact"):
                    from adaptive_agent_harness.porting.bridge_integration import (
                        bridge_runtime_config,
                    )
                    from adaptive_agent_harness.porting.local_oci import (
                        verify_archive_identity,
                        verify_oci_archive_graph,
                    )

                    binding = s["verified_load_artifact"]
                    assert sha(Path(binding["proof_path"])) == binding["proof_sha256"]
                    proof = json.loads(Path(binding["proof_path"]).read_bytes())
                    assert proof["prepared_load_artifact"]
                    assert proof["rootfs_diff_ids"] == source_image["RootFS"]["Layers"]
                    assert proof["expected_runtime_config"] == bridge_runtime_config(
                        base, proof["artifact_owner_run_id"], install_result["runtime_library_path"]
                    )
                    with os.fdopen(
                        os.open(proof["archive"], os.O_RDONLY | os.O_NOFOLLOW), "rb"
                    ) as stream:
                        verify_archive_identity(stream, proof)
                    projected = {
                        **source_image,
                        "Config": proof["expected_runtime_config"],
                        "Descriptor": {"digest": proof["manifest_digest"]},
                    }
                    fresh = verify_oci_archive_graph(
                        Path(proof["archive"]),
                        proof["sha256"],
                        proof["bytes"],
                        projected,
                        base,
                        deadline=io.deadline,
                        observe=obs.check,
                    )
                    assert fresh["identity"] == proof["identity"]
                    save(
                        "reused-load-artifact.json",
                        {**fresh, "artifact_owner_run_id": proof["artifact_owner_run_id"]},
                    )
                elif s.get("verified_archive"):
                    from adaptive_agent_harness.porting.local_oci import (
                        bridge_archive_metadata,
                        pack_bridge_archive_ranges,
                    )

                    graph = json.loads(Path(s["verified_archive"]["proof_path"]).read_bytes())
                    assert (
                        sha(Path(s["verified_archive"]["proof_path"]))
                        == s["verified_archive"]["proof_sha256"]
                    )
                    assert graph["manifest_digest"] == source_image["Descriptor"]["digest"]
                    assert graph["rootfs_diff_ids"] == source_image["RootFS"]["Layers"]
                    counts["config_repairs_used"] += 1
                    proof = bridge_archive_metadata(
                        graph,
                        base,
                        s["run_id"],
                        s["image_tag"],
                        install_result["runtime_library_path"],
                    )
                    save("config-repair.json", proof)
                    packed = pack_bridge_archive_ranges(
                        graph, proof, root / "repaired-image.tar", io_control=io
                    )
                    save("archive-pack.json", packed)
                else:
                    layout = root / "staged-layout"

                    def stage_source():
                        return stage_oci_archive(
                            archive,
                            layout,
                            source_image["Descriptor"]["digest"],
                            deadline=io.deadline,
                            io_control=io,
                        )

                    if s.get("existing_source_layout"):
                        from adaptive_agent_harness.porting.local_oci import (
                            verify_local_base_binding,
                        )

                        verify_local_base_binding(
                            s["existing_source_layout"], deadline=io.deadline, io_control=io
                        )
                        layout = Path(s["existing_source_layout"]["root"])
                    else:
                        source_proof = stage_source()
                        save("source-layout-verified.json", source_proof)
                    # Keep the verified source layout immutable for future attempts.
                    from adaptive_agent_harness.porting.local_oci import metadata_fork_oci_layout

                    layout = metadata_fork_oci_layout(
                        layout,
                        root / "repair-layout",
                        source_image["Descriptor"]["digest"],
                        deadline=io.deadline,
                        io_control=io,
                    )
                    counts["config_repairs_used"] += 1
                    proof = repair_bridge_layout_config(
                        layout,
                        source_image,
                        base,
                        s["run_id"],
                        install_result["runtime_library_path"],
                        s["image_tag"],
                        deadline=io.deadline,
                        io_control=io,
                    )
                    save("config-repair.json", proof)
                    pack_repaired_oci_layout(
                        layout,
                        root / "repaired-image.tar",
                        proof["manifest_digest"],
                        deadline=io.deadline,
                        io_control=io,
                    )
            finally:
                save("OCI-IO.json", io.report())
            counts["image_loads_used"] += 1
            obs.pressure.set_load_active(bool(s.get("load_memory_policy")))
            held_archive = None
            try:
                if s.get("verified_load_artifact"):
                    held_archive = os.fdopen(
                        os.open(proof["archive"], os.O_RDONLY | os.O_NOFOLLOW), "rb"
                    )
                    verify_archive_identity(held_archive, proof)
                command(s["commands"]["load_repaired"], "load-repaired", s["load_seconds"])
                if held_archive is not None:
                    verify_archive_identity(held_archive, proof)
            finally:
                if held_archive is not None:
                    held_archive.close()
                obs.pressure.set_load_active(False)
            derived = json.loads(
                command(s["commands"]["derived_inspect"], "derived-image-inspect")
            )[0]
            accepted = verify_derived_bridge_image(
                base,
                derived,
                proof.get("artifact_owner_run_id", s["run_id"]),
                install_result["runtime_library_path"],
            )
            assert derived["Descriptor"]["digest"] == proof["manifest_digest"]
            assert derived["RootFS"] == source_image["RootFS"]
            save(
                "derived-image.json",
                {
                    "inspect": derived,
                    "proof": accepted,
                    "source_image_id": source_image["Id"],
                    "repair": proof,
                },
            )
            stage = "INVOKE_TOOL"
            gate(stage, "ABI", {"manifest_digest": proof["manifest_digest"]})
            counts["ABI_probes_used"] += 1
            argv = [
                derived["Id"] if x == "{VERIFIED_DERIVED_IMAGE_ID}" else x
                for x in s["commands"]["create_abi"]
            ]
            abi_result = container(argv, "abi", s["ABI_container_seconds"])
            verify_abi_stage_result(abi_result, install_result["installed_status_sha256"])
            assert abi_result["installed_package_files"]["packages"] == 13
            assert abi_result["installed_package_files"]["dpkg_verify_output"] == ""
        else:
            lock = json.loads(Path(s["lock_path"]).read_bytes())
            stage = "ACQUISITION"
            assert (
                s["acquisition"]["requests_maximum"] == 0
                and s["acquisition"]["download_bytes_maximum"] == 0
            )
            assert s["reuse"] and s["acquisition"]["network_permitted"] is False
            for index, row in enumerate(s["acquisition"]["packages"], 1):
                obs.check()
                proof = verify_deb_artifact(Path(row["source"]), row)
                counts["DEBs_verified"] += 1
                artifacts.append(proof)
                save(f"DEB-{index:02d}.json", proof)
                print(
                    json.dumps(
                        {
                            "progress": "DEB_REUSED_VERIFIED",
                            "index": index,
                            "package": row["package"],
                        }
                    ),
                    flush=True,
                )
            assert counts["DEBs_verified"] == 13
            stage = "LOCAL_REPOSITORY"
            packages = tuple(
                DebianPackageLock.model_validate(
                    {
                        k: p[k]
                        for k in [
                            "package",
                            "version",
                            "architecture",
                            "filename",
                            "size_bytes",
                            "sha256",
                        ]
                    }
                )
                for p in lock["packages"]
            )
            repo = root / "repository"
            apt.build_repository(Path(s["reuse"]["source_dir"]), repo, packages)
            manifest = apt.sign_repository(repo, packages)
            apt.verify_repository(repo, manifest)
            save("repository/manifest.json", manifest.model_dump(mode="json"))
            repository_hashes = {
                str(p.relative_to(repo)): sha(p) for p in repo.rglob("*") if p.is_file()
            }
            save(
                "repository-binding.json",
                {
                    "manifest": manifest.model_dump(mode="json"),
                    "sha256_by_path": repository_hashes,
                    "Lock_sha256": s["lock_sha256"],
                },
            )
            stage = "IMPORT_PREFLIGHT"
            gate(
                "INVOKE_TOOL",
                "IMPORT_PREFLIGHT",
                {"repository_binding_sha256": sha(root / "repository-binding.json")},
            )
            counts["import_preflights_used"] += 1
            import_result = container(
                s["commands"]["create_import_preflight"],
                "import-preflight",
                s["import_preflight_seconds"],
            )
            assert import_result["mode"] == "import-preflight" and import_result["import_success"]
            assert (
                import_result["uid"] == import_result["gid"] == 0
                and import_result["PYTHONSAFEPATH"] == "1"
                and import_result["python_safe_path_flag"] is True
            )
            assert (
                import_result["python_executable"] == "/usr/bin/python3"
                and import_result["helper_origin"] == "/opt/harness/bridge_guest_helpers.py"
            )
            assert (
                import_result["helper_sha256"]
                == s["import_preflight_contract"]["helper_module_sha256"]
            )
            assert import_result["support_mount_readonly"] and not import_result["rootfs_readonly"]
            assert (
                import_result["APT_install_invocations"] == 0
                and not import_result["installation_success"]
            )
            stage = "INSTALL_ENVIRONMENT"
            gate(
                stage, payload={"repository_binding_sha256": sha(root / "repository-binding.json")}
            )
            counts["install_used"] += 1
            install_result = container(
                s["commands"]["create_install"], "install", s["install_container_seconds"]
            )
            verify_install_stage_result(
                install_result, Path(lock["actual_status"]["path"]).read_bytes(), lock["packages"]
            )
            assert (
                install_result["delta"]["before"] == 1388
                and install_result["delta"]["after"] == 1401
            )
            assert (
                install_result["delta"]["upgrades"]
                == install_result["delta"]["downgrades"]
                == install_result["delta"]["removals"]
                == 0
            )
            assert (
                hashlib.sha256(install_result["installed_status"].encode()).hexdigest()
                == install_result["installed_status_sha256"]
            )
            library_path = install_result["runtime_library_path"]
            assert not any(c.isspace() for c in library_path)
            base_env = dict(x.split("=", 1) for x in base["Config"]["Env"])
            assert library_path.endswith(base_env["LD_LIBRARY_PATH"])
            extra = library_path[: len(library_path) - len(base_env["LD_LIBRARY_PATH"])].rstrip(":")
            assert all(
                re.fullmatch(
                    r"/opt/ros/jazzy/opt/gz_[a-z0-9_]+_vendor/lib(?:/x86_64-linux-gnu)?", part
                )
                for part in extra.split(":")
                if part
            )
            stage = "BUILD_IMAGE"
            gate(
                stage,
                payload={
                    "installed_status_sha256": install_result["installed_status_sha256"],
                    "library_path": library_path,
                },
            )
            counts["image_commits_used"] += 1
            save(
                "claims/image-commit.json",
                {"image_tag": s["image_tag"], "counted_before_dispatch": True},
            )
            argv = [
                x.replace("{VERIFIED_VENDOR_LIBRARY_PATH}", library_path)
                for x in s["commands"]["commit"]
            ]
            commit_id = command(argv, "owned-commit", s["commit_seconds"]).decode().strip()
            derived = json.loads(
                command(s["commands"]["derived_inspect"], "derived-image-inspect")
            )[0]
            proof = verify_derived_bridge_image(base, derived, s["run_id"], library_path)
            save(
                "derived-image.json",
                {
                    "inspect": derived,
                    "proof": proof,
                    "commit_returned_id": commit_id,
                    "actual_descriptor_config_digest": derived.get("Descriptor", {})
                    .get("annotations", {})
                    .get("config.digest"),
                },
            )
            stage = "INVOKE_TOOL"
            gate(
                stage,
                payload={"image_id": derived["Id"], "manifest_digest": proof["manifest_digest"]},
            )
            counts["ABI_probes_used"] += 1
            argv = [
                derived["Id"] if x == "{VERIFIED_DERIVED_IMAGE_ID}" else x
                for x in s["commands"]["create_abi"]
            ]
            abi_result = container(argv, "abi", s["ABI_container_seconds"])
            verify_abi_stage_result(abi_result, install_result["installed_status_sha256"])
            assert (
                abi_result["loader"] == "PASS"
                and abi_result["help_exit_code"] == 0
                and abi_result["RMW_and_Image_CameraInfo"] == "rmw_fastrtps_cpp"
            )
            assert (
                abi_result["installed_status_sha256"] == install_result["installed_status_sha256"]
            )
    except BaseException as exc:
        first = {"stage": stage, "type": type(exc).__name__, "reason": str(exc)}
        print(json.dumps({"first_failure": first, "counts": counts}), flush=True)
    finally:
        try:
            gate("TERMINATE_AGENT")
        except BaseException as exc:
            secondary.append({"stage": "TERMINATE_CRITICAL_AUDIT", "reason": str(exc)})
        # Only the reviewed names with matching label and immutable container ID.
        for name in s["commands"]["stages"]:
            try:
                matches = (
                    docker(
                        ["ps", "-aq", "--filter", "name=^/" + name + "$"],
                        "find-cleanup",
                        check_monitor=False,
                    )
                    .decode()
                    .split()
                )
                if not matches:
                    continue
                x = owned_inspect(name, False)
                if name not in owned:
                    owned[name] = {"id": x["Id"], "kind": "create-interrupted"}
                if x["State"]["Running"]:
                    command(s["commands"]["stages"][name]["stop"], "stop-owned", 10, False)
                    x = owned_inspect(name, False)
                    if x["State"]["Running"]:
                        command(
                            s["commands"]["stages"][name]["kill_if_owned_running"],
                            "kill-owned",
                            5,
                            False,
                        )
                    x = owned_inspect(name, False)
                assert not x["State"]["Running"] and x["State"]["Pid"] == 0
                command(
                    s["commands"]["stages"][name]["remove_if_owned_stopped"],
                    "remove-owned",
                    10,
                    False,
                )
            except BaseException as exc:
                secondary.append({"stage": "CONTAINER_CLEANUP", "name": name, "reason": str(exc)})
        try:
            after = (
                docker(["ps", "-aq", "--no-trunc"], "postflight-containers", check_monitor=False)
                .decode()
                .split()
            )
            remaining = []
            for pid, identity in descendants.items():
                path = Path(f"/proc/{pid}/stat")
                if path.exists() and path.read_text().rsplit(")", 1)[1].split()[19] == identity:
                    remaining.append(pid)
            assert (
                set(foreign_before) <= set(after)
                and not (set(v["id"] for v in owned.values()) & set(after))
                and not remaining
            )
            base_after = json.loads(
                docker(
                    ["image", "inspect", s["base_image_id"]], "postflight-base", check_monitor=False
                )
            )[0]
            assert (
                content_hash({"config": base_after["Config"], "rootfs": base_after["RootFS"]})
                == s["base_config_rootfs_sha256"]
            )
            if config_recovery or direct_abi:
                source_after = json.loads(
                    docker(
                        ["image", "inspect", s["source_image_id"]],
                        "postflight-source",
                        check_monitor=False,
                    )
                )[0]
                assert content_hash(
                    {"config": source_after["Config"], "rootfs": source_after["RootFS"]}
                ) == content_hash(
                    {"config": source_image["Config"], "rootfs": source_image["RootFS"]}
                )
            cleanup = {
                "foreign_containers_preserved": True,
                "owned_remaining": 0,
                "remaining_descendants": remaining,
                "base_image_unchanged": True,
                "containers_after": after,
            }
        except BaseException as exc:
            secondary.append({"stage": "POSTFLIGHT_CLEANUP", "reason": str(exc)})
        observation = obs.finish(time.monotonic() + 30)
        save("observation.json", observation)
        try:
            physical = verify_attempt_audit(
                root / "audit.sqlite3", observation["audit"]["committed"]
            )
            assert (
                observation["verified"]
                and observation["audit"]["pending"] == 0
                and observation["audit"]["enqueued"] == observation["audit"]["committed"]
            )
            assert observation["audit"]["storage_finalization"]["verified"]
            for name, h in r["bound_files"].items():
                assert sha(Path(name)) == h, ("BOUND_INPUT_CHANGED", name)
            audit_ok = True
        except BaseException as exc:
            audit_ok = False
            physical = None
            secondary.append({"stage": "DURABILITY_OR_INPUT_BARRIER", "reason": str(exc)})
        save("container-resources.json", resources)
        status = (
            "PENDING_INDEPENDENT_RESTORE"
            if first is None and not secondary and audit_ok
            else "HALTED"
        )
        ledger = {
            "status": status,
            "session_id": s["session_id"],
            "run_id": s["run_id"],
            "scope_sha256": r["scope_sha256"],
            "review_sha256": SHA,
            "counts": counts,
            "critical_receipts": critical,
            "elapsed_seconds": time.monotonic() - started,
            "automatic_retries": 0,
            "prior_records_modified": False,
            "audit_sha256": sha(root / "audit.sqlite3"),
        }
        save("ledger.json", ledger)
        receipt = {
            "status": status,
            "review_sha256": SHA,
            "scope_sha256": r["scope_sha256"],
            "run_id": s["run_id"],
            "session_id": s["session_id"],
            "counts": counts,
            "first_failure": first,
            "secondary_errors": secondary,
            "DEBs": artifacts,
            "cleanup": cleanup,
            "critical_receipts": critical,
            "audit": observation["audit"],
            "audit_verification": physical,
            "ledger_sha256": sha(root / "ledger.json"),
            "audit_sha256": sha(root / "audit.sqlite3"),
            "phase6a": "BLOCKED / INCONCLUSIVE",
        }
        save("receipt.json", receipt)
        restore_code = """import hashlib,json,sys\nfrom pathlib import Path\nfrom adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit\np=Path(sys.argv[1]);r=json.loads((p/"receipt.json").read_bytes());l=json.loads((p/"ledger.json").read_bytes());h=lambda x:hashlib.sha256((p/x).read_bytes()).hexdigest();assert h("ledger.json")==r["ledger_sha256"];assert h("audit.sqlite3")==r["audit_sha256"]==l["audit_sha256"];assert r["counts"]==l["counts"];v=verify_attempt_audit(p/"audit.sqlite3",r["audit"]["committed"]);assert r["audit"]["pending"]==0 and r["audit"]["enqueued"]==r["audit"]["committed"] and r["audit"]["drained"] and r["audit"]["storage_finalization"]["verified"];assert all(x["durable"] and x["deadline_met"] for x in l["critical_receipts"]);print(json.dumps({"verified":True,"audit":v,"counts":l["counts"],"independent_process":True,"execution_success":l["status"]=="PENDING_INDEPENDENT_RESTORE"}))"""
        restore = None
        try:
            child = subprocess.run(
                [sys.executable, "-c", restore_code, str(root)],
                cwd=PROJECT,
                env={**ENV, "PYTHONPATH": str(PROJECT) + ":" + str(PROJECT / "src")},
                capture_output=True,
                timeout=15,
                check=True,
            )
            restore = json.loads(child.stdout)
            save("separate-process-restore.json", restore)
        except BaseException as exc:
            secondary.append({"stage": "INDEPENDENT_RESTORE", "reason": str(exc)})
            save("separate-process-restore.json", {"verified": False, "reason": str(exc)})
        success = (
            status == "PENDING_INDEPENDENT_RESTORE"
            and restore is not None
            and restore["verified"]
            and not secondary
        )
        report = {
            "status": "COMPLETED" if success else "HALTED",
            "first_failure": first,
            "secondary_errors": secondary,
            "counts": counts,
            "elapsed_seconds": time.monotonic() - started,
            "DEBs": artifacts,
            "install_result_available": install_result is not None,
            "derived_image_id": derived["Id"] if derived else None,
            "derived_manifest_digest": derived.get("Descriptor", {}).get("digest")
            if derived
            else None,
            "execution_scope": s["operation"],
            "probed_existing_image_id": source_image["Id"] if direct_abi else None,
            "original_source_config_accepted": False if direct_abi else None,
            "ABI_result": abi_result,
            "cleanup": cleanup,
            "audit_verification": physical,
            "separate_process_restore": restore,
            "verdicts": {
                "DERIVED_OCI_CONFIG_VERIFIED": bool(success and config_recovery and derived),
                "BRIDGE_INSTALL_CONTENT_VERIFIED": bool(
                    success and (config_recovery or direct_abi) and abi_result
                ),
                "BRIDGE_INSTALL_RUNNER_VERIFIED": bool(
                    success and install_result and not direct_abi
                ),
                "DERIVED_OCI_IMAGE_VERIFIED": bool(success and config_recovery and derived),
                "BRIDGE_ROOTFS_RUNTIME_VERIFIED": False,
                "BRIDGE_OCI_RUNTIME_VERIFIED": bool(success and derived and abi_result),
                "ROS_GZ_BRIDGE_ABI_VERIFIED": bool(success and abi_result),
                "BRIDGE_DEB_ARTIFACTS_VERIFIED": bool(success and counts["DEBs_verified"] == 13),
                "ROS_GZ_BRIDGE_OCI_RUNTIME_VERIFIED": bool(success and abi_result),
                "OPENCV_OCI_ABI_VERIFIED": bool(success and vision_probe and abi_result),
                "PYDANTIC_OCI_RUNTIME_VERIFIED": bool(success and vision_probe and abi_result),
                "VISION_RUNTIME_READY": bool(success and vision_probe and abi_result),
                "CAMERA_E2E_READY": False,
            },
            "phase6a": "BLOCKED / INCONCLUSIVE",
        }
        save("final-report.json", report)
        print(
            json.dumps({k: v for k, v in report.items() if k not in ["DEBs", "ABI_result"]}),
            flush=True,
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    parser.add_argument("--review-sha256", required=True)
    parser.add_argument("--approvals", type=Path, required=True)
    args = parser.parse_args()
    main(args.review, args.review_sha256, args.approvals)
