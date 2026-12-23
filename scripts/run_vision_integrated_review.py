"""Exact user-approved Phase16K dispatcher using existing AAH execution primitives."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.user_incubation import AgentRegistration, IncubationProject
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
)
from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder
from adaptive_agent_harness.orchestration.user_incubation import _event, verify_agent
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.porting.vision_results import collect_vision_result
from adaptive_agent_harness.porting.vision_standalone_review import (
    acceptance_gate,
    digest,
    restore_outputs,
    save_once,
    validate_review,
    verify_created_runtime,
    verify_tree,
)
from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.buildx_session import observe_owned_process
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.runtime.oci_io import camera_memory_snapshot
from adaptive_agent_harness.runtime.vision_standalone import (
    VisionStandaloneAuthority,
    VisionStandaloneSessionPolicy,
    require_grants,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

REVIEW_SHA = "430ff650a5141a0e47b3bc71794734792a85ed7886958d1de2a5092890470693"
REVIEW = Path(
    "artifacts/phase16-k-integrated-standalone-20261028/approval-final/execution-approval-request.json"
)

# Camera uses this same host lifecycle, with a separate reviewed policy and grants.
CAMERA = bool(os.environ.get("AAH_CAMERA_REVIEW_PATH"))
EDGE = bool(os.environ.get("AAH_EDGE_REVIEW_PATH"))
ARM64 = bool(os.environ.get("AAH_ARM64_REVIEW_PATH"))
STANDALONE = bool(os.environ.get("AAH_STANDALONE_REVIEW_PATH"))
LIFECYCLE = False
if sum((CAMERA, EDGE, ARM64, STANDALONE)) > 1:
    raise ValueError("MULTIPLE_EXECUTION_CONTEXTS_FORBIDDEN")
if STANDALONE:
    REVIEW = Path(os.environ["AAH_STANDALONE_REVIEW_PATH"]).absolute()
    REVIEW_SHA = os.environ["AAH_STANDALONE_REVIEW_SHA256"]
    if os.environ.get("AAH_CWD_RECOVERY"):
        raise ValueError("STANDALONE_SEALED_COMMAND_REQUIRED")
if CAMERA:
    REVIEW = Path(os.environ["AAH_CAMERA_REVIEW_PATH"]).absolute()
    REVIEW_SHA = os.environ["AAH_CAMERA_REVIEW_SHA256"]
    from adaptive_agent_harness.porting.camera_e2e import (
        camera_acceptance,
        camera_protection_failure,
        validate_camera_journal,
    )
    from adaptive_agent_harness.porting.camera_live_review import (
        validate_camera_review,
        verify_tmpfs_options,
    )
    from adaptive_agent_harness.runtime.camera_live_session import (
        CameraLiveAuthority,
        CameraLiveSessionPolicy,
        camera_session_policy_type,
    )

    VisionStandaloneAuthority = CameraLiveAuthority
    VisionStandaloneSessionPolicy = CameraLiveSessionPolicy

if EDGE:
    from adaptive_agent_harness.porting.edge_validation_review import EdgeDispatchContext

    edge_context = EdgeDispatchContext.from_environment()
    LIFECYCLE = edge_context.protocol in {
        "PHASE17_R2_SCHEDULER_STOP_V1",
        "PHASE17_R4_MID_PROCESSING_STOP_V1",
    }
    REVIEW, REVIEW_SHA = edge_context.path, edge_context.review_sha256
    VisionStandaloneAuthority = edge_context.authority_type()
    VisionStandaloneSessionPolicy = edge_context.policy_type
    validate_review = edge_context.validate

if ARM64:
    from adaptive_agent_harness.runtime.vision_standalone import Arm64VisionStandaloneSessionPolicy

    REVIEW = Path(os.environ["AAH_ARM64_REVIEW_PATH"]).absolute()
    REVIEW_SHA = os.environ["AAH_ARM64_REVIEW_SHA256"]
    VisionStandaloneSessionPolicy = Arm64VisionStandaloneSessionPolicy


def sample_or_confirm_exit(snapshot, sample, reinspect):
    """A running inspect can become stale before procfs/cgroup sampling.

    Only a fresh, ownership-checked exited snapshot resolves that race. Missing
    telemetry for a still-running container remains a resource protection error.
    The caller must still validate the final exit, journal and resource evidence.
    """
    try:
        sample(snapshot)
    except FileNotFoundError as exc:
        final = reinspect()
        if final["State"]["Running"] or final["State"]["Pid"]:
            raise RuntimeError("RESOURCE_CGROUP_OBSERVATION_MISSING") from exc
        return final
    return None


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def host_sampler(root):
    # This shared sampler measures host PSI/RAM and output-disk free space.
    # It never invokes BuildKit. Its disk roots must be absolute existing directories.
    return LinuxBuildHostSampler((root.absolute(),), observe_oom=True)


def storage_guard_revision(raw):
    old = 'total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file())'
    new = 'total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file() and not p.is_relative_to("/work/input"))'
    text = raw.decode()
    if text.count(old) != 1:
        raise ValueError("STORAGE_GUARD_REVISION_CONTEXT_CHANGED")
    patched = text.replace(old, new)
    compile(patched, "vision_standalone_guest.py", "exec")
    return patched.encode()


def guest_revision_command(argv, review):
    source = Path(review["scope"]["support_root"]) / "vision_standalone_guest.py"
    baseline = source.read_bytes()
    assert digest(baseline) == review["support_manifest"]["vision_standalone_guest.py"]["sha256"]
    patched = storage_guard_revision(baseline)
    if os.environ.get("AAH_CWD_RECOVERY") == "1":
        old_cwd = 'argv, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
        if "process = MeasuredChild.from_agent_plan(" in patched.decode():
            old_cwd = old_cwd.replace("argv,", "plan,")
        new_cwd = old_cwd.replace('cwd="/opt/agent"', 'cwd="/work"')
        assert patched.decode().count(old_cwd) == 1
        patched = patched.decode().replace(old_cwd, new_cwd).encode()
    # Preserve the immutable support Artifact and exact existing Mount. Only the
    # AAH verifier expression is revised; the original Agent is neither read as
    # code here nor patched. Python source/patch hashes are retained in Receipt.
    old = 'total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file())'
    new = 'total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file() and not p.is_relative_to("/work/input"))'
    bootstrap = (
        "import pathlib,hashlib; p=pathlib.Path('/opt/vision-support/vision_standalone_guest.py'); "
        "raw=p.read_bytes(); assert hashlib.sha256(raw).hexdigest()=="
        + repr(digest(baseline))
        + "; "
        "source=raw.decode(); assert source.count(" + repr(old) + ")==1; "
        "source=source.replace("
        + repr(old)
        + ","
        + repr(new)
        + "); "
        + (
            "source=source.replace(" + repr(old_cwd) + "," + repr(new_cwd) + "); "
            if os.environ.get("AAH_CWD_RECOVERY") == "1"
            else ""
        )
        + "assert hashlib.sha256(source.encode()).hexdigest()=="
        + repr(digest(patched))
        + "; "
        "exec(compile(source,str(p),'exec'),{'__name__':'__main__','__file__':str(p)})"
    )
    result = list(argv)
    index = result.index(review["scope"]["image_id"])
    result[index + 1 :] = ["-B", "-c", bootstrap, *result[index + 3 :]]
    return result, {
        "baseline_guest_sha256": digest(baseline),
        "patched_guest_sha256": digest(patched),
        "diff": {"before": old, "after": new},
        "reason": "Read-only sealed input is not charged to writable tmpfs; input+work remains <=64MiB",
        "original_support_and_payload_bytes_unchanged": True,
    }


def active_review(path):
    if EDGE:
        return edge_context.validate(path, REVIEW_SHA, fresh=False)
    assert sha(path) == REVIEW_SHA, "APPROVAL_REVIEW_CHANGED"
    review = json.loads(path.read_bytes())
    assert datetime.now(UTC) < datetime.fromisoformat(review["scope"]["expires_at"])
    for name, expected in review["bound_files"].items():
        assert sha(Path(name)) == expected, "INTEGRITY_BOUND_FILE_CHANGED"
    verify_tree(Path(review["scope"]["runtime_root"]), review["runtime_manifest"])
    verify_tree(Path(review["scope"]["support_root"]), review["support_manifest"])
    return review


def verify_final_audit(observed):
    """Audit completion is independent of a protected host-resource verdict.

    A resource failure still HALTs the session. It must not fabricate an Audit
    drain failure when the Writer actually COMMITted, drained and checkpointed.
    """
    audit = observed["audit"]
    if (
        audit.get("error") is not None
        or not audit.get("thread_stopped")
        or not audit.get("delivery_complete")
        or audit.get("pending") != 0
        or type(audit.get("enqueued")) is not int
        or type(audit.get("committed")) is not int
        or audit.get("enqueued", -1) < 0
        or audit.get("enqueued") != audit.get("committed")
        or audit.get("failed_records")
        or audit.get("rejected", 0)
        or audit.get("uncommitted_events")
    ):
        raise ValueError("AUDIT_DRAIN_FAILED")
    if not (audit.get("storage_finalization") or {}).get("verified"):
        raise ValueError("AUDIT_CHECKPOINT_FAILED")


def protected_attempt_failure(failures, observed):
    """Any host observer protection failure remains a HALT, independently of Audit."""
    return bool(observed.get("first_failure")) or any(
        word in str(failures).upper()
        for word in ("OOM", "RESOURCE", "AUDIT", "CLEANUP", "OWNERSHIP", "INTEGRITY")
    )


def camera_dispatch_counts(root, ledger, outcomes):
    """Reservations consume budget even when interrupted before journal creation."""
    starts = list((root / "commands").glob("*-start-camera.json"))
    started = any(json.loads(path.read_bytes()).get("exit_code") == 0 for path in starts)
    return {
        "reserved_cumulative": sum(
            e["kind"] == "RESERVE" and e.get("phase") == "camera" for e in ledger["events"]
        ),
        "started_this_attempt": int(started),
        "completed_outcomes_this_attempt": sum(o["phase"] == "camera" for o in outcomes),
    }


def completion_journal_digest(root, ledger):
    """Complete the settled Journal, independently bound to the final Receipt.

    RESULT already commits the phase Journal before the final Receipt exists.
    The independent restore binds that Receipt, outputs and Ledger; passing its
    different digest to Authority.complete incorrectly compares two artifacts.
    """
    receipt = json.loads((root / "receipt.json").read_bytes())
    restored = json.loads((root / "independent-restore.json").read_bytes())
    if receipt["failures"] or restored["exit_code"] != 0:
        raise ValueError("COMPLETION_RESTORE_REQUIRED")
    proof = json.loads(restored["stdout"])
    if proof["receipt_sha256"] != sha(root / "receipt.json"):
        raise ValueError("COMPLETION_RECEIPT_CHANGED")
    outcome = receipt["outcomes"][-1]
    result = [e for e in ledger["events"] if e["kind"] == "RESULT"][-1]
    journal_sha = sha(root / (outcome["phase"] + "-journal.json"))
    if (
        result.get("accepted") is not True
        or result["run_id"] != outcome["run_id"]
        or result["phase"] != outcome["phase"]
        or outcome["exit_code"] != 0
        or result["receipt_sha256"] != journal_sha
        or outcome["journal_sha256"] != journal_sha
        or not ledger["chain_verified"]
        or receipt["ledger_head"] != ledger["head"]
    ):
        raise ValueError("COMPLETION_JOURNAL_BINDING")
    return journal_sha


def checkpoint_receipt(root):
    receipt = json.loads((root / "receipt.json").read_bytes())
    s = json.loads(REVIEW.read_bytes())["scope"]
    registration = AgentRegistration.model_validate_json(Path(s["original_manifest"]).read_bytes())
    state = IncubationProject(
        session_id=UUID(s["session_id"]),
        project_root=str(Path.cwd()),
        workspace_root=str(root),
        objective="Actual Vision attempt receipt and outputs; no inferred execution success",
        agent=registration,
        artifacts={"receipt.json": sha(root / "receipt.json")},
    )
    # Reuse the SessionEvent literal contract; a domain-specific arbitrary kind is invalid.
    state = _event(state, "TOOL_RESULT", receipt)
    with SQLiteHarnessStateStore(root / "results.sqlite") as store:
        store.save(state, operation="CHECKPOINT")
    with sqlite3.connect(root / "results.sqlite") as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute(
            "CREATE TABLE vision_execution_results(run_id TEXT PRIMARY KEY,agent_id TEXT NOT NULL,harness_id TEXT NOT NULL,payload TEXT NOT NULL,receipt_sha256 TEXT NOT NULL)"
        )
        result_run = receipt["outcomes"][-1]["run_id"] if receipt["outcomes"] else s["session_id"]
        db.execute(
            "INSERT INTO vision_execution_results VALUES(?,?,?,?,?)",
            (
                result_run,
                s["agent_id"],
                s["harness_id"],
                json.dumps(receipt, sort_keys=True),
                sha(root / "receipt.json"),
            ),
        )
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def restore(root):
    receipt = json.loads((root / "receipt.json").read_bytes())
    policy_type = (
        camera_session_policy_type(json.loads(REVIEW.read_bytes())["scope"])
        if CAMERA
        else VisionStandaloneSessionPolicy
    )
    policy = policy_type.model_validate_json((root / "session-policy.json").read_bytes())
    obj = VisionStandaloneAuthority.__new__(VisionStandaloneAuthority)
    obj.path, obj.policy = (
        Path(receipt.get("session_ledger_path", str(root / "session.sqlite"))),
        policy,
    )
    obj.db = sqlite3.connect("file:" + str(obj.path) + "?mode=ro", uri=True)
    try:
        ledger = obj.snapshot()
    finally:
        obj.close()
    audit = verify_attempt_audit(root / "audit.sqlite3", receipt["audit"]["committed"])
    if receipt.get("camera_evidence") is not None:
        assert sha(root / "camera-evidence.json") == receipt["camera_evidence_sha256"]
        assert (
            json.loads((root / "camera-evidence.json").read_bytes()) == receipt["camera_evidence"]
        )
    if receipt.get("scheduler_stop") is not None:
        from adaptive_agent_harness.orchestration.scheduler_lifecycle import (
            restore_stop_checkpoints,
        )
        from adaptive_agent_harness.runtime.scheduler_lifecycle import validate_stop_evidence

        assert sha(root / "scheduler-stop.json") == receipt["scheduler_stop_sha256"]
        assert json.loads((root / "scheduler-stop.json").read_bytes()) == receipt["scheduler_stop"]
        (outcome,) = receipt["outcomes"]
        assert sha(root / "agent-journal.json") == outcome["journal_sha256"]
        journal = json.loads((root / "agent-journal.json").read_bytes())
        assert validate_stop_evidence(journal["records"]) == receipt["scheduler_stop"]["stop"]
        restore_stop_checkpoints(receipt["scheduler_stop"])
    if receipt.get("partial_result") is not None:
        from adaptive_agent_harness.porting.interrupted_results import verify_interrupted_result

        assert sha(root / "partial-result.json") == receipt["partial_result_sha256"]
        plan = json.loads(
            Path(
                json.loads(REVIEW.read_bytes())["scope"]["support_root"], "guest-plan.json"
            ).read_bytes()
        )
        assert (
            receipt["partial_result"]["processed_frames"]
            == receipt["scheduler_stop"]["stop"]["agent"]["processing_frames_before_stop"]
        )
        assert not receipt["partial_result"]["completed_result_accepted"]
        assert (
            receipt["scheduler_stop"]["stop"]["processing"]["source_sha256"]
            == plan["mid_processing"]["pipeline_sha256"]
        )
        verify_interrupted_result(
            root / "outputs/agent_partial",
            receipt["partial_result"],
            columns=plan["output_columns"],
        )
    with SQLiteHarnessStateStore(root / "results.sqlite", read_only=True) as store:
        state = store.load()
        assert state and state.artifacts["receipt.json"] == sha(root / "receipt.json")
        assert state.session_id == policy.session_id
    with sqlite3.connect("file:" + str(root / "results.sqlite") + "?mode=ro", uri=True) as db:
        rows = db.execute("SELECT payload FROM vision_execution_results").fetchall()
        assert len(rows) == 1 and json.loads(rows[0][0]) == receipt
    for name, expected in receipt["output_files"].items():
        assert sha(root / "outputs" / name) == expected
    assert receipt["ledger_head"] == ledger["head"] or receipt["ledger_head"] in [
        row[0]
        for row in sqlite3.connect("file:" + str(obj.path) + "?mode=ro", uri=True).execute(
            "SELECT digest FROM events"
        )
    ]
    assert receipt["audit_sha256"] == sha(root / "audit.sqlite3")
    return {
        "read_only": True,
        "ledger": ledger,
        "audit": audit,
        "state_sha256": content_hash(state.model_dump(mode="json")),
        "receipt_sha256": sha(root / "receipt.json"),
        "output_files": len(receipt["output_files"]),
    }


def main(*, progress=None):
    project = Path.cwd()
    review_path = REVIEW.absolute()
    initial_review = json.loads(review_path.read_bytes())
    session_root = Path(initial_review["scope"]["execution_root"])
    resuming = session_root.exists()
    if CAMERA and "file_agent" in initial_review["scope"] and resuming:
        raise ValueError("CAMERA_FILE_AGENT_FRESH_SINGLE_SESSION_REQUIRED")
    review = (
        validate_camera_review(review_path, REVIEW_SHA, fresh=not resuming)
        if CAMERA
        else active_review(review_path)
        if resuming
        else validate_review(review_path, REVIEW_SHA)
    )
    camera_authorization = None
    if STANDALONE and (
        review["scope"]["protocol"] != "VISION_STANDALONE_INTEGRATED_DEV_TEST_V1"
        or not review["scope"].get("sealed_standalone_execution")
    ):
        raise ValueError("STANDALONE_SEALED_REVIEW_REQUIRED")
    if CAMERA or EDGE or ARM64 or STANDALONE:
        # Explicit external authorization only. Preparing a REQUESTED review is never a grant.
        camera_authorization = json.loads(
            Path(
                os.environ[
                    "AAH_STANDALONE_AUTHORIZATION"
                    if STANDALONE
                    else "AAH_ARM64_AUTHORIZATION"
                    if ARM64
                    else "AAH_EDGE_AUTHORIZATION"
                    if EDGE
                    else "AAH_CAMERA_AUTHORIZATION"
                ]
            ).read_bytes()
        )
        require_grants(review["scope"], REVIEW_SHA, camera_authorization["grants"])
        reuse = camera_authorization["payload_reuse"]
        assert reuse == (
            {
                "approved": True,
                "environment_sha256": review["environment_sha256"],
                "runtime_manifest_sha256": review["scope"]["runtime_manifest_sha256"],
                "architecture": "aarch64",
            }
            if ARM64
            else {
                "approved": True,
                "environment_sha256": review["environment_sha256"],
                "runtime_manifest_sha256": review["scope"]["runtime_manifest_sha256"],
                "files": 2599,
                "pandas_files": 396,
            }
        ), "PAYLOAD_REUSE_APPROVAL_REQUIRED"
    s = review["scope"]
    if ARM64 and (
        resuming or "qemu_runtime" not in s or s["protocol"] != "ARM64_QEMU_STANDALONE_V1"
    ):
        raise ValueError("ARM64_FRESH_EXPLICIT_QEMU_REVIEW_REQUIRED")
    if not ARM64 and "qemu_runtime" in s:
        raise ValueError("ARM64_EXTERNAL_AUTHORIZATION_CONTEXT_REQUIRED")
    policy_type = camera_session_policy_type(s) if CAMERA else VisionStandaloneSessionPolicy
    if resuming:
        original_policy = policy_type.model_validate_json(
            (session_root / "session-policy.json").read_bytes()
        )
        previous_authority = VisionStandaloneAuthority(
            session_root / "session.sqlite", original_policy
        )
        previous = previous_authority.snapshot()
        previous_authority.close()
        assert not previous["halted"] and not previous["completed"] and not previous["pending"], (
            "SESSION_NOT_ACTIVE"
        )
        assert datetime.now(UTC) < original_policy.expires_at, "SESSION_EXPIRED"
        root = session_root / ("attempt-" + str(previous["used"] + 1))
    else:
        root = session_root
    policy = BridgeDirectABIWatchdogPolicy.model_validate(s["resource_policy"])
    durability = DevTestAuditDurabilityPolicy.model_validate(s["audit_policy"])
    sampler = host_sampler(review_path.parent)
    initial = sampler.sample()
    assert BuildPressureGuard(policy).evaluate(initial, initial, initial.monotonic_seconds) is None
    assert initial.available_bytes >= policy.minimum_available_bytes
    assert min(initial.disk_free_bytes.values()) >= policy.minimum_disk_free_bytes
    registration = AgentRegistration.model_validate_json(Path(s["original_manifest"]).read_bytes())
    verify_agent(registration)
    if CAMERA and "file_agent" in s:
        from adaptive_agent_harness.porting.camera_live_review import verify_camera_file_binding

        verify_camera_file_binding(review)
    else:
        ContainerHarnessBuilder().verify(Path(s["harness_package"]))
    client = DockerCLI(binary="/usr/bin/docker")

    def quick(args):
        return client.command(args, cwd=project, timeout=10, limit=4 * 1024**2).stdout

    image = json.loads(quick(["image", "inspect", s["image_id"]]))[0]
    assert content_hash(image) == s["image_inspect_sha256"]
    assert image["Id"] == s["image_id"] and image["Architecture"] == ("arm64" if ARM64 else "amd64")
    daemon = None
    if EDGE or ARM64 or STANDALONE:
        # Whitelist fields: do not persist Docker proxy/registry credentials.
        template = '{"ID":{{json .ID}},"Architecture":{{json .Architecture}},"OSType":{{json .OSType}},"CgroupVersion":{{json .CgroupVersion}},"DockerRootDir":{{json .DockerRootDir}},"NCPU":{{json .NCPU}},"MemTotal":{{json .MemTotal}}}'
        daemon = json.loads(quick(["info", "--format", template]))
        assert (
            daemon["Architecture"] in {"amd64", "x86_64"}
            and daemon["OSType"] == "linux"
            and str(daemon["CgroupVersion"]) == "2"
            and daemon["NCPU"] >= 2
            and daemon["MemTotal"] >= 3 * 1024**3
        ), "RESOURCE_DAEMON_PLATFORM"
        if resuming:
            baseline_daemon = json.loads((session_root / "preflight.json").read_bytes())["daemon"]
            assert daemon == baseline_daemon, "OWNERSHIP_DAEMON_CHANGED"
    foreign = set(quick(["ps", "-aq", "--no-trunc"]).decode().split())
    for argv in review["commands"].values():
        name = argv[argv.index("--name") + 1]
        assert not quick(["ps", "-aq", "--filter", "name=^/" + name + "$"]).strip()
    now = datetime.now(UTC)
    expiry = (
        original_policy.expires_at
        if resuming
        else min(
            now + timedelta(seconds=s["session_seconds"] if CAMERA or EDGE else 1800),
            datetime.fromisoformat(s["expires_at"]),
        )
    )
    grants = (
        []
        if ARM64
        else [
            IntegrationApproval(
                action=action,
                subject_sha256=subject,
                approved_by="EXPLICIT_USER_PHASE16K_INTEGRATED_APPROVAL",
                expires_at=expiry,
                status="APPROVED",
                review_sha256=REVIEW_SHA,
            )
            for action, subject in review["authorization_subjects"].items()
        ]
    )
    if CAMERA or EDGE or ARM64 or STANDALONE:
        grants = [IntegrationApproval.model_validate(g) for g in camera_authorization["grants"]]
    require_grants(s, REVIEW_SHA, [g.model_dump(mode="json") for g in grants])
    content = review["content_approval"]
    content_approval = (
        None
        if ARM64
        else CredentialContentApproval(
            approved_by="EXPLICIT_USER_PHASE16K_PYDANTIC11_EXACT_ENVIRONMENT",
            expires_at=expiry,
            decision="APPROVE",
            review_sha256=content["review_sha256"],
            environment_sha256=review["environment_sha256"],
            risk_acknowledgement="Only the reviewed runtime member and eleven exact findings in this approved DEV_TEST environment",
        )
    )
    if CAMERA or EDGE or ARM64 or STANDALONE:
        content_approval = CredentialContentApproval.model_validate(camera_authorization["content"])
        expiry = min(expiry, *(g.expires_at for g in grants), content_approval.expires_at)
    cr = CredentialContentReview.model_validate(content["review"])
    body = (Path(s["runtime_root"]) / cr.member).read_bytes()
    authorize_packaging_content(
        cr.member,
        body,
        name=cr.distribution,
        version=cr.version,
        wheel_sha256=cr.wheel_sha256,
        runtime_sha256=review["environment_sha256"],
        reviews=(cr,),
        approvals=(content_approval,),
    )
    session_policy = (
        original_policy
        if resuming
        else policy_type(
            project_root=str(project),
            session_id=UUID(s["session_id"]),
            created_at=now,
            expires_at=expiry,
            review_sha256=REVIEW_SHA,
            scope_sha256=content_hash(s),
        )
    )
    root.mkdir(mode=0o700)
    (root / "commands").mkdir(mode=0o700)
    save_once(root / "session-policy.json", session_policy.model_dump(mode="json"))
    save_once(
        root / "grants.json",
        {
            "source": "Explicit user integrated execution approval and resume; unchanged exact review",
            "review_sha256": REVIEW_SHA,
            "grants": [g.model_dump(mode="json") for g in grants],
            "content": content_approval.model_dump(mode="json"),
            "local_payload_reuse": camera_authorization["payload_reuse"]
            if ARM64 or STANDALONE
            else {
                "approved": True,
                "files": 2599,
                "pandas_files": 396,
                "environment_sha256": review["environment_sha256"],
            },
        },
    )
    save_once(
        root / "controller-source.json",
        {"sha256": sha(Path(__file__)), "source": Path(__file__).read_text()},
    )
    save_once(
        root / "preflight.json",
        {
            "host": initial.model_dump(mode="json"),
            "image": image,
            "foreign_containers": sorted(foreign),
            "disk_sampler_root": str(review_path.parent),
            "BuildKit_used": False,
            **({"daemon": daemon} if EDGE or ARM64 or STANDALONE else {}),
            "BuildKit_error_cause": "Relative output Path rejected by shared sampler; normalized to absolute existing output directory; no check disabled",
            "DockerRootDir": quick(["info", "--format", "{{json .DockerRootDir}}"]).decode(),
        },
    )
    authority = VisionStandaloneAuthority(
        session_root / "session.sqlite", session_policy, create=not resuming
    )
    audit_store = PersistentAttemptAudit(root / "audit.sqlite3", durability_policy=durability)
    observation = BuildObservation(
        sampler.sample,
        policy,
        lambda event: None,
        batch_sink=audit_store,
        finish_storage=audit_store.finish_storage,
        durability_policy=durability,
        recover_accepted_on_failure=True,
        batch_window_seconds=1,
        camera_memory_policy=s.get("camera_memory_policy") if CAMERA else None,
        camera_diagnostics=(
            camera_memory_snapshot if CAMERA and s.get("camera_memory_policy") else None
        ),
    )
    if CAMERA and s.get("camera_memory_policy"):
        observation.pressure.set_camera_active(True)
    started = time.monotonic()
    deadline = started + (expiry - now).total_seconds()
    revision = digest(
        Path(__file__).read_bytes()
        + Path(
            s["support_root"], "camera-live-plan.json" if CAMERA else "vision_standalone_guest.py"
        ).read_bytes()
    )
    owned, resources, outcomes, failures, output_files = {}, [], [], [], {}
    count = 0
    pending = None
    observation.start()

    def gate(action, identifier, payload):
        committed = observation.audit.commit_barrier(
            {
                "kind": action,
                "audit_event_id": s["session_id"] + ":" + identifier,
                "audit_class": "CRITICAL",
                "session_id": s["session_id"],
                "review_sha256": REVIEW_SHA,
                "payload": payload,
            },
            deadline=min(deadline, time.monotonic() + 5),
        )
        if progress is not None:
            progress(
                {
                    "stage": action,
                    "session_id": s["session_id"],
                    "audit_committed": True,
                    "progress": "INDETERMINATE",
                }
            )
        return committed

    def command(args, label, *, seconds=10, monitor=True):
        nonlocal count
        count += 1
        stem = root / "commands" / f"{count:04d}-{label}"
        out, err = stem.with_suffix(".stdout"), stem.with_suffix(".stderr")

        def check():
            if out.stat().st_size + err.stat().st_size > 16 * 1024**2:
                raise RuntimeError("INTEGRITY_GUEST_LOG_LIMIT")
            if monitor:
                observation.check()

        with out.open("xb") as stdout, err.open("xb") as stderr:
            proc = subprocess.Popen(
                ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args],
                cwd=project,
                env={"PATH": "/usr/bin:/bin", "HOME": str(root), "LC_ALL": "C.UTF-8"},
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
            proof = observe_owned_process(
                proc,
                deadline=min(deadline, time.monotonic() + seconds)
                if monitor
                else time.monotonic() + seconds,
                cleanup_seconds=5,
                observe=check,
            )
        save_once(
            stem.with_suffix(".json"),
            {
                "argv": args,
                "exit_code": proc.returncode,
                "proof": proof,
                "stdout_sha256": sha(out),
                "stderr_sha256": sha(err),
            },
        )
        if not proof["cleanup_verified"]:
            raise RuntimeError("CLEANUP_DOCKER_COMMAND_PROCESS")
        if proof["first_failure"] or proc.returncode:
            raise RuntimeError(
                label
                + ":"
                + str(proof["first_failure"])
                + ":"
                + err.read_text(errors="replace")[-4096:]
            )
        return out.read_bytes()

    def inspect(name, monitor=True):
        x = json.loads(command(["inspect", name], "inspect", monitor=monitor))[0]
        assert (
            x["Name"] == "/" + name and x["Config"]["Labels"].get("aah.session") == s["session_id"]
        ), "OWNERSHIP_LABEL"
        assert x["Id"] == owned[name], "OWNERSHIP_ID"
        return x

    def sample_container(x, phase):
        pid = x["State"]["Pid"]
        if not pid:
            return
        group = next(
            line.split(":", 2)[2]
            for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        directory = Path("/sys/fs/cgroup") / group.lstrip("/")
        fields = (
            "memory.current",
            "memory.peak",
            "memory.events",
            "memory.stat",
            "memory.pressure",
            "memory.swap.current",
            "cpu.stat",
            "cpu.max",
            "memory.max",
            "memory.swap.max",
            "pids.current",
            "pids.peak",
            "pids.max",
        )
        values = {n: (directory / n).read_text() for n in fields if (directory / n).exists()}
        if values:
            resources.append(
                {
                    "phase": phase,
                    "monotonic": time.monotonic(),
                    "pid": pid,
                    "cgroup": str(directory),
                    "values": values,
                }
            )
            if progress is not None:
                progress(
                    {
                        "stage": phase,
                        "monotonic": resources[-1]["monotonic"],
                        "container_pid": pid,
                        "ram_bytes": int(values["memory.current"]),
                        "ram_peak_bytes": int(values["memory.peak"])
                        if "memory.peak" in values
                        else None,
                        "cpu": values.get("cpu.stat"),
                        "pids": values.get("pids.current"),
                        "fps": None,
                        "latency": None,
                        "scope": "ACTUAL_CONTAINER_CGROUP",
                    }
                )
            assert (
                values["memory.max"].strip() == str(edge_context.ram_bytes if EDGE else 3221225472)
                and values["memory.swap.max"].strip() == "0"
            ), "RESOURCE_CGROUP"
            assert values["pids.max"].strip() == "128" and values["cpu.max"].split() == [
                "200000",
                "100000",
            ], "RESOURCE_CGROUP"
            assert not any(
                int(line.split()[1])
                for line in values["memory.events"].splitlines()
                if line.split()[0] in {"oom", "oom_kill"}
            ), "OOM_CGROUP"

    def remove(name):
        x = inspect(name, False)
        if x["State"]["Running"]:
            command(["stop", "--time", "5", name], "stop-owned", seconds=10, monitor=False)
            x = inspect(name, False)
        assert not x["State"]["Running"] and x["State"]["Pid"] == 0, "CLEANUP_PROCESS_RUNNING"
        command(["rm", name], "remove-owned", monitor=False)

    try:
        gate("SESSION_OPEN", "open", {"scope_sha256": content_hash(s)})
        phases = (
            ("camera",)
            if CAMERA
            else (("probe",) if edge_context.operation == "probe" else ("agent",))
            if EDGE
            else (("agent",) if os.environ.get("AAH_CWD_RECOVERY") == "1" else ("probe", "agent"))
        )
        for phase in phases:
            if CAMERA:
                pending = authority.reserve_camera(
                    rationale="Approved actual camera capture and source-bound Agent contract",
                    revision_sha256=revision,
                )
            elif not EDGE and os.environ.get("AAH_CWD_RECOVERY") == "1":
                baseline_guest = Path(
                    s["support_root"],
                    "camera-live-plan.json" if CAMERA else "vision_standalone_guest.py",
                ).read_bytes()
                before = storage_guard_revision(baseline_guest)
                after = before.replace(
                    b'argv, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True',
                    b'argv, cwd="/work", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True',
                )
                approved_probes = [
                    e
                    for e in authority.snapshot()["events"]
                    if e["kind"] == "RESULT"
                    and e.get("phase") == "probe"
                    and e.get("accepted") is True
                ]
                qualified = [
                    json.loads(p.read_bytes())
                    for p in session_root.rglob("probe-command-revision.json")
                ]
                assert any(
                    p["revision_sha256"] == approved_probes[-1]["revision_sha256"]
                    and p["guest_verifier_revision"]["patched_guest_sha256"] == digest(before)
                    for p in qualified
                ), "ABI_REUSE_SOURCE_NOT_QUALIFIED"
                pending = authority.reserve_cwd_recovery(
                    rationale="Only AAH Agent launch cwd corrected to already approved /work; unchanged ABI/image/Payload/Mount/resources",
                    revision_sha256=revision,
                    probe_revision_sha256=approved_probes[-1]["revision_sha256"],
                    before=before,
                    after=after,
                )
                save_once(
                    root / "abi-reuse-proof.json",
                    {
                        "probe": approved_probes[-1],
                        "before_guest_sha256": digest(before),
                        "after_guest_sha256": digest(after),
                        "source_diff": "AAH subprocess cwd /opt/agent -> /work only; original Agent unmodified",
                    },
                )
            else:
                pending = authority.reserve_phase(
                    phase,
                    rationale="Exact integrated approval; all approved bytes unchanged",
                    revision_sha256=revision,
                )
            gate(
                "INVOKE_TOOL" if phase == "probe" else "EXECUTE_AGENT",
                pending,
                {"phase": phase, "run_id": pending},
            )
            argv = list(review["commands"][phase])
            if resuming and not CAMERA and not EDGE and not STANDALONE:
                # Ordinary dependency-search diagnostic fix: only existing reviewed RO libraries.
                # No file, Mount, package, image, UID, security flag or resource changes.
                inherited = dict(v.split("=", 1) for v in image["Config"]["Env"]).get(
                    "LD_LIBRARY_PATH", ""
                )
                paths = [
                    "/opt/vision-runtime/opencv_contrib_python.libs",
                    "/usr/local/lib/python3.12/dist-packages/pillow.libs",
                ]
                library_path = ":".join([p for p in [inherited, *paths] if p])
                argv[1:1] = ["--env", "LD_LIBRARY_PATH=" + library_path]
                argv, guest_patch = guest_revision_command(argv, review)
                save_once(
                    root / (phase + "-command-revision.json"),
                    {
                        "rationale": "Standalone ldd private-library context and AAH tmpfs accounting correction; protected scopes unchanged",
                        "guest_verifier_revision": guest_patch,
                        "baseline_argv_sha256": content_hash(review["commands"][phase]),
                        "argv": argv,
                        "revision_sha256": revision,
                        "protected_scope_unchanged": True,
                    },
                )
            name = argv[argv.index("--name") + 1]
            cid = command(argv, "create-" + phase).decode().strip()
            owned[name] = cid
            x = inspect(name)
            h = x["HostConfig"]
            if EDGE:
                assert h.get("CgroupnsMode") == "private", "RESOURCE_CGROUP_NAMESPACE"
            if CAMERA:
                verify_tmpfs_options(h.get("Tmpfs") or {}, s)
            verify_created_runtime(
                x,
                s,
                ram_bytes=edge_context.ram_bytes if EDGE else 3221225472,
                entrypoint=s["qemu_runtime"]["emulator"] if ARM64 else "/usr/bin/python3",
            )
            save_once(root / (phase + "-created.json"), x)
            scheduled_stop = None
            if LIFECYCLE and phase == "agent":
                from adaptive_agent_harness.orchestration.scheduler_lifecycle import (
                    ScheduledStopTrial,
                )
                from adaptive_agent_harness.runtime.scheduler_lifecycle import (
                    validate_stop_evidence,
                )

                def confirm_stop(name=name, phase=phase, pending=pending):
                    final = inspect(name)
                    if final["State"]["Running"] or final["State"]["Pid"]:
                        raise RuntimeError("CLEANUP_LIFECYCLE_STILL_RUNNING")
                    raw_logs = command(["logs", name], "stop-evidence")
                    journal = [
                        json.loads(line)
                        for line in raw_logs.decode().splitlines()
                        if line.startswith("{")
                    ]
                    stopped = validate_stop_evidence(journal)
                    if not any(
                        row.get("stage") == "guest-cleanup" and row.get("status") == "PASS"
                        for row in journal
                    ):
                        raise RuntimeError("CLEANUP_LIFECYCLE_GUEST_DRAIN_MISSING")
                    if not resources:
                        raise RuntimeError("RESOURCE_LIFECYCLE_CGROUP_NOT_OBSERVED")
                    for sample in resources:
                        if sample["phase"] == phase:
                            procs = Path(sample["cgroup"]) / "cgroup.procs"
                            if procs.exists() and procs.read_text().strip():
                                raise RuntimeError("CLEANUP_LIFECYCLE_CGROUP_NOT_EMPTY")
                    gate("TOOL_RESULT", pending + ":stop-confirmed", stopped)
                    return stopped

                def stop_owned(name=name):
                    if not inspect(name)["State"]["Running"]:
                        raise ValueError("LIFECYCLE_STOP_WINDOW_MISSED")
                    # The old image Config is not accepted; never inherit its StopSignal.
                    command(["kill", "--signal", "SIGTERM", name], "scheduler-sigterm")
                    until = time.monotonic() + 3
                    while inspect(name)["State"]["Running"]:
                        observation.check()
                        if time.monotonic() >= until:
                            raise TimeoutError("CLEANUP_LIFECYCLE_SIGTERM_TIMEOUT")
                        time.sleep(0.02)

                scheduled_stop = ScheduledStopTrial(
                    s["harness_id"],
                    pending,
                    start=lambda name=name: command(["start", name], "start-agent"),
                    stop=stop_owned,
                    confirm=confirm_stop,
                )

                def before_start(snapshot, pending=pending):
                    save_once(root / "scheduler-before-start.json", snapshot)
                    gate("TOOL_RESULT", pending + ":before-start", snapshot)

                scheduled_stop.start(before_start)
            else:
                command(["start", name], "start-" + phase)
            phase_deadline = min(deadline, time.monotonic() + s["container_seconds"])
            while True:
                observation.check()
                x = inspect(name)
                if not x["State"]["Running"]:
                    break
                finished = sample_or_confirm_exit(
                    x,
                    lambda state, phase=phase: sample_container(state, phase),
                    lambda name=name: inspect(name),
                )
                if finished is not None:
                    x = finished
                    break
                if scheduled_stop is not None and scheduled_stop.proof is None:
                    recent = command(["logs", name], "stop-readiness")
                    if any(
                        row.get("stage")
                        == (
                            "scheduler-processing-progress"
                            if s.get("stop_contract", {}).get("trigger")
                            == "OBSERVED_FRAME_PROGRESS"
                            else "scheduler-agent-started"
                        )
                        and row.get("status") == "PASS"
                        for row in (
                            json.loads(line)
                            for line in recent.decode().splitlines()
                            if line.startswith("{")
                        )
                    ):
                        gate("TOOL_RESULT", pending + ":stop-request", {"signal": "SIGTERM"})

                        def before_stop(snapshot, pending=pending):
                            save_once(root / "scheduler-before-stop.json", snapshot)
                            gate("TOOL_RESULT", pending + ":before-stop", snapshot)

                        stop_proof = scheduled_stop.stop(before_stop)
                        save_once(root / "scheduler-stop.json", stop_proof)
                if time.monotonic() >= phase_deadline:
                    raise TimeoutError("RESOURCE_CONTAINER_TIMEOUT")
                time.sleep(0.02 if scheduled_stop is not None else 0.2)
            save_once(root / (phase + "-finished.json"), x)
            raw = command(["logs", name], "logs-" + phase)
            save_once(
                root / (phase + "-journal.json"),
                {
                    "records": [
                        json.loads(line)
                        for line in raw.decode().splitlines()
                        if line.startswith("{")
                    ],
                    "container_exit_code": x["State"]["ExitCode"],
                    **(
                        {
                            "host_created_sha256": sha(root / (phase + "-created.json")),
                            "host_finished_sha256": sha(root / (phase + "-finished.json")),
                            "executed_argv_sha256": content_hash(argv),
                        }
                        if EDGE
                        else {}
                    ),
                },
            )
            records = json.loads((root / (phase + "-journal.json")).read_bytes())["records"]
            outcomes.append(
                {
                    "run_id": pending,
                    "phase": phase,
                    "exit_code": x["State"]["ExitCode"],
                    "journal_sha256": sha(root / (phase + "-journal.json")),
                }
            )
            if x["State"]["OOMKilled"]:
                raise RuntimeError("OOM_CONTAINER")
            if EDGE:
                from adaptive_agent_harness.porting.edge_validation_results import (
                    guest_protection_failure,
                )

                error_logs = sorted((root / "commands").glob("*-logs-" + phase + ".stderr"))
                protective = guest_protection_failure(
                    records,
                    error_logs[-1].read_text(errors="replace")[-4096:] if error_logs else "",
                )
                if protective:
                    raise RuntimeError(protective)
            if CAMERA:
                protective = camera_protection_failure(records)
                if protective:
                    raise RuntimeError(protective)
            if x["State"]["ExitCode"] != 0:
                error_logs = sorted((root / "commands").glob("*-logs-" + phase + ".stderr"))
                raise RuntimeError(
                    "GUEST_"
                    + phase
                    + "_EXIT:"
                    + str(x["State"]["ExitCode"])
                    + ":"
                    + (error_logs[-1].read_text(errors="replace")[-4096:] if error_logs else "")
                )
            stages = {row.get("stage"): row for row in records}
            required_stages = (
                "runtime-bytes",
                "agent-bytes",
                "imports-mounts",
                "versions",
                "dynamic-loader",
                "schema",
                "decoder",
                "guest-cleanup",
            )
            if CAMERA:
                required_stages = (
                    *required_stages[:-2],
                    "camera-model-bytes",
                    "camera-helper-bytes",
                )
            if CAMERA and s.get("px4_tmpfs_bytes"):
                required_stages = (*required_stages, "px4-lock-mount")
            if CAMERA and "file_agent" in s:
                required_stages = (*required_stages, "agent-runtime-bytes", "agent-model-bytes")
            for stage in required_stages:
                assert stages.get(stage, {}).get("status") == "PASS", "MISSING_STAGE:" + stage
            if LIFECYCLE and phase == "agent":
                from adaptive_agent_harness.runtime.scheduler_lifecycle import (
                    validate_stop_evidence,
                )

                validate_stop_evidence(records)
                assert scheduled_stop.proof is not None, "LIFECYCLE_HOST_STOP_NOT_OBSERVED"
                if s["protocol"] == "PHASE17_R4_MID_PROCESSING_STOP_V1":
                    from adaptive_agent_harness.porting.interrupted_results import (
                        verify_interrupted_result,
                    )

                    restored = restore_outputs(
                        root / "outputs", [r for r in records if r.get("stage") == "output-file"]
                    )
                    output_files = restored["files"]
                    partial = [
                        r["result"] for r in records if r.get("stage") == "scheduler-partial-result"
                    ]
                    assert len(partial) == 1, "MID_PARTIAL_RESULT_MISSING"
                    plan = json.loads(Path(s["support_root"], "guest-plan.json").read_bytes())
                    assert (
                        partial[0]["processed_frames"]
                        == scheduled_stop.proof["agent"]["processing_frames_before_stop"]
                    )
                    assert not partial[0]["completed_result_accepted"]
                    assert (
                        scheduled_stop.proof["processing"]["source_sha256"]
                        == plan["mid_processing"]["pipeline_sha256"]
                    )
                    verify_interrupted_result(
                        root / "outputs/agent_partial", partial[0], columns=plan["output_columns"]
                    )
                    save_once(root / "partial-result.json", partial[0])
            if phase in {"agent", "camera"} and not LIFECYCLE:
                if CAMERA:
                    camera_evidence = validate_camera_journal(
                        records, file_agent=s.get("file_agent")
                    )
                    save_once(root / "camera-evidence.json", camera_evidence)
                else:
                    assert stages.get("real-agent", {}).get("status") == "PASS"
                restored = restore_outputs(
                    root / "outputs", [row for row in records if row.get("stage") == "output-file"]
                )
                output_files = restored["files"]
                plan = json.loads(
                    Path(
                        s["support_root"], "camera-live-plan.json" if CAMERA else "guest-plan.json"
                    ).read_bytes()
                )
                if CAMERA and "file_agent" in s:
                    from adaptive_agent_harness.porting.vision_results import (
                        collect_camera_file_result,
                    )

                    result = collect_camera_file_result(
                        root / "outputs",
                        s["file_agent"],
                        captured_frames=camera_evidence["camera"]["adapter"]["frames"],
                    )
                    if result != camera_evidence["camera"]["output"]:
                        raise ValueError("CAMERA_HOST_COLLECTOR_RESULT_MISMATCH")
                else:
                    runs = list((root / "outputs/runs").iterdir())
                    assert len(runs) == 1
                    result = collect_vision_result(
                        runs[0],
                        expected_video_sha256=camera_evidence["camera"]["input_SHA256"]
                        if CAMERA
                        else plan["input_sha256"],
                        expected_frames=120,
                        columns={k: tuple(v) for k, v in plan["output_columns"].items()},
                    )
                save_once(root / "collector.json", result)
            gate("PHASE_COMPLETE", pending + ":complete", outcomes[-1])
            authority.settle_phase(pending, sha(root / (phase + "-journal.json")), accepted=True)
            pending = None
            remove(name)
            save_once(
                root / (phase + "-cleanup.json"),
                {"container_removed": cid, "owned_processes_remaining": 0},
            )
        gate("EXECUTION_COMPLETED", "execution-completed", {"outcomes": outcomes})
    except BaseException as exc:
        failures.append({"stage": "EXECUTION", "type": type(exc).__name__, "reason": str(exc)})
        print(json.dumps({"first_failure": failures[-1]}), flush=True)
    finally:
        try:
            gate("TERMINATE_AGENT", "terminate", {"owned": owned})
        except BaseException as exc:
            failures.append({"stage": "TERMINATE_AUDIT", "reason": str(exc)})
        for name, _cid in owned.items():
            try:
                matches = (
                    command(
                        ["ps", "-aq", "--filter", "name=^/" + name + "$"],
                        "cleanup-find",
                        monitor=False,
                    )
                    .decode()
                    .split()
                )
                if matches:
                    remove(name)
                assert not command(
                    ["ps", "-aq", "--filter", "name=^/" + name + "$"],
                    "cleanup-confirm",
                    monitor=False,
                ).strip()
            except BaseException as exc:
                failures.append({"stage": "CLEANUP", "reason": str(exc)})
        try:
            after = set(
                command(["ps", "-aq", "--no-trunc"], "postflight-containers", monitor=False)
                .decode()
                .split()
            )
            assert foreign <= after and not (set(owned.values()) & after), (
                "CLEANUP_FOREIGN_OR_OWNED"
            )
            current = json.loads(
                command(["image", "inspect", s["image_id"]], "postflight-image", monitor=False)
            )[0]
            assert content_hash(current) == s["image_inspect_sha256"], "INTEGRITY_IMAGE_CHANGED"
        except BaseException as exc:
            failures.append({"stage": "POSTFLIGHT", "reason": str(exc)})
        observed = observation.finish(time.monotonic() + 30)
        save_once(root / "observation.json", observed)
        save_once(root / "container-resources.json", {"samples": resources})
        try:
            verify_final_audit(observed)
            audit_proof = verify_attempt_audit(
                root / "audit.sqlite3", observed["audit"]["committed"]
            )
        except BaseException as exc:
            failures.append({"stage": "AUDIT", "reason": str(exc)})
            audit_proof = None
        if pending:
            save_once(root / "failure.json", {"failures": failures})
            authority.settle_phase(
                pending,
                sha(root / "failure.json"),
                accepted=False,
                safety_failure="PROTECTIVE_STOP"
                if protected_attempt_failure(failures, observed)
                else None,
            )
        elif failures and not authority.snapshot()["halted"]:
            authority._append({"kind": "HALT", "reason": "FINALIZATION_FAILURE"})
        ledger = authority.snapshot()
        save_once(root / "ledger-snapshot.json", ledger)
        receipt = {
            "status": ("HALTED" if ledger["halted"] else "FAILED_RETRYABLE")
            if failures
            else "PENDING_INDEPENDENT_RESTORE",
            "session_ledger_path": str(session_root / "session.sqlite"),
            "review_sha256": REVIEW_SHA,
            "session_id": s["session_id"],
            "Agent_id": s["agent_id"],
            "Harness_id": s["harness_id"],
            "input_sha256": (
                json.loads((root / "camera-evidence.json").read_bytes())["camera"]["input_SHA256"]
                if CAMERA and (root / "camera-evidence.json").exists()
                else None
                if CAMERA
                else json.loads(Path(s["support_root"], "guest-plan.json").read_bytes())[
                    "input_sha256"
                ]
            ),
            "outcomes": outcomes,
            **(
                {
                    "partial_result": json.loads((root / "partial-result.json").read_bytes()),
                    "partial_result_sha256": sha(root / "partial-result.json"),
                }
                if (root / "partial-result.json").exists()
                else {}
            ),
            **(
                {
                    "scheduler_stop": json.loads((root / "scheduler-stop.json").read_bytes()),
                    "scheduler_stop_sha256": sha(root / "scheduler-stop.json"),
                }
                if LIFECYCLE and (root / "scheduler-stop.json").exists()
                else {}
            ),
            "camera_evidence": (
                json.loads((root / "camera-evidence.json").read_bytes())
                if CAMERA and (root / "camera-evidence.json").exists()
                else None
            ),
            "camera_evidence_sha256": (
                sha(root / "camera-evidence.json")
                if CAMERA and (root / "camera-evidence.json").exists()
                else None
            ),
            "failures": failures,
            "output_files": output_files,
            "resources": "container-resources.json",
            "audit": observed["audit"],
            "audit_proof": audit_proof,
            "audit_sha256": sha(root / "audit.sqlite3"),
            "ledger_head": ledger["head"],
            "elapsed_seconds": time.monotonic() - started,
            "Phase6A": "BLOCKED / INCONCLUSIVE",
        }
        save_once(root / "receipt.json", receipt)
        checkpoint_receipt(root)
        authority.close()
    child = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).absolute()), "--restore", str(root)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=dict(os.environ),
    )
    save_once(
        root / "independent-restore.json",
        {"exit_code": child.returncode, "stdout": child.stdout, "stderr": child.stderr},
    )
    if child.returncode:
        authority = VisionStandaloneAuthority(session_root / "session.sqlite", session_policy)
        try:
            if not authority.snapshot()["halted"]:
                authority._append({"kind": "HALT", "reason": "AUDIT_INDEPENDENT_RESTORE_FAILED"})
        finally:
            authority.close()
        raise RuntimeError("INDEPENDENT_RESTORE_FAILED:" + child.stderr)
    result = {
        "status": receipt["status"],
        "counts": {
            "probe": sum(o["phase"] == "probe" for o in outcomes),
            "agent": (
                int(
                    bool(
                        json.loads((root / "camera-evidence.json").read_bytes())["camera"].get(
                            "agent_exit_code"
                        )
                        is not None
                    )
                )
                if CAMERA and (root / "camera-evidence.json").exists()
                else None
                if CAMERA
                else sum(o["phase"] == "agent" for o in outcomes)
            ),
            "camera": camera_dispatch_counts(root, ledger, outcomes)["started_this_attempt"]
            if CAMERA
            else 0,
            "camera_dispatch": camera_dispatch_counts(root, ledger, outcomes) if CAMERA else None,
        },
        "outcomes": outcomes,
        "failures": failures,
        "restore": json.loads(child.stdout),
        "receipt_sha256": sha(root / "receipt.json"),
    }
    if not failures:
        evidence = dict.fromkeys(
            (
                "runtime_dependencies_verified original_agent_verified input_accepted output_schema_valid real_process_exit_zero resource_limits_verified audit_committed queue_drained checkpoint_verified receipt_ledger_match separate_process_restore cleanup_verified output_hashes_verified"
            ).split(),
            True,
        )
        if (not EDGE or edge_context.operation != "probe") and not LIFECYCLE:
            evidence.update(processed_frames=result_collector_frames(root), mock_detection=False)
            if CAMERA and "file_agent" in s:
                collected = json.loads((root / "collector.json").read_bytes())
                evidence.update(
                    processed_frame_indices=collected["processed_frame_indices"],
                    file_agent_sha256=collected["contract_sha256"],
                )
            assert acceptance_gate(evidence, file_agent=s.get("file_agent") if CAMERA else None)
        result["status"] = "STANDALONE_VISION_AGENT_E2E_VERIFIED"
        if EDGE:
            result["status"] = "R1_OPERATION_VERIFIED"
            result["operation"] = edge_context.operation
        if LIFECYCLE:
            result["status"] = (
                "LIFECYCLE_ABI_VERIFIED"
                if edge_context.operation == "probe"
                else "SCHEDULER_LIVE_STOP_VERIFIED"
            )
            if s["protocol"] == "PHASE17_R4_MID_PROCESSING_STOP_V1":
                result["status"] = "SCHEDULER_MID_PROCESSING_STOP_VERIFIED"
                result["PARTIAL_RESULT_HANDLING_VERIFIED"] = True
        if CAMERA:
            camera_evidence = json.loads((root / "camera-evidence.json").read_bytes())["evidence"]
            camera_evidence.update(receipt_audit_sqlite_restored=True, owned_cleanup_verified=True)
            result["DATA_FIT"] = camera_acceptance(camera_evidence, file_agent=s.get("file_agent"))
            assert result["DATA_FIT"]["CAMERA_AGENT_E2E_VERIFIED"]
            result["status"] = "CAMERA_AGENT_E2E_VERIFIED"
            stages = result["DATA_FIT"]
            result["verdicts"] = {
                "GAZEBO_CAMERA_LIVE_VERIFIED": stages["CAMERA_SENSOR_DISCOVERED"]
                and stages["GAZEBO_IMAGE_RECEIVED"],
                "ROS2_CAMERA_BRIDGE_VERIFIED": stages["ROS2_IMAGE_RECEIVED"]
                and camera_evidence["gz_ros_payload_correlated"],
                "SENSOR_ADAPTER_LIVE_VERIFIED": stages["ADAPTER_OUTPUT_VERIFIED"],
                "REAL_VISION_AGENT_CAMERA_INPUT_VERIFIED": stages["REAL_AGENT_INPUT_VERIFIED"],
                "CAMERA_AGENT_E2E_VERIFIED": stages["CAMERA_AGENT_E2E_VERIFIED"],
            }
        if not EDGE:
            authority = VisionStandaloneAuthority(session_root / "session.sqlite", session_policy)
            try:
                authority.complete(completion_journal_digest(root, authority.snapshot()))
            finally:
                authority.close()
    save_once(root / "live-execution-assessment.json", result)
    print(
        json.dumps(
            {"status": result["status"], "counts": result["counts"], "root": str(root)}, indent=2
        )
    )


def result_collector_frames(root):
    return json.loads((root / "collector.json").read_bytes())["frames_processed"]


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--checkpoint-receipt":
        checkpoint_receipt(Path(sys.argv[2]).absolute())
    elif len(sys.argv) == 3 and sys.argv[1] == "--restore":
        print(json.dumps(restore(Path(sys.argv[2]).absolute())))
    else:
        main()
