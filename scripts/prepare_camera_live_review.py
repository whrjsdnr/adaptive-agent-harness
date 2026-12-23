"""Prepare one exact offline Camera E2E review; never activate or dispatch."""

import argparse
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import CameraMemoryPolicy
from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.camera_live_review import (
    camera_command,
    camera_reader_contract,
    validate_camera_review,
)
from adaptive_agent_harness.porting.camera_runtime import verify_camera_resources
from adaptive_agent_harness.porting.vision_packaging import runtime_source_archive
from adaptive_agent_harness.porting.vision_standalone_review import (
    LOCK_SHA256,
    digest,
    save_once,
    seal_tree,
    stage_member,
    verify_tree,
    write_once,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.vision_standalone import approval_subjects


def prepare(
    root: Path,
    *,
    px4_tmpfs: bool = False,
    camera_memory: bool = False,
    overnight: bool = False,
    nearest_source: bool = False,
    continuation: Path | None = None,
    file_agent_request: dict | None = None,
):
    project = Path.cwd().resolve()
    root = root.absolute()
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700)
    prior = project / "artifacts/phase16-k-integrated-standalone-20261028"
    oldpath = prior / "approval-final/execution-approval-request.json"
    old = json.loads(oldpath.read_bytes())
    reportpath = prior / "standalone-live-final-report.json"
    report = json.loads(reportpath.read_bytes())
    assert report["status"] == "STANDALONE_VISION_AGENT_E2E_VERIFIED"
    assert digest(oldpath.read_bytes()) == report["review_sha256"]
    assert report["session_completion"]["state"] == "COMPLETED"
    runtime = Path(old["scope"]["runtime_root"])
    proof = verify_tree(runtime, old["runtime_manifest"])
    assert proof["files"] == 2599
    scope = dict(old["scope"])
    verify_agent(
        AgentRegistration.model_validate_json(Path(scope["original_manifest"]).read_bytes())
    )
    harness = Path(scope["harness_package"])
    generated = ContainerHarnessBuilder().verify(harness)
    lockpath = Path(scope["static_lock_path"])
    assert digest(lockpath.read_bytes()) == LOCK_SHA256
    oldguest = json.loads(Path(scope["support_root"], "guest-plan.json").read_bytes())
    file_profile = None
    payload_review = payload_plan = payload_preflight = payload_manifest = None
    native_evidence = None
    if file_agent_request is not None:
        from adaptive_agent_harness.contracts.vision_input import CameraFileAgent
        from adaptive_agent_harness.porting.camera_live_review import camera_runtime_rpaths

        if overnight or continuation is not None:
            raise ValueError("FILE_AGENT_EXACT_SINGLE_ATTEMPT_REQUIRED")
        file_profile = CameraFileAgent.model_validate(file_agent_request["profile"])
        if (file_profile.guest_uid, file_profile.guest_gid) != (
            os.getuid(),
            os.getgid(),
        ):
            raise ValueError("FILE_AGENT_PRIVATE_PAYLOAD_OWNER_REQUIRED")
        payload_review_path = Path(file_agent_request["payload_review_path"]).absolute()
        payload_review = json.loads(payload_review_path.read_bytes())
        payload_plan = json.loads((payload_review_path.parent / "payload-plan.json").read_bytes())
        payload_preflight = json.loads(
            (payload_review_path.parent / "source-preflight.json").read_bytes()
        )
        payload_manifest = {
            r["path"]: {"sha256": r["sha256"], "bytes": r["bytes"], "mode": r["mode"]}
            for r in payload_plan["members"]
            if r["disposition"] == "KEEP"
        }
        native_evidence = file_agent_request["native_evidence"]
        absent_search_paths = sorted(
            {
                part
                for row in native_evidence
                for kind in ("rpath", "runpath")
                for value in row[kind]
                for part in value.split(":")
                if part.startswith("/")
            }
        )
        camera_runtime_rpaths(
            native_evidence, payload_manifest, absolute_absent_paths=absent_search_paths
        )
    readinesspath = project / "artifacts/phase16-j-camera-readiness-20261028/readiness-plan.json"
    readiness = json.loads(readinesspath.read_bytes())
    resource_root = Path(readiness["resource_root"])
    resources = (
        readiness["camera_model"]["files_sha256"]
        if "camera_model" in readiness
        else readiness["camera"]["files_sha256"]
    )
    verify_camera_resources(resource_root, resources)
    helper = Path(readiness["helper"]["path"])
    helper_raw = helper.read_bytes()
    assert digest(helper_raw) == "bea88f6b3cb2742c70565126fe8c6882f4c4aa74deba47395ddc5d4cc1038257"
    support = root / "support"
    support.mkdir()
    inventory = {}

    def add(name, raw):
        inventory[name] = stage_member(support, name, raw, digest(raw))

    for name in ("vision_standalone_guest.py", "vision_dependency_guest.py"):
        add(name, (project / "scripts" / name).read_bytes())
    add("aah-runtime.zip", runtime_source_archive(project))
    add(
        "simulation_supervisor_base.py",
        (project / "tests/fixtures/px4_simulation/supervisor.py").read_bytes(),
    )
    add("zones.json", (harness / "agent/data/zones.json").read_bytes())
    # Nested mounts each have an existing regular target; no Docker socket/project RW mount.
    add("gz-camera", helper_raw)
    add("gz", helper_raw)
    add(
        "camera-live-entry.py",
        b'import sys\nfrom adaptive_agent_harness.runtime.camera_live import supervisor, worker\nif __name__ == "__main__":\n    raise SystemExit({"supervisor": supervisor, "worker": worker}[sys.argv[1]]())\n',
    )
    aliasdir = root / "executables"
    aliasdir.mkdir(mode=0o755)
    alias = aliasdir / "gz"
    write_once(alias, helper_raw, 0o555)
    aliasdir.chmod(0o555)
    session = str(uuid4())
    now = datetime.now(UTC)
    continuation_files = {}
    previous_policy = previous_state = None
    if continuation is not None:
        from adaptive_agent_harness.runtime.camera_live_session import (
            CameraGoalSessionPolicy,
            CameraLiveAuthority,
        )

        prior_review = continuation.absolute() / "execution-approval-request.json"
        prior_data = json.loads(prior_review.read_bytes())
        prior_exec = Path(prior_data["scope"]["execution_root"])
        previous_policy = CameraGoalSessionPolicy.model_validate_json(
            (prior_exec / "session-policy.json").read_bytes()
        )
        obj = CameraLiveAuthority.__new__(CameraLiveAuthority)
        obj.path, obj.policy = prior_exec / "session.sqlite", previous_policy
        obj.db = sqlite3.connect("file:" + str(obj.path) + "?mode=ro", uri=True)
        try:
            previous_state = obj.snapshot()
        finally:
            obj.close()
        assert (
            previous_state["halted"]
            and not previous_state["pending"]
            and previous_state["used"] == 2
        )
        assert previous_state["events"][-1]["reason"] == "CFR_CLOCK_CONTRACT_SCOPE_CHANGE_REQUIRED"
        assert now < previous_policy.expires_at
        assert nearest_source
        overnight = True
        for path in [
            prior_review,
            prior_exec / "session-policy.json",
            prior_exec / "session.sqlite",
            prior_exec / "scope-finalization/receipt.json",
        ]:
            continuation_files[str(path)] = digest(path.read_bytes())
    capture_policy = dict(readiness["vision_policy"])
    if nearest_source:
        capture_policy.update(
            sampling="NEAREST_SOURCE",
            maximum_cfr_jitter_ns=20_000_000,
            maximum_source_interval_ns=40_000_000,
        )
        from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy

        VisionFilePolicy.model_validate(capture_policy)
    profile = {
        "workload_id": session,
        "timeout_seconds": 220,
        "cleanup_seconds": 10,
        "network": "SINGLE_CONTAINER_LOOPBACK",
        "flight_control": False,
        "image_id": scope["image_id"],
    }
    plan = {
        "protocol": "CAMERA_VISION_GUEST_V1",
        "execution_enabled": True,
        "authority": "HOST_EXACT_GRANTS_REQUIRED; plan alone grants nothing",
        "session_id": session,
        "image_id": scope["image_id"],
        "camera_instance": "x500_mono_cam_0",
        "simulation_profile": profile,
        "profile_sha256": content_hash(profile),
        "resource_policy": scope["resource_policy"],
        "capture_policy": capture_policy,
        "runtime_files": old["runtime_manifest"],
        "support_files": dict(inventory),
        "versions": oldguest["versions"],
        "native_paths": oldguest["native_paths"],
        "mount_helper_path": "/opt/harness/vision_dependency_guest.py",
        "mount_helper_sha256": inventory["vision_dependency_guest.py"]["sha256"],
        "agent_manifest": oldguest["agent_files"],
        "agent_files": {n: r["sha256"] for n, r in oldguest["agent_files"].items()},
        "zones_sha256": inventory["zones.json"]["sha256"],
        "output_columns": oldguest["output_columns"],
        "agent_timeout_seconds": 60,
        "verify_avi_before_agent": True,
        "camera_runtime_storage": True,
        "px4_tmpfs_bytes": 1048576 if px4_tmpfs else 0,
        "resource_manifest": {
            n: {"sha256": sha, "bytes": (resource_root / n).stat().st_size}
            for n, sha in resources.items()
        },
        "reader_contract": camera_reader_contract(),
        "selected_topics": None,
        "discovery": "actual scoped model graph and native Image/CameraInfo required; no SDF topic fallback",
    }
    if file_profile is not None:
        registration_path = Path(file_agent_request["registration_path"]).absolute()
        registration = AgentRegistration.model_validate_json(registration_path.read_bytes())
        verify_agent(registration)
        source_root = Path(file_agent_request["harness_package"]) / "agent"
        plan.update(
            file_agent=file_profile.model_dump(mode="json"),
            agent_files=dict(file_profile.binding.source_files),
            agent_manifest={
                name: {"sha256": sha, "bytes": (source_root / name).stat().st_size}
                for name, sha in file_profile.binding.source_files.items()
            },
            agent_runtime_files=payload_manifest,
            agent_model_files=file_agent_request["model_mount_files"],
            native_paths=[
                "/opt/agent-runtime/" + name for name in file_agent_request["loader_paths"]
            ],
            native_absent_search_paths=absent_search_paths,
        )
    add("camera-live-plan.json", (json.dumps(plan, indent=2) + "\n").encode())
    seal_tree(support)
    verify_tree(support, inventory)
    image = json.loads((prior / "approval-final/execution/preflight.json").read_bytes())["image"]
    env = dict(row.split("=", 1) for row in image["Config"]["Env"])
    env.update(
        {
            "PYTHONPATH": "/opt/vision-runtime:/opt/harness/aah-runtime.zip:"
            + env["PYTHONPATH"]
            + ":/opt/ros/jazzy/opt/gz_transport_vendor/lib/python:/opt/ros/jazzy/opt/gz_msgs_vendor/lib/python",
            "LD_LIBRARY_PATH": env["LD_LIBRARY_PATH"]
            + ":/opt/vision-runtime/opencv_contrib_python.libs:/usr/local/lib/python3.12/dist-packages/pillow.libs",
            "PATH": "/opt/harness:" + env["PATH"],
            "PX4_SYS_AUTOSTART": "4010",
            "PX4_SIM_MODEL": "gz_x500_mono_cam",
            "GZ_PARTITION": "aah_" + session.replace("-", ""),
            "GZ_IP": "127.0.0.1",
            "ROS_LOCALHOST_ONLY": "1",
            "ROS_DOMAIN_ID": "42",
            "ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST",
            "PYTHONSAFEPATH": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "HOME": "/work",
            "TMPDIR": "/work/tmp",
            "MPLCONFIGDIR": "/work/mpl",
            "MPLBACKEND": "Agg",
            "LP_NUM_THREADS": "2",
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "MESA_SHADER_CACHE_DISABLE": "true",
        }
    )
    for key in ("probe_attempts", "agent_attempts"):
        scope.pop(key, None)
    scope.update(
        protocol="CAMERA_VISION_E2E_DEV_TEST_V1",
        implementation_sha256=implementation_hash(),
        session_id=session,
        created_at=now.isoformat(),
        expires_at=(now + timedelta(hours=24)).isoformat(),
        px4_tmpfs_bytes=1048576 if px4_tmpfs else 0,
        session_seconds=21600 if overnight else 1800,
        camera_attempts=13 if continuation is not None else 15 if overnight else 3,
        reader_contract=camera_reader_contract(),
        container_seconds=240,
        agent_process_seconds=60,
        support_root=str(support),
        support_manifest_sha256=content_hash(inventory),
        execution_root=str(root / "execution"),
        ledger_path=str(root / "execution/session.sqlite"),
        results_sqlite=str(root / "execution/results.sqlite"),
        mounts={
            str(runtime): "/opt/vision-runtime",
            str(support): "/opt/harness",
            str(harness / "agent"): "/opt/agent",
            str(helper): "/opt/harness/gz-camera",
            str(alias): "/opt/harness/gz",
        },
        environment=env,
        resource_root=str(resource_root),
        resource_files=resources,
        storage={
            **readiness["storage"],
            "work_tmpfs_bytes": 64 * 1024**2,
            "px4_control_tmpfs_bytes": 1048576 if px4_tmpfs else 0,
            "readonly_payload_bytes": proof["bytes"],
            "shm_bytes": 64 * 1024**2,
            "stdout_capture_limit_bytes": 16 * 1024**2,
        },
        agent_argv=[
            "/usr/bin/python3",
            "-B",
            "/opt/agent/src/main.py",
            "--source",
            "/work/input/input.avi",
            "--zones",
            "/opt/harness/zones.json",
            "--no-display",
            "--duration",
            "0",
            "--mode",
            "baseline",
            "--output-dir",
            "/work/results",
        ],
    )
    if file_profile is not None:
        scope.update(
            project_root=str(project),
            file_agent=file_profile.model_dump(mode="json"),
            harness_id=str(file_agent_request["specification"]["harness_id"]),
            agent_id=str(registration.analysis.agent_id),
            original_manifest=str(registration_path),
            harness_package=str(Path(file_agent_request["harness_package"]).absolute()),
            agent_source_root=str(source_root),
            agent_argv=list(file_profile.binding.argv),
            camera_attempts=1,
            agent_runtime_root=payload_review["scope"]["output"],
            agent_payload_completion=str(
                Path(payload_review["scope"]["execution_root"]) / "completion.json"
            ),
            agent_payload_owner=payload_review["scope"]["uid_gid"],
            model_mount_files=file_agent_request["model_mount_files"],
            agent_runtime_policy={
                "protocol": "EXACT_CAMERA_FILE_AGENT_RUNTIME_V1",
                "content_files": payload_preflight["content_blockers"],
                "native_files": payload_preflight["native"],
                "native_rpath_evidence_sha256": content_hash(native_evidence),
                "runtime_manifest_sha256": content_hash(payload_manifest),
                "host_trust_store_changed": False,
                "absolute_absent_search_paths": absent_search_paths,
            },
        )
        scope["mounts"] = {
            source: target for source, target in scope["mounts"].items() if target != "/opt/agent"
        }
        scope["mounts"].update(
            {
                str(source_root): "/opt/agent",
                scope["agent_runtime_root"]: "/opt/agent-runtime",
            }
        )
        if file_profile.binding.model_files:
            scope["mounts"][file_profile.binding.model_root] = "/opt/agent/models"
        env.update(
            PYTHONPATH="/opt/agent-runtime:" + env["PYTHONPATH"],
            LD_LIBRARY_PATH="/opt/agent-runtime/opencv_python.libs:" + env["LD_LIBRARY_PATH"],
            YOLO_AUTOINSTALL="false",
            YOLO_CONFIG_DIR="/work/yolo",
            PYTHONPYCACHEPREFIX="/work/pycache",
        )
    assert content_hash(image) == scope["image_inspect_sha256"]
    bound = {
        str(p): digest(p.read_bytes())
        for p in [
            oldpath,
            reportpath,
            lockpath,
            readinesspath,
            Path(scope["original_manifest"]),
            harness / "manifest.json",
            project / "scripts/prepare_camera_live_review.py",
            project / "scripts/run_vision_integrated_review.py",
            project / "scripts/vision_standalone_guest.py",
            project / "scripts/vision_dependency_guest.py",
            project / "tests/fixtures/px4_simulation/supervisor.py",
            *[
                project / "src/adaptive_agent_harness" / n
                for n in (
                    "porting/camera_e2e.py",
                    "porting/camera_live_review.py",
                    "runtime/camera_live.py",
                    "runtime/camera_live_session.py",
                    "runtime/vision_camera.py",
                )
            ],
        ]
    }
    if file_profile is not None:
        for path in (
            registration_path,
            payload_review_path,
            payload_review_path.parent / "payload-plan.json",
            payload_review_path.parent / "source-preflight.json",
        ):
            bound[str(path)] = digest(path.read_bytes())
    executables = {}
    for path in (helper, alias):
        st = path.lstat()
        executables[str(path)] = {
            "sha256": digest(path.read_bytes()),
            "identity": [
                st.st_ino,
                st.st_dev,
                st.st_uid,
                st.st_gid,
                st.st_mode & 0o777,
                st.st_nlink,
            ],
        }
    scope["commands_sha256"] = content_hash({"camera": camera_command(scope)})
    if overnight:
        scope["goal_delegation"] = "CAMERA_E2E_6H_15_V1"
        scope["goal"] = "CAMERA_AGENT_E2E_VERIFIED"
        scope["ordinary_recovery"] = (
            "Root-cause revision + relevant regression + Preflight before retry; failed dispatches consume budget; no protection/ownership/Mount/content/resource expansion"
        )
        scope["stop_conditions"] = [
            "goal_verified",
            "21600seconds",
            "15attempts",
            "protective_halt",
            "scope_change_required",
        ]
    if nearest_source:
        scope["camera_cfr_sampling"] = capture_policy
        scope["source_timestamp_contract"] = (
            "Original stamps/pixels retained; nearest unique real frame, no interpolation/duplication; target AVI30FPS; source jitter<=20ms, source gap<=40ms"
        )
    if previous_policy is not None:
        scope["goal_delegation"] = "CAMERA_E2E_6H_CONTINUATION_13_V1"
        scope["goal_deadline"] = previous_policy.expires_at.isoformat()
        scope["expires_at"] = previous_policy.expires_at.isoformat()
        scope["prior_used_attempts"] = 2
        scope["prior_session_id"] = str(previous_policy.session_id)
        scope["prior_ledger_head"] = previous_state["head"]
        scope["stop_conditions"] = [
            "goal_verified",
            "original_goal_deadline",
            "13new_attempts_plus2prior",
            "protective_halt",
            "scope_change_required",
        ]
        bound.update(continuation_files)
    if camera_memory:
        scope["camera_memory_policy"] = CameraMemoryPolicy().model_dump(mode="json")
        scope["memory_diagnostics"] = (
            "read-only host meminfo/PSI totals and daemon RSS/cgroup; no hard daemon limit claim"
        )
    scope["policy_sha256"] = content_hash(
        {
            "resources": scope["resource_policy"],
            "audit": scope["audit_policy"],
            **({"camera_memory": scope["camera_memory_policy"]} if camera_memory else {}),
            **({"camera_cfr_sampling": scope["camera_cfr_sampling"]} if nearest_source else {}),
        }
    )
    environment = content_hash(scope)
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "environment_sha256": environment,
        "runtime_manifest": old["runtime_manifest"],
        "support_manifest": inventory,
        "executables": executables,
        "bound_files": bound,
        "commands": {"camera": camera_command(scope)},
        "authorization_subjects": approval_subjects(scope),
        "local_reuse_approval_targets": old["local_reuse_approval_targets"],
        "content_approval": {
            **old["content_approval"],
            "status": "REQUESTED",
            "environment_sha256": environment,
        },
        "prior_evidence": {
            "standalone": digest(reportpath.read_bytes()),
            "helper": digest(helper_raw),
            "runtime": proof,
            "generated_harness": str(generated.harness_id),
        },
        "network_contract": "One container; private network namespace, lo only, GZ partition bound to session, ROS localhost/domain42; no host ports or external requests",
        "completion_contract": [
            "actual GZ scoped topics/types/publishers",
            "native Image and CameraInfo receipt",
            "one-way observed topic bridge",
            "actual ROS endpoints/headers and correlated native payload",
            "existing Adapter 120 timestamped frames; no interpolation or duplication",
            "actual captured AVI decode vs all adapted frame hashes",
            "strict pins and original MOG2 CLI",
            "host Collector, output hashes",
            "Audit COMMIT/Queue0/checkpoint",
            "independent SQLite/Receipt/Ledger restore",
            "owned cleanup before final gate",
        ],
        "remaining_unknowns": [
            "world-clock RTF and exact Bridge internal callback duration not instrumented",
            "root cause of recurring ROS delivery gaps; no DDS drop counter yet",
            "30FPS source with4ms physics step may fail unchanged1ms CFR gate",
            "bounded consumer thread performance under2CPU remains Live-unverified",
            "headless camera rendering within2CPU/3GiB",
            "actual topics/encoding/frame/QoS/FPS",
            "camera capture and Agent processing",
            "physical zone meaning and detection quality",
        ],
        "execution_instructions": "After explicit approval, supply exact four IntegrationApproval grants, environment-bound CredentialContentApproval, and exact payload_reuse object in a local authorization JSON; set AAH_CAMERA_REVIEW_PATH, AAH_CAMERA_REVIEW_SHA256, AAH_CAMERA_AUTHORIZATION and run scripts/run_vision_integrated_review.py. No offline grant issued.",
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    if file_profile is not None:
        review.update(
            status="BLOCKED_NOT_REQUESTED",
            blocking_gates=[
                "NEW_PAYLOAD_MATERIALIZATION_AND_RECEIPT_REQUIRED",
                "NEW_EXACT_CAMERA_CONTENT_RPATH_LOADER_AND_AGENT_EXECUTION_APPROVAL_REQUIRED",
            ],
            file_agent_harness=file_agent_request["specification"],
            agent_payload_plan=payload_plan,
            agent_runtime_manifest=payload_manifest,
            agent_source_preflight=payload_preflight,
            agent_native_rpath_evidence=native_evidence,
        )
        review["completion_contract"][6] = (
            "exact FILE_CLI source/model/version contract and declared frame subset"
        )
    target = root / "execution-approval-request.json"
    save_once(target, review)
    sha = digest(target.read_bytes())
    validate_camera_review(target, sha, require_agent_payload=file_profile is None)
    save_once(
        root / "preparation-result.json",
        {
            "review": str(target),
            "sha256": sha,
            "execution_authority": False,
            "new_execution_counts": {"Docker": 0, "network": 0, "Agent": 0},
            "runtime_files_reused": proof["files"],
            "pandas_files": 396,
            "original_image_Config_accepted": False,
            "DATA_FIT": "UNKNOWN",
        },
    )
    return {"review": str(target), "sha256": sha}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--px4-tmpfs",
        action="store_true",
        help="Propose new exact1MiB noexec /tmp mount; requires new approval",
    )
    parser.add_argument(
        "--camera-memory",
        action="store_true",
        help="Propose newly approved Camera-only full PSI duration guard; no Managed change",
    )
    parser.add_argument(
        "--overnight",
        action="store_true",
        help="Propose new exact6hour/15attempt Camera goal session; requires explicit SHA approval",
    )
    parser.add_argument(
        "--nearest-source",
        action="store_true",
        help="Propose timestamp-preserving nearest-source CFR selection with20ms jitter/40ms source gap",
    )
    parser.add_argument(
        "--continue-from",
        type=Path,
        help="Bind the prior scope-HALTED overnight review; retain original deadline and subtract2attempts",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            prepare(
                args.output,
                px4_tmpfs=args.px4_tmpfs,
                camera_memory=args.camera_memory,
                overnight=args.overnight,
                nearest_source=args.nearest_source,
                continuation=args.continue_from,
            ),
            indent=2,
        )
    )
