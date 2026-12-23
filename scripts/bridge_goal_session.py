"""Prepare or consume one bounded personal Bridge goal delegation; never auto-approve."""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts.prepare_bridge_config_review import prepare_config
from scripts.prepare_bridge_runtime_review import save, sha, validate_review

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.build_session import BridgeGoalSessionScope
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeGoalWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
    DockerLoadMemoryPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.build_session import BridgeGoalAuthority
from adaptive_agent_harness.porting.local_oci import bind_existing_local_base

MUTABLE = (
    "scripts/bridge_runtime_guest.py",
    "scripts/run_bridge_runtime_review.py",
    "src/adaptive_agent_harness/porting/local_oci.py",
)


def revision(scope):
    return content_hash({p: sha(Path(p)) for p in scope.mutable_files})


def prepare_goal(root, archive_proof=None, load_artifact_proof=None):
    project = Path.cwd()
    root = root.absolute()
    root.mkdir(mode=0o700)
    previous = (
        project / "artifacts/phase16-i-derived-config-recovery-20261028/review-final/execution"
    )
    parent = {
        str(p): sha(p)
        for p in previous.rglob("*")
        if p.is_file() and not p.name.startswith(".tmp-") and not p.name.endswith(("-shm", "-wal"))
    }
    mutable = tuple(str(project / p) for p in MUTABLE)
    immutable = {
        str(p): sha(p)
        for p in (project / "src/adaptive_agent_harness").rglob("*.py")
        if str(p) not in mutable
    }
    immutable.update(
        {str(p): sha(p) for p in (project / "scripts").glob("*.py") if str(p) not in mutable}
    )
    for p in [
        project / "AGENTS.md",
        Path(__file__).absolute(),
        project / "scripts/prepare_bridge_config_review.py",
        project / "scripts/prepare_bridge_runtime_review.py",
        project / "scripts/bridge_stream_export.py",
    ]:
        immutable[str(p)] = sha(p)
    if archive_proof is not None:
        archive_proof = archive_proof.absolute()
        proof = json.loads(archive_proof.read_bytes())
        if not proof.get("archive_graph_verified"):
            raise ValueError("BRIDGE_GOAL_FULL_ARCHIVE_GRAPH_REQUIRED")
        immutable[str(archive_proof)] = sha(archive_proof)
    if load_artifact_proof is not None:
        load_artifact_proof = load_artifact_proof.absolute()
        proof = json.loads(load_artifact_proof.read_bytes())
        if not proof.get("prepared_load_artifact") or not proof.get("archive_graph_verified"):
            raise ValueError("BRIDGE_GOAL_VERIFIED_LOAD_ARTIFACT_REQUIRED")
        immutable[str(load_artifact_proof)] = sha(load_artifact_proof)
        prior = Path(proof["archive"]).parent
        parent.update(
            {
                str(p): sha(p)
                for p in prior.rglob("*")
                if p.is_file()
                and p.stat().st_size <= 64 * 1024**2
                and not p.name.endswith(("-shm", "-wal"))
            }
        )
    scope = BridgeGoalSessionScope(
        project_root=str(project),
        output_root=str(root),
        source_image_id="sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc",
        base_image_id="sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b",
        lock_sha256="072a34d13dc6040428fda5f480958876496892f7f98f868d85d6723e5bbeda6a",
        expires_at=datetime.now(UTC) + timedelta(hours=24),
        input_archive_proof=str(archive_proof) if archive_proof else None,
        input_load_artifact_proof=str(load_artifact_proof) if load_artifact_proof else None,
        load_memory_policy=DockerLoadMemoryPolicy() if load_artifact_proof else None,
        max_exports=0 if archive_proof else 5,
        immutable_files=immutable,
        mutable_files=mutable,
        parent_records=parent,
    )
    data = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope.model_dump(mode="json"),
        "audit_durability_policy": DevTestAuditDurabilityPolicy().model_dump(mode="json"),
        "execution_plan": [
            "One source export via pinned local Engine GET, 2MiB/s, 16MiB fsync/cache return, <=2GiB; no external HTTP",
            "Verify full OCI graph into new owned layout; cache only completed verified source layout after a clean settled attempt",
            "Private reflink or bounded-copy fork; exact Base config repair; preserve source layers and all old images",
            "New OCI load and one readonly network-none ABI probe; no installation, camera, PX4 or Agent execution",
            "Critical 5s/Operational recovery15s/finalizer30s WAL/FULL; durable barriers and full receipt restoration",
            "Pessimistic reserve of one image and one probe slot per attempt; failures count, pending never reset",
            "New rationale, changed implementation revision and current regression required before another ordinary-error attempt",
            "Protection stop or unknown failure HALTs master; no automatic renewal; prior failures untouched",
        ],
        "approvals": [
            IntegrationApproval(
                action=a,
                subject_sha256=content_hash(scope.model_dump(mode="json")),
                approved_by="USER_APPROVAL_REQUIRED",
                expires_at=scope.expires_at,
            ).model_dump(mode="json")
            for a in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
        ],
    }
    if load_artifact_proof:
        data["execution_plan"][:4] = [
            "Zero Export/install/config rewrite/pack; reverify exact completed Load archive graph read-only",
            "Reuse unchanged repaired Config/Manifest/layers/tag; reject pre-existing target tag; preserve all old images",
            "New Load-only full PSI >10 warning, >=3s and >=3 samples stop; >=20 immediate, some>20 immediate; all other Balanced protections retained",
            "Record visible dockerd/containerd/docker RSS+Swap+identity+cgroup+I/O; no daemon settings/limits changed; one Load then normal image acceptance and ABI",
        ]
    if archive_proof is not None and load_artifact_proof is None:
        data["execution_plan"][0] = (
            "Zero Export; exact pinned full archive graph proof and source identity; source read-only ranges only. No full layer staging or private fork."
        )
        data["execution_plan"][2] = (
            "Metadata-only config/manifest generation; one bounded 2MiB/s output tar with 16MiB incremental fsync/cache return; layers rehashed while packing."
        )
    p = root / "execution-approval-request.json"
    save(p, data)
    print(json.dumps({"review": str(p), "sha256": sha(p), "status": "PREPARED_NO_EXECUTION"}))
    return p


def prepare_attempt(authority, regression_path, rationale):
    scope = authority.scope
    state = authority.snapshot()
    if state["pending"] or state["halted"] or state["completed"]:
        raise ValueError("BRIDGE_GOAL_STOPPED_OR_PENDING")
    path = Path(scope.output_root) / ("attempt-" + str(uuid4()))
    template = prepare_config(path)
    r = json.loads(template.read_bytes())
    s = r["scope"]
    s.update(
        {
            "goal_session_id": str(scope.session_id),
            "goal_review_sha256": authority.review_sha256,
            "audit_durability_policy": DevTestAuditDurabilityPolicy().model_dump(mode="json"),
            "resource_policy": BridgeGoalWatchdogPolicy().model_dump(mode="json"),
            "export_seconds": 1200,
            "minimum_initial_disk_bytes": 16 * 1024**3,
        }
    )
    clock = next(event for event in state["events"] if event["kind"] == "CLOCK")
    remaining = min(
        (authority.deadline - datetime.now(UTC)).total_seconds(),
        scope.session_seconds
        - (datetime.now(UTC) - datetime.fromisoformat(clock["opened_at"])).total_seconds(),
    )
    if remaining < 120:
        raise ValueError("BRIDGE_GOAL_TIME_INSUFFICIENT")
    s["maximum_session_seconds"] = min(2700, int(remaining) - 30)
    s["commands"]["export_source"] = [
        str(Path(scope.project_root) / ".venv/bin/python"),
        "-m",
        "scripts.bridge_stream_export",
        s["source_image_id"],
        str(Path(s["execution_root"]) / "source-image.tar"),
        "--seconds",
        "1200",
    ]
    for result in reversed([x for x in state["events"] if x["kind"] == "RESULT"]):
        # Only our settled attempt paths are eligible. HALTED master was rejected by reserve.
        for earlier in sorted(
            Path(scope.output_root).glob("attempt-*/execution/source-layout-verified.json")
        ):
            receipt = earlier.parent / "receipt.json"
            if receipt.is_file() and sha(receipt) == result["receipt_sha256"]:
                s["existing_source_layout"] = bind_existing_local_base(
                    (earlier.parent / "staged-layout").absolute(),
                    s["source_manifest_digest"],
                    earlier.absolute(),
                )
                break
        if s.get("existing_source_layout"):
            break
    if scope.input_archive_proof:
        s["verified_archive"] = {
            "proof_path": scope.input_archive_proof,
            "proof_sha256": scope.immutable_files[scope.input_archive_proof],
        }
        s["maximum_OCI_exports"] = 0
        s["OCI_IO_bytes_per_second"] = 2 * 1024**2
        s["commands"].pop("export_source", None)
        s["stages"][2] = (
            "Zero Export; verify pinned immutable archive identity and metadata; no layer staging/fork; pack one Load tar with 16MiB fsync/cache return and layer hash checks."
        )
        r["bound_files"][scope.input_archive_proof] = sha(Path(scope.input_archive_proof))
    if scope.input_load_artifact_proof:
        artifact = json.loads(Path(scope.input_load_artifact_proof).read_bytes())
        s["verified_load_artifact"] = {
            "proof_path": scope.input_load_artifact_proof,
            "proof_sha256": scope.immutable_files[scope.input_load_artifact_proof],
        }
        s["load_memory_policy"] = scope.load_memory_policy.model_dump(mode="json")
        s["image_tag"] = artifact["artifact_tag"]
        s["commands"]["load_repaired"][-1] = artifact["archive"]
        s["commands"]["derived_inspect"][-1] = artifact["artifact_tag"]
        s["stages"][2] = (
            "Zero Export/pack/copy; reverify pinned completed repaired archive; Load exact original tag only if absent."
        )
        r["bound_files"][scope.input_load_artifact_proof] = sha(
            Path(scope.input_load_artifact_proof)
        )
    s["commands_sha256"] = content_hash(s["commands"])
    r["scope_sha256"] = content_hash(s)
    # Regenerate only this new, never-executed preparation; old run evidence is untouched.
    template.rename(template.with_name("single-attempt-template-NOT-AUTHORIZED.json"))
    ledger = template.parent / "prepared-ledger.json"
    ledger.rename(ledger.with_name("single-attempt-ledger-NOT-AUTHORIZED.json"))
    save(
        ledger,
        {
            "status": "PREPARED",
            "run_id": s["run_id"],
            "session_id": s["session_id"],
            "scope_sha256": r["scope_sha256"],
            "goal_session_id": str(scope.session_id),
            "attempt_slots_reserved_by_master": True,
        },
    )
    r["bound_files"][str(ledger)] = sha(ledger)
    for f in [
        Path(__file__).absolute(),
        Path(scope.project_root) / "scripts/bridge_stream_export.py",
    ]:
        r["bound_files"][str(f)] = sha(f)
    if s.get("existing_source_layout"):
        r["bound_files"][s["existing_source_layout"]["prior_receipt"]] = s[
            "existing_source_layout"
        ]["prior_receipt_sha256"]
    r["approvals"] = [
        IntegrationApproval(
            action=a,
            subject_sha256=r["scope_sha256"],
            approved_by="GOAL_AUTHORITY_REQUIRED",
            expires_at=datetime.fromisoformat(s["expires_at"]),
        ).model_dump(mode="json")
        for a in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    save(template, r)
    digest = sha(template)
    validate_review(template, digest)
    grants = authority.reserve_attempt(
        template, digest, rationale=rationale, regression_path=regression_path
    )
    grants_path = template.parent / "delegated-grants.json"
    save(
        grants_path,
        {"review_sha256": digest, "goal_review_sha256": authority.review_sha256, "grants": grants},
    )
    return template, digest, grants_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("root", type=Path)
    p.add_argument("--archive-proof", type=Path)
    p.add_argument("--load-artifact-proof", type=Path)
    p = sub.add_parser("attempt")
    p.add_argument("review", type=Path)
    p.add_argument("--sha256", required=True)
    p.add_argument("--approvals", type=Path, required=True)
    p.add_argument("--regression", type=Path, required=True)
    p.add_argument("--rationale", required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare_goal(args.root, args.archive_proof, args.load_artifact_proof)
        return
    given = json.loads(args.approvals.read_bytes())
    assert given["review_sha256"] == args.sha256
    ledger = args.review.parent / "authority.sqlite"
    authority = BridgeGoalAuthority(
        args.review.absolute(), args.sha256, given["grants"], create=not ledger.exists()
    )
    try:
        template, digest, grants = prepare_attempt(authority, args.regression, args.rationale)
        s = json.loads(template.read_bytes())["scope"]
        # The existing controller owns process cleanup, Audit, receipt and SQLite restore.
        from scripts.run_bridge_runtime_review import main as dispatch

        try:
            dispatch(template, digest, grants)
        except BaseException:
            authority.chain._append(
                {"kind": "HALT", "reason": "UNSETTLED_CONTROLLER_OR_PREFLIGHT_FAILURE"}
            )
            raise
        result = authority.settle_attempt(Path(s["execution_root"]))
        if result["status"] == "COMPLETED" and not result["protected_stop"]:
            code = "import json,sys;from pathlib import Path;from adaptive_agent_harness.porting.build_session import restore_bridge_goal_ledger;print(json.dumps(restore_bridge_goal_ledger(Path(sys.argv[1]),sys.argv[2])))"
            try:
                child = subprocess.run(
                    [sys.executable, "-c", code, str(ledger.absolute()), args.sha256],
                    cwd=Path.cwd(),
                    capture_output=True,
                    timeout=30,
                    check=True,
                )
                proof = json.loads(child.stdout)
                save(args.review.parent / ("goal-restore-" + proof["head"] + ".json"), proof)
            except BaseException:
                authority.chain._append(
                    {"kind": "HALT", "reason": "INDEPENDENT_GOAL_RESTORE_FAILED"}
                )
                raise
        print(json.dumps(result))
    finally:
        authority.close()


if __name__ == "__main__":
    main()
