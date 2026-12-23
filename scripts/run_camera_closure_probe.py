"""Run only an exactly reviewed Camera probe using explicit external approval grants.

No auto-issued approvals, retry, image build, installation or sensor/Agent Live.
"""


def main(review_path, expected_sha256, approvals_path):
    import hashlib
    import json
    import os
    import time
    from datetime import UTC, datetime
    from pathlib import Path
    from types import SimpleNamespace as N

    from scripts.prepare_camera_closure_probe import validate_review

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.contracts.px4_simulation import SimulationResourcePolicy
    from adaptive_agent_harness.harness._utils import read_regular
    from adaptive_agent_harness.porting.camera_runtime import (
        validate_persistent_helper,
        verify_camera_completion,
        verify_helper_output,
    )
    from adaptive_agent_harness.porting.runtime_build_session import (
        PersistentAttemptAudit,
        verify_attempt_audit,
    )
    from adaptive_agent_harness.porting.support_access import verify_scope_support_access
    from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation
    from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
    from adaptive_agent_harness.runtime.docker import DockerCLI
    from adaptive_agent_harness.runtime.simulation_resources import simulation_admission

    REVIEW = review_path.absolute()
    SHA = expected_sha256
    r = validate_review(REVIEW, SHA)
    s = r["scope"]
    inventory_only = s["operation"] == "BRIDGE_INSTALLED_STATUS_AND_ABI_READ_ONLY"
    assert s["audit_completion_contract"] == "STRICT_COMMIT_V1", "CAMERA_AUDIT_CONTRACT_MISMATCH"
    assert s["artifact_export_protocol"] == (
        "READ_ONLY_INVENTORY_V1" if inventory_only else "PERSISTENT_BIND_V1"
    ), "CAMERA_EXPORT_PROTOCOL_MISMATCH"
    assert Path.cwd() == Path(s["project_root"]), "CAMERA_PROJECT_ROOT_MISMATCH"
    raw, _ = read_regular(
        approvals_path.parent, approvals_path.name, 1024**2, reject_hardlinks=True
    )
    provided = json.loads(raw)
    assert provided["review_sha256"] == SHA, "CAMERA_APPROVAL_REVIEW_MISMATCH"
    approvals = [IntegrationApproval.model_validate(a) for a in provided["grants"]]
    assert len(approvals) == 3 and {a.action.value for a in approvals} == {
        "SESSION_OPEN",
        "INVOKE_TOOL",
        "TERMINATE_AGENT",
    }, "CAMERA_APPROVAL_COVERAGE"
    for a in approvals:
        assert a.review_sha256 == SHA, "CAMERA_APPROVAL_REVIEW_MISMATCH"
        a.require(a.action, r["scope_sha256"])
    output_contract = s.get("artifact_output_contract")
    output_root = (
        None if inventory_only else verify_helper_output(output_contract, require_empty=True)
    )
    root = Path(s["execution_root"])
    d = DockerCLI(binary="/usr/bin/docker")
    cwd = Path.cwd()
    policy = SimulationResourcePolicy.model_validate(s["resource_policy"])

    def docker(args, timeout=10):
        limit = s["maximum_guest_log_bytes"] if inventory_only and args[0] == "logs" else 1048576
        return d.command(args, cwd=cwd, timeout=timeout, limit=limit)

    def command(key):
        a = s["commands"][key]
        assert a[:3] == ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
        return docker(a[3:])

    def save(name, value):
        with (root / name).open("x") as f:
            json.dump(value, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())

    def digest(p):
        with Path(p).open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    image = json.loads(docker(["image", "inspect", s["image_id"]]).stdout)[0]
    assert (
        image["Id"] == s["image_id"]
        and image["Architecture"] == "amd64"
        and content_hash({"config": image["Config"], "rootfs": image["RootFS"]})
        == s["image_config_and_rootfs_sha256"]
    )
    access = json.loads((REVIEW.parent / "support-access.json").read_text())
    ancestor = next(Path(x) for x in r["bound_files"] if x.endswith("/receipt.json"))
    verify_scope_support_access(
        N(
            support_root=str(REVIEW.parent / "support"),
            support_sha256={
                Path(x).name: h for x, h in r["bound_files"].items() if "/support/" in x
            },
            support_access_sha256=content_hash(access),
            support_ancestor_receipt_path=str(ancestor),
            support_ancestor_receipt_sha256=r["bound_files"][str(ancestor)],
            profile=N(local_runtime=N(image_id=s["image_id"])),
            specification=N(
                security=N(user_id=65532, group_id=65532, read_only_rootfs_compatible=N(value=True))
            ),
        )
    )
    name = s["commands"]["start"][-1]
    before = docker(["ps", "-aq", "--no-trunc"]).stdout.decode().split()
    assert not docker(["ps", "-aq", "--filter", "name=^/" + name + "$"]).stdout.strip()
    assert json.loads((REVIEW.parent / "prepared-ledger.json").read_text())["status"] == "PREPARED"
    sampler = LinuxBuildHostSampler((REVIEW.parent,), observe_oom=True)
    initial = sampler.sample()
    admission = simulation_admission(
        initial, policy, held_ram_bytes=0, affinity=set(os.sched_getaffinity(0))
    )
    assert admission["status"] == "READY_FOR_APPROVAL", admission
    root.mkdir(mode=0o700)
    save(
        "controller-source.json", {"sha256": digest(__file__), "source": Path(__file__).read_text()}
    )
    grants = [a.model_dump(mode="json") for a in approvals]
    save("approvals.json", {"review_sha256": SHA, "grants": grants})
    save(
        "preflight.json",
        {
            "review_sha256": SHA,
            "scope_sha256": r["scope_sha256"],
            "image": image,
            "support_access": access,
            "host": initial.model_dump(mode="json"),
            "admission": admission,
            "existing_container_ids": before,
        },
    )
    save(
        "claim.json",
        {
            "session_id": s["session_id"],
            "run_id": s["run_id"],
            "at": datetime.now(UTC).isoformat(),
            "no_retry": True,
        },
    )
    store = PersistentAttemptAudit(root / "audit.sqlite3")
    obs = BuildObservation(
        sampler.sample,
        policy,
        lambda e: None,
        batch_sink=store,
        finish_storage=store.finish_storage,
    )
    start = time.monotonic()
    deadline = start + s["overall_seconds"]
    cid = None
    pid = 0
    descendants = {}
    critical_receipts = []
    first = None
    secondary = []
    probe = None
    export = None
    counts = {"container_start_attempts": 0, "probe_used": 0, "helper_compiles_used": 0}
    resources = []
    cleanup = {}

    def gate(kind, payload=None):
        grant = next(a for a in approvals if a.action.value == kind)
        grant.require(grant.action, r["scope_sha256"])
        ack = obs.audit.commit_barrier(
            {
                "kind": kind,
                "audit_event_id": s["run_id"] + ":" + kind,
                "audit_class": "CRITICAL",
                "run_id": s["run_id"],
                "scope_sha256": r["scope_sha256"],
                "review_sha256": SHA,
                "payload": payload or {},
            },
            deadline=min(deadline, time.monotonic() + 5),
        )
        critical_receipts.append(ack)

    def inspect():
        x = json.loads(command("inspect").stdout)[0]
        assert (
            x["Id"] == cid
            and x["Image"] == s["image_id"]
            and x["Config"]["Labels"].get("org.adaptive-harness.camera-closure") == s["run_id"]
        ), "CONTAINER_OWNERSHIP_CHANGED"
        return x

    def observe(x):
        nonlocal pid
        pid = x["State"]["Pid"] or pid
        if not x["State"]["Pid"]:
            return
        proc = Path("/proc") / str(pid)
        try:
            cg = next(
                z.split(":", 2)[2]
                for z in (proc / "cgroup").read_text().splitlines()
                if z.startswith("0::")
            )
            base = Path("/sys/fs/cgroup") / cg.lstrip("/")
            values = {}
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
            ]:
                try:
                    values[n] = (base / n).read_text()
                except FileNotFoundError:
                    pass
            resources.append(
                {"monotonic": time.monotonic(), "pid": pid, "cgroup": str(base), "values": values}
            )
            if "memory.current" in values:
                assert int(values["memory.current"]) <= 3221225472, "MEMORY_LIMIT_VIOLATION"
            if "pids.current" in values:
                assert int(values["pids.current"]) <= 128, "PID_LIMIT_VIOLATION"
            if "memory.events" in values:
                assert not any(
                    line.split()[0] in ("oom", "oom_kill") and int(line.split()[1])
                    for line in values["memory.events"].splitlines()
                ), "CONTAINER_OOM"
            stack = [pid]
            while stack:
                p = stack.pop()
                try:
                    st = (Path("/proc") / str(p) / "stat").read_text().rsplit(")", 1)[1].split()
                    descendants[p] = st[19]
                    stack.extend(
                        int(v)
                        for v in (Path("/proc") / str(p) / "task" / str(p) / "children")
                        .read_text()
                        .split()
                    )
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass

    obs.start()
    try:
        assert obs.ready.wait(3), "OBSERVER_NOT_READY"
        obs.check()
        gate("SESSION_OPEN", {"scope_sha256": r["scope_sha256"]})
        gate(
            "INVOKE_TOOL",
            {
                "command_sha256": content_hash(s["commands"]),
                "max_probe": 1,
                "max_helper_compiles": 0 if inventory_only else 1,
            },
        )
        cid = command("create").stdout.decode().strip()
        save("created.json", {"container_id": cid})
        x = inspect()
        save("container-created-inspect.json", x)
        h = x["HostConfig"]
        assert (
            h["NetworkMode"] == "none"
            and h["ReadonlyRootfs"]
            and h["Memory"] == 3221225472
            and h["MemorySwap"] == 3221225472
            and h["PidsLimit"] == 128
            and h["NanoCpus"] == 2000000000
            and h["CpusetCpus"] == "0,1"
            and x["Config"]["User"] == "65532:65532"
        ), "CONTAINER_LIMITS_MISMATCH"
        bindings = {mount["Destination"]: mount for mount in x["Mounts"]}
        expected_mounts = {"/opt/harness"} if inventory_only else {"/opt/harness", "/artifacts"}
        assert set(bindings) == expected_mounts, "UNREVIEWED_BIND_MOUNT"
        assert not bindings["/opt/harness"]["RW"], "SUPPORT_BIND_MODE"
        if not inventory_only:
            assert bindings["/artifacts"]["RW"], "OUTPUT_BIND_MODE"
            assert bindings["/artifacts"]["Source"] == str(output_root), "OUTPUT_BIND_SOURCE"
            verify_helper_output(output_contract, require_empty=True)
        obs.check()
        counts["container_start_attempts"] = 1
        save("start-intent.json", {"counts": counts, "run_id": s["run_id"]})
        command("start")
        running = time.monotonic()
        while True:
            obs.check()
            if time.monotonic() > min(deadline, running + s["container_seconds"]):
                raise TimeoutError("CONTAINER_OR_SESSION_TIMEOUT")
            x = inspect()
            observe(x)
            if not x["State"]["Running"]:
                break
            time.sleep(0.25)
        save("container-final-inspect.json", x)
        logs = command("logs")
        (root / "stdout.log").write_bytes(logs.stdout)
        (root / "stderr.log").write_bytes(logs.stderr)
        probe = json.loads(logs.stdout)
        save("probe.json", probe)
        counts["probe_used"] = 1
        counts["helper_compiles_used"] = int("helper_compile" in probe)
        assert not x["State"]["OOMKilled"], "CONTAINER_OOM"
        assert not probe.get("first_failure"), probe.get("first_failure")
        assert (
            probe["uid"] == 65532
            and probe["architecture"] == "x86_64"
            and not probe["gazebo_started"]
            and not probe["agent_started"]
        ), "PROBE_CONTRACT_MISMATCH"
        assert x["State"]["ExitCode"] == 0, "GUEST_NONZERO_EXIT"
        if inventory_only:
            from adaptive_agent_harness.porting.apt_repository import parse_deb822

            status = probe["dpkg_status"]
            raw = status["raw"].encode("utf-8")
            assert status["actual_guest_file"] and 0 < len(raw) <= 16 * 1024**2
            assert (
                len(raw) == status["bytes"] and hashlib.sha256(raw).hexdigest() == status["sha256"]
            )
            assert counts["helper_compiles_used"] == 0, "UNAPPROVED_HELPER_COMPILE"
            assert parse_deb822(raw), "EMPTY_DPKG_STATUS"
            with (root / "installed-dpkg-status").open("xb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        else:
            assert probe["helper_compile"]["exit_code"] == 0 and probe["helper_elf"]["elf"], (
                "HELPER_COMPILE_OR_ELF_FAILED"
            )
            export = validate_persistent_helper(output_contract, probe["helper_export"])
            linked = probe["persisted_helper_elf"]["shared_resolution"]
            assert linked["exit_code"] == 0 and "not found" not in linked["stdout"], (
                "HELPER_SHARED_LIBRARIES_UNRESOLVED"
            )
            assert probe["helper_entrypoint_probe"]["exit_code"] == 64, (
                "HELPER_ENTRYPOINT_PROBE_FAILED"
            )
            save("helper-export.json", export)
    except BaseException as e:
        first = {
            "type": type(e).__name__,
            "reason": str(e),
            "elapsed_seconds": time.monotonic() - start,
        }
    finally:
        try:
            gate("TERMINATE_AGENT", {"first_failure": first})
        except BaseException as e:
            secondary.append({"stage": "TERMINATE_AUDIT", "reason": str(e)})
        if cid:
            try:
                x = inspect()
                if x["State"]["Running"]:
                    command("stop")
                    x = inspect()
                    if x["State"]["Running"]:
                        command("kill_if_still_owned_and_running")
                        x = inspect()
                assert not x["State"]["Running"], "CLEANUP_STILL_RUNNING"
                if first is None and x["State"]["ExitCode"] != 0:
                    secondary.append({"stage": "GUEST_EXIT", "reason": x["State"]})
                cleanup["stopped"] = True
                cleanup["exit_state"] = x["State"]
                if probe is None:
                    logs = command("logs")
                    (root / "stdout.log").write_bytes(logs.stdout)
                    (root / "stderr.log").write_bytes(logs.stderr)
                command("remove_after_confirmed_stop")
                cleanup["removed"] = True
                live = []
                for p, st in descendants.items():
                    try:
                        if (Path("/proc") / str(p) / "stat").read_text().rsplit(")", 1)[1].split()[
                            19
                        ] == st:
                            live.append(p)
                    except FileNotFoundError:
                        pass
                cleanup["remaining_descendants"] = live
                assert not live, "CLEANUP_DESCENDANTS_REMAIN"
            except BaseException as e:
                secondary.append({"stage": "CLEANUP", "reason": str(e)})
        try:
            after = docker(["ps", "-aq", "--no-trunc"]).stdout.decode().split()
            cleanup["containers_after"] = after
            cleanup["foreign_container_ids_preserved"] = set(before) <= set(after)
            assert cleanup["foreign_container_ids_preserved"], "FOREIGN_CONTAINER_CHANGED"
            assert not docker(
                [
                    "ps",
                    "-aq",
                    "--filter",
                    "label=org.adaptive-harness.camera-closure=" + s["run_id"],
                ]
            ).stdout.strip(), "OWNED_CONTAINER_REMAINS"
            cleanup["owned_remaining"] = 0
        except BaseException as e:
            secondary.append({"stage": "CLEANUP_QUERY", "reason": str(e)})
        observation = obs.finish(min(deadline, time.monotonic() + 5))
        save("observation.json", observation)
        save("container-resources.json", resources)
        if not observation["verified"]:
            secondary.append({"stage": "AUDIT_OR_WATCHDOG", "reason": observation["first_failure"]})
        try:
            verification = verify_attempt_audit(
                root / "audit.sqlite3", observation["audit"]["committed"]
            )
            save("audit-verification.json", verification)
            if export is not None:
                retained = validate_persistent_helper(output_contract, export)
                assert (retained["inode"], retained["device"]) == (
                    export["inode"],
                    export["device"],
                ), "EXPORTED_HELPER_REPLACED_AFTER_CLEANUP"
                save("helper-preserved-after-cleanup.json", retained)
            for path, h in r["bound_files"].items():
                assert digest(path) == h, "BOUND_ARTIFACT_CHANGED"
            afterimage = json.loads(docker(["image", "inspect", s["image_id"]]).stdout)[0]
            assert (
                afterimage["Id"] == image["Id"]
                and content_hash({"config": afterimage["Config"], "rootfs": afterimage["RootFS"]})
                == s["image_config_and_rootfs_sha256"]
            ), "ORIGINAL_IMAGE_CHANGED"
        except BaseException as e:
            secondary.append({"stage": "FINAL_INTEGRITY", "reason": str(e)})
        status = "PENDING_DURABILITY" if first is None and not secondary else "HALTED"
        ledger = {
            "status": status,
            "session_id": s["session_id"],
            "run_id": s["run_id"],
            "scope_sha256": r["scope_sha256"],
            "review_sha256": SHA,
            "counts": counts,
            "critical_receipts": critical_receipts,
            "artifact_output_contract": output_contract,
            "audit_sha256": digest(root / "audit.sqlite3"),
            "elapsed_seconds": time.monotonic() - start,
            "previous_records_modified": False,
            "automatic_retries": 0,
        }
        if inventory_only:
            ledger.update(
                completion_kind="READ_ONLY_INSTALLED_INVENTORY",
                image_id=s["image_id"],
                installed_status_sha256=digest(root / "installed-dpkg-status")
                if (root / "installed-dpkg-status").exists()
                else None,
                probe_sha256=digest(root / "probe.json") if probe else None,
            )
        save("ledger.json", ledger)
        receipt = {
            "status": status,
            "run_id": s["run_id"],
            "session_id": s["session_id"],
            "scope_sha256": r["scope_sha256"],
            "counts": counts,
            "critical_receipts": critical_receipts,
            "artifact_output_contract": output_contract,
            "first_failure": first,
            "secondary_errors": secondary,
            "cleanup": cleanup,
            "helper_export": export,
            "audit": observation["audit"],
            "review_sha256": SHA,
            "ledger_sha256": digest(root / "ledger.json"),
            "audit_sha256": digest(root / "audit.sqlite3"),
            "phase6a": "BLOCKED / INCONCLUSIVE",
        }
        if inventory_only:
            receipt.update(
                {
                    key: ledger[key]
                    for key in (
                        "completion_kind",
                        "image_id",
                        "installed_status_sha256",
                        "probe_sha256",
                    )
                }
            )
        save("receipt.json", receipt)
        restored_ok = False
        restore_evidence = None
        if status == "PENDING_DURABILITY":
            try:
                restore_evidence = verify_camera_completion(root)
                save("separate-process-restore.json", restore_evidence)
                restored_ok = True
            except BaseException as e:
                secondary.append({"stage": "DURABILITY_BARRIER", "reason": str(e)})
        else:
            save(
                "separate-process-restore.json",
                {
                    "verified": False,
                    "reason": "HALTED_NO_SUCCESS_BARRIER",
                    "audit_only": verification if "verification" in locals() else None,
                },
            )
        report = {
            "status": "COMPLETED" if restored_ok else "HALTED",
            "first_failure": first,
            "secondary_errors": secondary,
            "counts": counts,
            "probe": probe,
            "helper_export": export,
            "cleanup": cleanup,
            "observation": observation,
            "separate_process_restore": restored_ok,
            "ledger": ledger,
            "sensor_live_executions": 0,
            "vision_agent_executions": 0,
            "phase6a": "BLOCKED / INCONCLUSIVE",
            "limitations": [
                "No sensor or Agent Live authorized",
                "Synthetic AVI decoder test is not actual camera input",
                "Missing Bridge packages are not installed",
                "No-argument exit64 validates loader/guard only, not Gazebo service or camera operation",
            ],
        }
        report["completion_proof"] = restore_evidence
        report["installed_status_verified"] = bool(inventory_only and restored_ok)
        report["helper_verdicts"] = {
            "HELPER_ARTIFACT_EXPORT_VERIFIED": bool(
                restored_ok and export and export["host_verified"]
            ),
            "HELPER_RUNTIME_VERIFIED": bool(
                restored_ok
                and probe
                and probe.get("helper_entrypoint_probe", {}).get("exit_code") == 64
                and probe.get("persisted_helper_elf", {})
                .get("shared_resolution", {})
                .get("exit_code")
                == 0
            ),
            "runtime_scope": "Shared-library loader and no-argument entrypoint guard only; no Gazebo service or camera operation",
        }
        save("final-report.json", report)
        print(
            json.dumps(
                {
                    "root": str(root),
                    "status": report["status"],
                    "first_failure": first,
                    "secondary_errors": secondary,
                    "counts": counts,
                    "helper_export": export,
                    "cleanup": cleanup,
                    "audit": {
                        k: observation["audit"][k]
                        for k in ["drained", "committed", "pending", "storage_latency_seconds"]
                    },
                }
            )
        )
    return report


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    parser.add_argument("--review-sha256", required=True)
    parser.add_argument("--approvals", type=Path, required=True)
    args = parser.parse_args()
    report = main(args.review, args.review_sha256, args.approvals)
    raise SystemExit(0 if report["status"] == "COMPLETED" else 1)
