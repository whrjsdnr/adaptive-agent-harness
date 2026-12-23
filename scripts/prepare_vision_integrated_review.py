"""Seal one integrated local-payload/ABI/real-Agent review; never execute payloads."""

import argparse
import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
)
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.harness import reject_packaging_content
from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.build_backends import verified_members
from adaptive_agent_harness.porting.vision_bindings import verify_static_lock
from adaptive_agent_harness.porting.vision_packaging import (
    runtime_source_archive,
    verify_camera_package,
)
from adaptive_agent_harness.porting.vision_standalone_review import (
    IMAGE,
    LOCK_SHA256,
    SEALED_LIBRARY_PATH,
    digest,
    execution_command,
    save_once,
    seal_tree,
    stage_member,
    validate_review,
    verify_tree,
)
from adaptive_agent_harness.porting.wheel_policy import (
    credential_matches,
    credential_scanner_hash,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.vision_standalone import approval_subjects


def prepare(
    root: Path, *, reuse_runtime: Path | None = None, sealed_execution: bool = False
) -> dict:
    project = Path.cwd()
    root = root.absolute()
    no_symlink_ancestors(root)
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700)  # Exclusive: no old review/ledger/artifact replacement.
    evidence = project / "artifacts/phase16-k-final-dependency-binding-20261028"
    lock_path = evidence / "vision-static-dependency-lock.json"
    lock_proof = verify_static_lock(lock_path, LOCK_SHA256)
    lock = json.loads(lock_path.read_bytes())
    legacy = json.loads(
        (
            project
            / "artifacts/phase16-j-final-vision-probe-20261028/review-final/execution-approval-request.json"
        ).read_bytes()
    )["scope"]["vision_dependencies"]
    old_review = legacy["content_review"]
    inventory, packages, findings = {}, {}, []
    bound = {str(lock_path): LOCK_SHA256}
    if reuse_runtime is None:
        runtime = root / "runtime"
        runtime.mkdir()
    else:
        previous = json.loads(reuse_runtime.read_bytes())
        runtime = Path(previous["scope"]["runtime_root"])
        inventory = previous["runtime_manifest"]
        verify_tree(runtime, inventory)
        packages = previous["local_reuse_approval_targets"]
        findings = previous["content_approval"]["findings"]
        if previous["scope"]["static_lock_sha256"] != LOCK_SHA256:
            raise ValueError("VISION_REUSE_LOCK_CHANGED")
        bound[str(reuse_runtime.absolute())] = digest(reuse_runtime.read_bytes())

    def add(name, version, files, provenance):
        paths = []
        for member, raw in files.items():
            matches = ()
            if Path(member).suffix in {
                ".py",
                ".pyi",
                ".json",
                ".md",
                ".rst",
                ".txt",
                ".h",
                ".hpp",
                ".c",
                ".toml",
                ".cfg",
            }:
                try:
                    reject_packaging_content(member, raw)
                except ValueError:
                    matches = credential_matches(raw)
                    if not matches:
                        raise ValueError("VISION_UNCLASSIFIED_CONTENT_BLOCK:" + member) from None
            if matches:
                if (
                    name != old_review["distribution"]
                    or member != old_review["member"]
                    or digest(raw) != old_review["member_sha256"]
                    or len(matches) != 11
                    or old_review["scanner_sha256"] != credential_scanner_hash()
                ):
                    raise ValueError("VISION_NEW_CONTENT_BLOCK:" + member)
                findings.append(
                    {
                        "package": name,
                        "member": member,
                        "sha256": digest(raw),
                        "matches": [m.model_dump(mode="json") for m in matches],
                        "status": "EXACT_NEW_ENVIRONMENT_APPROVAL_REQUIRED",
                    }
                )
            inventory[member] = stage_member(runtime, member, raw, digest(raw))
            paths.append(member)
        packages[name] = {
            "version": version,
            "files": paths,
            "provenance": provenance,
            "reuse_approved": False,
            "runtime_verified": False,
        }

    if reuse_runtime is None:
        for item in lock["packages"]:
            name = item["name"]
            if name in {
                "contourpy",
                "cycler",
                "fonttools",
                "kiwisolver",
                "pillow",
                "numpy",
                "pyparsing",
                "python-dateutil",
            }:
                continue  # Pinned image files, never extract/copy the OCI layers again.
            if item.get("projection"):
                projection = Path(item["projection"]["path"])
                with zipfile.ZipFile(projection / "runtime.zip") as archive:
                    files = {n: archive.read(n) for n in archive.namelist()}
                add(name, item["version"], files, item["projection"])
            elif item.get("artifact_path"):
                p = Path(item["artifact_path"])
                artifact = WheelArtifact(
                    name=name,
                    version=item["version"],
                    filename=p.name,
                    size_bytes=p.stat().st_size,
                    sha256=item["artifact_sha256"],
                )
                add(
                    name,
                    item["version"],
                    verified_members(p.parent, artifact, limit=128 * 1024**2),
                    {"wheel": str(p), "sha256": artifact.sha256},
                )
            else:
                bp = Path(item["binding_path"])
                binding = json.loads(bp.read_bytes())
                bound[str(bp)] = digest(bp.read_bytes())
                if "artifact" in binding:
                    artifact = WheelArtifact.model_validate(binding["artifact"])
                    p = Path(binding["path"])
                    files = verified_members(p.parent, artifact, limit=128 * 1024**2)
                else:
                    files = {}
                    source = Path(binding["source_root"])
                    for member, row in binding["files"].items():
                        raw, _ = read_regular(source, member, 96 * 1024**2, reject_hardlinks=True)
                        if digest(raw) != row["sha256"] or len(raw) != row["bytes"]:
                            raise ValueError("VISION_LOCAL_SOURCE_CHANGED:" + member)
                        files[member] = raw
                add(
                    name,
                    item["version"],
                    files,
                    {"binding": str(bp), "sha256": item["artifact_sha256"]},
                )
        for row in legacy["wheels"]:
            if row["name"] in packages:
                continue
            p = Path(row["path"])
            artifact = WheelArtifact(
                name=row["name"],
                version=row["version"],
                filename=p.name,
                sha256=row["sha256"],
                size_bytes=row["size_bytes"],
            )
            add(
                row["name"],
                row["version"],
                verified_members(p.parent, artifact, limit=128 * 1024**2),
                {"wheel": str(p), "sha256": row["sha256"]},
            )
        seal_tree(runtime)
    runtime_proof = verify_tree(runtime, inventory)
    old_plan = json.loads(
        (
            project
            / "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/standalone-plan.json"
        ).read_bytes()
    )
    original_manifest = (
        project / "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
    )
    registration = AgentRegistration.model_validate_json(original_manifest.read_bytes())
    verify_agent(registration)
    generated = Path(old_plan["package"])
    generated_manifest = ContainerHarnessBuilder().verify(generated)
    if str(generated_manifest.harness_id) != old_plan["Harness_id"]:
        raise ValueError("VISION_GENERATED_HARNESS_ID")
    package = project / "artifacts/phase16-j-vision-packaging-20261028/final-package/camera-package"
    package_proof = verify_camera_package(package)
    camera_manifest = json.loads((package / "manifest.json").read_bytes())
    binding = json.loads((package / "support/vision-binding.json").read_bytes())
    input_root = project / "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/input"
    input_path = input_root / "input.avi"
    with input_path.open("rb") as stream:
        input_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    if input_sha != "e9fa7ef1a4c79fc54e2ebdcbf060961898e40fefd0b9d63eadebb7689a4d6234":
        raise ValueError("VISION_INPUT_CHANGED")
    support = root / "support"
    support.mkdir()
    support_manifest = {}

    def support_file(name, raw):
        support_manifest[name] = stage_member(support, name, raw, digest(raw))

    for name in ("vision_standalone_guest.py", "vision_dependency_guest.py"):
        raw = (project / "scripts" / name).read_bytes()
        if sealed_execution and name == "vision_standalone_guest.py":
            from scripts.prepare_edge_validation_review import measured_guest

            raw = measured_guest(raw)
        support_file(name, raw)
    # Existing Collector/contracts are bundled without import/startup hooks.
    support_file("aah-runtime.zip", runtime_source_archive(project))
    native_paths = []
    pending_native = []
    for item in lock["packages"]:
        if item.get("binding_path"):
            bp = Path(item["binding_path"])
            b = json.loads(bp.read_bytes())
            for member, row in b["files"].items():
                if row.get("elf") and row["elf"].get("status") != "STATIC_PARSED":
                    path = (
                        "/" + member
                        if member.startswith("usr/")
                        else "/opt/vision-runtime/" + member
                    )
                    pending_native.append(
                        {"package": item["name"], "path": path, "static": row["elf"]}
                    )
                    native_paths.append(path)
    # Validate actual imported roots too; optional test/Tk extensions are not imported.
    for member in inventory:
        if member.endswith(".so") and not member.startswith("matplotlib/backends/_tkagg"):
            native_paths.append("/opt/vision-runtime/" + member)
    versions = {p["name"]: p["version"] for p in lock["packages"]}
    versions.update({n: p["version"] for n, p in packages.items()})
    agent_files = {
        row.path.removeprefix("agent/"): {"sha256": row.sha256, "bytes": row.size_bytes}
        for row in generated_manifest.files
        if row.path.startswith("agent/")
    }
    expected_agent = {
        n.removeprefix("agent/"): row
        for n, row in camera_manifest["files"].items()
        if n.startswith("agent/")
    }
    if (
        any(
            agent_files.get(n, {}).get("sha256") != row["sha256"]
            for n, row in expected_agent.items()
        )
        or set(agent_files) - set(expected_agent) != {"data/zones.json"}
        or agent_files["data/zones.json"]["sha256"] != binding["zones_sha256"]
    ):
        raise ValueError("VISION_GENERATED_ORIGINAL_SOURCE_MISMATCH")
    argv = [
        "/usr/bin/python3",
        "-B",
        "/opt/agent/src/main.py",
        "--source",
        "/work/input/input.avi",
        "--zones",
        "/opt/agent/data/zones.json",
        "--no-display",
        "--duration",
        "0",
        "--mode",
        "baseline",
        "--output-dir",
        "/work/results",
    ]
    # Known sealed fixture is solid RGB(19,83,227); hash full decoded BGR without decoder execution.
    pixel_hash = hashlib.sha256()
    for _ in range(120):
        pixel_hash.update(bytes([227, 83, 19]) * (384 * 288))
    guest = {
        "protocol": "VISION_STANDALONE_GUEST_V1",
        "versions": versions,
        "runtime_files": inventory,
        "mount_helper_sha256": support_manifest["vision_dependency_guest.py"]["sha256"],
        "agent_files": agent_files,
        "input_path": "/work/input/input.avi",
        "input_sha256": input_sha,
        "decoded_bgr_sha256": pixel_hash.hexdigest(),
        "agent_argv": argv,
        "output_columns": binding["output_columns"],
        "native_paths": sorted(set(native_paths)),
    }
    support_file("guest-plan.json", (json.dumps(guest, indent=2) + "\n").encode())
    seal_tree(support)
    verify_tree(support, support_manifest)
    session = str(uuid4())
    now = datetime.now(UTC)
    prior_abi = (
        project
        / "artifacts/phase16-i-abi-contract-recovery-20261028/review-final/execution-approval-request.json"
    )
    prior_image = json.loads(prior_abi.read_bytes())["scope"]
    bound[str(prior_abi)] = digest(prior_abi.read_bytes())
    scope = {
        "protocol": "VISION_STANDALONE_INTEGRATED_DEV_TEST_V1",
        "implementation_sha256": implementation_hash(),
        "mode": "PERSONAL_DEV_TEST",
        "session_id": session,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=24)).isoformat(),
        "session_seconds": 1800,
        "probe_attempts": 3,
        "agent_attempts": 3,
        "concurrency": 1,
        "container_seconds": 180,
        "agent_process_seconds": 120,
        "image_id": IMAGE,
        "image_inspect_sha256": prior_image["source_inspect_sha256"],
        "base_image_id": prior_image["base_image_id"],
        "base_config_rootfs_sha256": prior_image["base_config_rootfs_sha256"],
        "image_config_accepted": False,
        "static_lock_path": str(lock_path),
        "static_lock_sha256": LOCK_SHA256,
        "runtime_root": str(runtime),
        "runtime_manifest_sha256": content_hash(inventory),
        "support_manifest_sha256": content_hash(support_manifest),
        "support_root": str(support),
        "execution_root": str(root / "execution"),
        "ledger_path": str(root / "execution/session.sqlite"),
        "results_sqlite": str(root / "execution/results.sqlite"),
        "mounts": {
            str(runtime): "/opt/vision-runtime",
            str(support): "/opt/vision-support",
            str(generated / "agent"): "/opt/agent",
            str(input_root): "/work/input",
        },
        "resources": {"cpu_cores": 2, "ram_bytes": 3 * 1024**3, "pids": 128, "network": "none"},
        "storage": {
            "limit_bytes": 64 * 1024**2,
            "sealed_input_bytes": input_path.stat().st_size,
            "work_tmpfs_bytes": 16 * 1024**2,
            "output_bytes": 8 * 1024**2,
            "output_is_inside_work": True,
            "runtime_readonly_bytes": runtime_proof["bytes"],
            "runtime_is_not_AVI_work_storage": True,
            "stdout_capture_limit_bytes": 16 * 1024**2,
        },
        "resource_policy": BridgeDirectABIWatchdogPolicy().model_dump(mode="json"),
        "audit_policy": DevTestAuditDurabilityPolicy().model_dump(mode="json"),
        "actions": ["SESSION_OPEN", "INVOKE_TOOL", "EXECUTE_AGENT", "TERMINATE_AGENT"],
        "downloads": 0,
        "installations": 0,
        "image_operations": 0,
        "harness_id": old_plan["Harness_id"],
        "harness_package": old_plan["package"],
        "agent_id": old_plan["Agent_id"],
        "agent_source_sha256": old_plan["Agent_source_sha256"],
        "original_manifest": str(
            project / "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
        ),
        "agent_argv": argv,
        "protected_stops": [
            "OOM",
            "RESOURCE",
            "AUDIT",
            "INTEGRITY",
            "CLEANUP",
            "OWNERSHIP",
            "BUDGET",
            "EXPIRY",
        ],
        "ordinary_recovery": "Root-cause + minimal patch + related regression + revision hashes; failed dispatch consumes budget; protected boundaries immutable",
    }
    if scope["storage"]["sealed_input_bytes"] + scope["storage"]["work_tmpfs_bytes"] > 64 * 1024**2:
        raise ValueError("VISION_TOTAL_STORAGE")
    if sealed_execution:
        scope["sealed_standalone_execution"] = True
        scope["native_library_path"] = SEALED_LIBRARY_PATH
        bound[str(project / "scripts/prepare_edge_validation_review.py")] = digest(
            (project / "scripts/prepare_edge_validation_review.py").read_bytes()
        )
    environment_sha = content_hash(scope)
    for path in [
        project / "scripts/prepare_vision_integrated_review.py",
        project / "scripts/run_vision_integrated_review.py",
        project / "scripts/vision_standalone_guest.py",
        project / "src/adaptive_agent_harness/porting/vision_standalone_review.py",
        Path(scope["original_manifest"]),
        package / "manifest.json",
        Path(scope["harness_package"]) / "manifest.json",
    ]:
        bound[str(path)] = digest(path.read_bytes())
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "environment_sha256": environment_sha,
        "runtime_manifest": inventory,
        "support_manifest": support_manifest,
        "bound_files": bound,
        "commands": {p: execution_command(scope, p) for p in ("probe", "agent")},
        "authorization_subjects": approval_subjects(scope),
        "local_reuse_approval_targets": packages,
        "content_approval": {
            "status": "REQUESTED",
            "review": old_review,
            "review_sha256": content_hash(old_review),
            "environment_sha256": environment_sha,
            "findings": findings,
            "blanket_policy_exception": False,
        },
        "native_unknowns_to_resolve": pending_native,
        "evidence_reuse": {"lock": lock_proof, "camera_package": package_proof},
        "completion_contract": {
            "dispatch_order": [
                "exact-review-and-grants",
                "fresh-ledger-open",
                "preflight",
                "reserve-probe-before-dispatch",
                "probe-exit-and-all-stages",
                "reserve-agent-before-dispatch",
                "actual-agent",
                "restore-output-envelope",
                "collector-on-host",
                "store-result-and-audit",
                "stop-and-cleanup",
                "queue-drain",
                "checkpoint",
                "separate-process-restore",
                "acceptance-gate",
            ],
            "reuse_existing": [
                "DockerCLI",
                "observe_owned_process",
                "VisionStandaloneAuthority over SimulationDevelopmentAuthority append-only hash chain",
                "PersistentAttemptAudit",
                "SQLiteHarnessStateStore",
                "collect_vision_result",
            ],
            "preflight": [
                "all original source and generated Harness hashes",
                "all payload hashes/inodes/UID/read rights",
                "all parent traverse rights",
                "image ownership and ID",
                "no preexisting owned name",
                "host RAM/PSI/Swap/OOM",
                "exact content approval and reuse grants",
                "unused session/expiry/budget",
            ],
            "receipt_fields": [
                "AgentID",
                "HarnessID",
                "RunID",
                "input_sha256",
                "output_sha256",
                "processed_frames",
                "CPU",
                "RAM",
                "exit_code",
                "queue",
                "checkpoint",
                "ledger_head",
                "cleanup",
            ],
            "no_verified_until_all_required_gates": True,
        },
        "live_executions": 0,
        "Phase6A": "BLOCKED/INCONCLUSIVE",
    }
    save_once(root / "execution-approval-request.json", review)
    sha = digest((root / "execution-approval-request.json").read_bytes())
    validate_review(root / "execution-approval-request.json", sha)
    save_once(
        root / "preparation-verification.json",
        {
            "review_sha256": sha,
            "runtime": runtime_proof,
            "pending_content_matches": sum(len(f["matches"]) for f in findings),
            "native_unknowns": len(pending_native),
            "Docker_runs": 0,
            "Agent_runs": 0,
            "live_readiness": "REQUIRES_EXACT_INTEGRATED_APPROVAL_AND_PREFLIGHT",
        },
    )
    return {"review": str(root / "execution-approval-request.json"), "sha256": sha}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reuse-runtime", type=Path)
    parser.add_argument("--sealed-execution", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            prepare(
                args.output,
                reuse_runtime=args.reuse_runtime,
                sealed_execution=args.sealed_execution,
            ),
            indent=2,
        )
    )
