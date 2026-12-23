"""Offline R2 preparation. Docker calls below are strictly read-only queries.

No source imports, installers, builds, namespace probes, grants or Agent runs.
Existing R1 evidence is an input and is never updated.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    DevTestAuditDurabilityPolicy,
    ResearchRecoveryWatchdogPolicy,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest
from adaptive_agent_harness.contracts.integration import OnboardedAgent
from adaptive_agent_harness.contracts.research_session import (
    ResearchRecoverySessionRequest,
    ResearchSessionRequest,
)
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.local_oci import bind_existing_local_base
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.research_oci import (
    manifest_bytes,
    prepare_research_runtime_context,
    research_build_arguments,
    seal_installed_runtime,
)
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.buildx_session import local_source_policy
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.oci_io import process_memory_snapshot
from adaptive_agent_harness.storage.baseline import publish_private_json

IMAGE = "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prepare(
    root: Path,
    output: Path,
    *,
    recovery: dict | None = None,
    persistent_audit: bool = False,
    durability_barrier: bool = False,
    reuse_local_base: Path | None = None,
    reuse_base_receipt: Path | None = None,
) -> dict:
    if durability_barrier and not persistent_audit:
        raise ValueError("DURABILITY_BARRIER_REQUIRES_PERSISTENT_AUDIT")
    durability = DevTestAuditDurabilityPolicy() if durability_barrier else None
    if reuse_local_base is not None and (not durability_barrier or reuse_base_receipt is None):
        raise ValueError("LOCAL_BASE_REUSE_REQUIRES_DURABILITY_AND_PRIOR_RECEIPT")
    if persistent_audit and recovery is None:
        raise ValueError("PERSISTENT_AUDIT_REQUIRES_NEW_RECOVERY_SESSION")
    output.mkdir(mode=0o700)  # exclusive: preserve partial/failed preparation
    output.chmod(0o700)
    old = root / "artifacts/phase16-r1-research-standalone-20261023"
    snapshot = {str(p): digest(p) for p in old.rglob("*") if p.is_file() and not p.is_symlink()}
    publish_private_json(output / "r1-preservation-before.json", snapshot)
    for name, expected in json.loads((old / "evidence-index.json").read_bytes()).items():
        if digest(root / name) != expected:
            raise ValueError("RESEARCH_R1_EVIDENCE_CHANGED")
    previous = OnboardedAgent.model_validate_json(
        (old / "standalone-placement-registration.json").read_bytes()
    )
    source = Path(previous.agent.source.root)
    source_before = {name: digest(source / name) for name in previous.specification.source_files}
    if source_before != previous.specification.source_files:
        raise ValueError("RESEARCH_ORIGINAL_SOURCE_CHANGED")
    native = json.loads((old / "local-environment-audit.json").read_bytes())
    for dist in native["installed_distributions"]:
        directory = Path(dist["metadata_path"])
        if (
            digest(directory / "METADATA") != dist["metadata_sha256"]
            or digest(directory / "RECORD") != dist["record_sha256"]
        ):
            raise ValueError("RESEARCH_ORIGINAL_ENVIRONMENT_CHANGED")
    closure = json.loads((old / "runtime-dependency-closure.json").read_bytes())
    if not closure["metadata_consistent"]:
        raise ValueError("RESEARCH_DEPENDENCY_CLOSURE_INVALID")
    required = {r["name"]: r["locked_version"] for r in closure["required"]}
    dependencies, environment = seal_installed_runtime(Path(native["site_packages"]), required)
    support = {}
    console = (source / ".venv/bin/research").read_bytes()
    if hashlib.sha256(console).hexdigest() != native["research_console_sha256"]:
        raise ValueError("RESEARCH_NATIVE_CONSOLE_CHANGED")
    question = "Analyze read-only robotics telemetry integration requirements"
    environment.update(
        source_files=source_before,
        console_sha256=hashlib.sha256(console).hexdigest(),
        question=question,
        lock_sha256=digest(source / "uv.lock"),
        provenance="Local installed RECORD consistency; not signed wheel provenance",
    )
    support["research-environment.json"] = manifest_bytes(environment)
    support["research-console.py"] = console
    support["research-entrypoint.py"] = (
        root / "src/adaptive_agent_harness/runtime/research_entrypoint.py"
    ).read_bytes()
    spec = previous.specification
    values = {
        k: v
        for k, v in spec.model_dump().items()
        if k in ContainerHarnessRequest.model_fields and k not in {"created_at", "schema_version"}
    }
    values.update(
        argv=("/usr/bin/python3", "-I", "-S", "/opt/harness/research-entrypoint.py"),
        source_complete=known(
            True,
            "Inspected native CLI source and uv.lock inventory; execution still requires OCI qualification",
        ),
        network_required=known(False, "Fixed official mock search; no Crossref or LLM API"),
        support_files={k: hashlib.sha256(v).hexdigest() for k, v in support.items()},
        version="phase16-r2-sealed-research-runtime",
        parent_harness_id=spec.harness_id,
    )
    packages = output / "packages"
    packages.mkdir(mode=0o700)
    record = PortingManager().onboard_agent(
        source,
        host=previous.host,
        target=previous.target,
        request=ContainerHarnessRequest.model_validate(values),
        requirements=previous.agent.requirements,
        output_root=packages,
        agent_id=previous.agent.agent_id,
        support_files=support,
    )
    package = Path(record.package_directory)
    package.chmod(0o700)
    verified = ContainerHarnessBuilder().verify(package)
    context = output / "runtime-context"
    context_start = time.monotonic()
    context_cpu = time.process_time()
    context_before = process_memory_snapshot() if reuse_local_base is not None else None
    inventory = prepare_research_runtime_context(package, context, dependencies, environment)
    if reuse_local_base is not None:
        publish_private_json(
            output / "context-construction-metrics.json",
            {
                "stage": "OFFLINE_BUILD_CONTEXT",
                "bytes": sum(row.get("bytes", 0) for row in inventory.values()),
                "seconds": time.monotonic() - context_start,
                "process_cpu_seconds": time.process_time() - context_cpu,
                "before": context_before,
                "after": process_memory_snapshot(),
                "scope": "Current preparer process; cgroup peak is cumulative, no reset",
                "Buildx_or_Agent_started": False,
            },
        )
    publish_private_json(output / "runtime-context-inventory.json", inventory)
    publish_private_json(output / "onboarded-agent.json", record.model_dump(mode="json"))
    publish_private_json(output / "dependency-manifest.json", environment)
    docker = DockerCLI(
        environment={"PATH": os.environ["PATH"], "HOME": str(output), "LANG": "C.UTF-8"}
    )
    image = json.loads(docker.command(["image", "inspect", IMAGE], cwd=root).stdout)[0]
    if image["Id"] != IMAGE or image["Architecture"] != "amd64" or image["Os"] != "linux":
        raise ValueError("RESEARCH_BASE_IMAGE_CHANGED")
    publish_private_json(output / "base-image-inspect.json", image)
    containers = docker.command(
        ["ps", "-a", "--no-trunc", "--format", "{{json .}}"], cwd=root
    ).stdout.decode()
    publish_private_json(
        output / "docker-read-only-state.json",
        {"info": docker.preflight(), "containers": containers},
    )
    sampler = LinuxBuildHostSampler((root, output))
    publish_private_json(output / "host-preflight.json", sampler.sample().model_dump(mode="json"))
    request_type = (
        ResearchRecoverySessionRequest if recovery is not None else ResearchSessionRequest
    )
    policy = request_type(
        project_root=str(root),
        source_root=str(source),
        package_sha256=digest(package / "manifest.json"),
        lock_sha256=digest(source / "uv.lock"),
        implementation_sha256=implementation_hash(),
        environment_manifest_sha256=digest(package / "harness/research-environment.json"),
        expires_at=datetime.now(UTC) + timedelta(hours=24),
        **(recovery or {}),
    )
    publish_private_json(output / "session-request.json", policy.model_dump(mode="json"))
    publish_private_json(output / "buildkit-source-policy.json", local_source_policy(IMAGE))
    binding = None
    if reuse_local_base is not None:
        if not reuse_local_base.is_relative_to(
            root / "artifacts"
        ) or not reuse_base_receipt.is_relative_to(root / "artifacts"):
            raise ValueError("LOCAL_BASE_REUSE_PROJECT_ARTIFACT_REQUIRED")
        binding = bind_existing_local_base(reuse_local_base, IMAGE, reuse_base_receipt)
        publish_private_json(output / "local-base-binding.json", binding)
    image_placeholder = "QUALIFIED_NEW_IMAGE_ID_FROM_OWN_COPY_ONLY_BUILD"
    commands = {
        "create_live_template": docker.create_arguments(
            "aah-research-" + str(policy.session_id) + "-ATTEMPT",
            image_placeholder,
            record.specification,
            {},
        ),
        "probe_entrypoint_arguments": [*record.specification.argv[1:], "--probe"],
        "build": {
            "adapter": "Existing pinned Buildx binary/local_source_policy/local OCI export and qualification helpers",
            "exact_build_plan": research_build_arguments(
                project=root, output=output, context=context, session_id=policy.session_id
            ),
            "context": str(context),
            "base_image": IMAGE,
            "base_transport": "Verified local OCI layout; deny all registry sources",
            "copy_only": True,
            "external_downloads": False,
            "build_watchdog": "Existing DEV_TEST BuildKit observer; separate from container cgroup enforcement",
        },
    }
    if recovery is not None:
        attempts = []
        for number in range(1, policy.max_copy_only_builds + 1):
            plan = research_build_arguments(
                project=root,
                output=output / "attempts" / f"build-{number:02}",
                context=context,
                session_id=policy.session_id,
                attempt_number=number,
                local_base_root=reuse_local_base,
            )
            plan["environment"]["EXPERIMENTAL_BUILDKIT_SOURCE_POLICY"] = str(
                output / "buildkit-source-policy.json"
            )
            if "local_base_export" in plan:
                plan["local_base_export"].update(
                    rate_limit_bytes_per_second=policy.export_bytes_per_second,
                    sync_interval_bytes=policy.sync_interval_bytes,
                    release_synced_cache=policy.release_synced_file_cache,
                )
            plan["ordinal"] = number
            attempts.append(plan)
        commands["build"]["attempt_plans"] = attempts
        commands["build"]["exact_build_plan"] = attempts[0]
        commands["build"]["attempt_rule"] = (
            "Reserve first; select ordinal from the new Ledger BUILD count; use its fresh directory/tag/client configuration; never overwrite a prior attempt"
        )
        commands["build"]["local_export_controls"] = {
            "bytes_per_second": policy.export_bytes_per_second,
            "sync_interval_bytes": policy.sync_interval_bytes,
            "release_synced_cache": policy.release_synced_file_cache,
            "preparation_seconds": policy.preparation_seconds,
            "archive_maximum_bytes": 4 * 1024**3,
        }
        commands["audit_controls"] = {
            "batch_window_seconds": policy.audit_batch_window_seconds,
            "recover_accepted_on_failure": policy.recover_accepted_audit_on_failure,
            "error_remains_latched": True,
            "verify_physical_committed_and_within_budget_separately": True,
        }
        commands["recovery_watchdog_policy"] = ResearchRecoveryWatchdogPolicy().model_dump(
            mode="json"
        )
        if persistent_audit:
            commands["audit_controls"].update(
                storage_backend="PERSISTENT_WAL_FULL_V1",
                observer_factory="adaptive_agent_harness.porting.runtime_build_session.persistent_audit_observation",
                fresh_database_only=True,
                synchronous="FULL",
                busy_timeout_ms=100,
                transaction_deadline_seconds=5,
                writer_stall_seconds=5,
                wal_autocheckpoint=0,
                wal_stop_threshold_bytes=64 * 1024**2,
                checkpoint="TRUNCATE_AFTER_QUEUE_DRAIN_BEFORE_SUCCESS",
                mandatory_storage_finalizer=True,
                latency_summary="ALL_TRANSACTIONS_NEAREST_RANK_P50_P95_MAX",
                historical_database_migration=False,
            )
            commands["build"]["local_export_controls"]["diagnostics"] = True
            for plan in attempts:
                if "local_base_export" in plan:
                    plan["local_base_export"]["diagnostics"] = True
            trace = Path("/usr/bin/strace")
            commands["syscall_observation"] = {
                "binary": str(trace),
                "sha256": digest(trace),
                "arguments": [
                    "-f",
                    "-ttt",
                    "-T",
                    "-y",
                    "-s",
                    "32",
                    "-e",
                    "trace=fsync,fdatasync,fcntl",
                ],
                "scope": "Owned new controller/export processes only; no attach to existing processes",
                "output": "Each new attempt directory/syscall.strace",
                "output_limit_bytes": 64 * 1024**2,
                "no_administrator_changes": True,
            }
            if durability is not None:
                controls = commands["audit_controls"]
                controls.pop("writer_stall_seconds")
                controls.update(
                    durability_policy=durability.model_dump(mode="json"),
                    critical_gate="QueuedBuildAudit.critical: committed ACK required before action",
                    activation_requires_critical_audit_callback=True,
                    session_open_sequence=["AUTHORITY_CHANGE", "SESSION_OPEN"],
                    reservation_sequence=[
                        "TERMINATE_AGENT_INTENT",
                        "POLICY_CHANGE_IF_REVISION",
                        "BUILD_IMAGE_OR_EXECUTE_AGENT",
                    ],
                    operational_late_commit="Recover only confirmed complete Operational batches within15s; retain lateness",
                    final_completion="ResearchDevelopmentAuthority.complete_with_durability",
                    mandatory_independent_restore="Receipt binding, Ledger COMPLETE/chain, critical proofs, Audit rows/keys/chain, zero pending/rejected, checkpoint success",
                    finalizer_deadline_seconds=30,
                    Managed_deadline_unchanged_seconds=5,
                )
                commands["result_export_grace"] = {
                    "seconds": 10,
                    "implementation": "File-based sealed research-entrypoint.py",
                    "scope": "Completed results in private tmpfs; inside150s container timeout",
                    "Agent_original_unchanged": True,
                    "inline_executable_code": False,
                }
    if binding is not None:
        commands["build"]["base_transport"] = "EXISTING_LOCAL_OCI_FRESH_STREAMING_HASH_V1"
        commands["build"]["base_reuse_binding"] = str(output / "local-base-binding.json")
        commands["build"]["base_manifest_root"] = str(reuse_local_base)
        commands["build"]["base_preparation"] = {
            "adapter": "adaptive_agent_harness.porting.local_oci.verify_local_base_binding",
            "io_control": "adaptive_agent_harness.runtime.oci_io.OCIIOControl",
            "bytes_per_second": 2 * 1024**2,
            "chunk_bytes": 1024**2,
            "deadline_seconds": policy.preparation_seconds,
            "observe": "Existing session Balanced observer.check",
            "fresh_hash_required_before_Buildx": True,
            "base_export": False,
            "base_copy": False,
            "decompression": False,
            "no_source_mutation": True,
            "legacy_export_stage_and_second_full_verify_forbidden": True,
            "file_cache_advice_only": True,
            "failure_diagnostics": "Always persist io_control.report / exception.oci_io_diagnostics before child cleanup; preserve first error",
            "sampling": "Per-phase byte/time/RSS/cgroup anon,file,current,peak/hostPSI/Swap/diskIO",
        }
        commands["build"]["local_export_controls"]["scope"] = (
            "New runtime image qualification export only; base export forbidden"
        )
        commands["build"]["exact_build_plan"] = commands["build"]["attempt_plans"][0]
    publish_private_json(output / "execution-commands.json", commands)
    event = {
        "audit_event_id": "R2-OFFLINE-PREPARED",
        "kind": "STATIC_PREPARATION_ONLY",
        "session_id": str(policy.session_id),
        "package_sha256": policy.package_sha256,
        "execution_authority": False,
    }
    audit = output / "preparation-audit.sqlite"
    append_attempt_audit(audit, event)
    audit.chmod(0o600)
    audit_result = verify_attempt_audit(audit, 1)
    restored = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,sys; from pathlib import Path; from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit; print(json.dumps(verify_attempt_audit(Path(sys.argv[1]),1)))",
            str(audit),
        ],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=15,
    )
    if json.loads(restored.stdout) != audit_result:
        raise ValueError("RESEARCH_PREPARATION_RESTORE_MISMATCH")
    publish_private_json(
        output / "preparation-receipt.json",
        {
            "stage": "STATIC_PREPARATION_ONLY",
            "audit": audit_result,
            "independent_process_restore": True,
            "files_verified": len(verified.files),
            "actual_live_runs": 0,
            "authority": False,
        },
    )
    for name, expected in snapshot.items():
        if digest(name) != expected:
            raise ValueError("RESEARCH_PREVIOUS_EVIDENCE_CHANGED")
    for name, expected in source_before.items():
        if digest(source / name) != expected:
            raise ValueError("RESEARCH_ORIGINAL_SOURCE_CHANGED")
    review = {
        "status": "REQUESTED_NOT_AUTHORITY",
        "policy": policy.model_dump(mode="json"),
        "actions_requested": ["SESSION_OPEN", "BUILD_IMAGE", "EXECUTE_AGENT", "TERMINATE_AGENT"],
        "package": str(package),
        "runtime_context": str(context),
        "runtime_context_inventory_sha256": digest(output / "runtime-context-inventory.json"),
        "commands_sha256": digest(output / "execution-commands.json"),
        "policy_files_sha256": {
            str(path): digest(path)
            for path in (
                root / "AGENTS.md",
                root / "docs/PHASE16_R2_RESEARCH_OCI.md",
                output / "buildkit-source-policy.json",
                output / "session-request.json",
            )
        },
        "source_sha256": previous.agent.source.content_sha256,
        "base_image": IMAGE,
        "question": question,
        "search_provider": "mock",
        "environment_qualification_required_before_agent": True,
        "new_image_id_and_manifest_digest": None,
        "approval_rule": "Exact review SHA and unexpired explicit approval; normal Approval Manager grants; append-only new session Ledger; no old session reuse",
        "budget_rule": f"At most {policy.max_copy_only_builds} OCI preparation/build attempts, {policy.max_import_probes} import probes and {policy.max_live_runs} Agent attempts; failures count; concurrent 1; {policy.session_seconds}s from activation and review expiry whichever first",
        "before_dispatch": [
            "Recheck full Builder manifest, original source and local dependency RECORD",
            "Recheck implementation, policy, commands, SHA and expiry",
            "Balanced RAM/PSI/Swap/disk admission and ownership",
            "Verify new OCI lineage/files/modes/links, imports and locked versions",
            "Record grants and reserve in fresh persistent session before dispatch",
        ],
        "result_requirements": [
            "Native console + LangGraph profile proof and full original Pydantic model",
            "Export /work/research-result.json, aah-execution.json and workspace/strategies.sqlite3 before removal",
            "Receipt and physical Audit committed and independently restored",
            "Docker/cgroup limits, CPU time, peak RSS+Swap scope, Timeout/OOM",
            "Stop/drain/descendant and owned container removal verification",
        ],
        "stop_immediately": [
            "OOM/resource violation",
            "ownership/integrity failure",
            "cleanup failure",
            "Audit/Receipt failure",
            "unapproved command/network/download",
            "budget/expiry",
        ],
        "core_verdict": "UNKNOWN; synthetic target and no observed OCI execution",
        "historical_receipts_audit_ledgers_preserved": True,
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    if durability is not None:
        review["audit_durability_policy"] = durability.model_dump(mode="json")
    if binding is not None:
        review["local_base_reuse"] = {
            "binding_path": str(output / "local-base-binding.json"),
            "current_status": "METADATA_BOUND_FRESH_LAYER_VERIFICATION_REQUIRED",
            "direct_Docker_store_verified": False,
            "base_Export_Copy_Decompress": False,
        }
        for file in (output / "local-base-binding.json", reuse_base_receipt):
            review["policy_files_sha256"][str(file)] = digest(file)
    publish_private_json(output / "execution-approval-request.json", review)
    return {
        "output": str(output),
        "review_sha256": digest(output / "execution-approval-request.json"),
        "package_files": len(verified.files),
        "dependency_files": len(environment["files"]),
        "dependency_bytes": environment["bytes"],
        "actual_live_runs": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(Path.cwd().resolve(), args.output.absolute()), indent=2))
