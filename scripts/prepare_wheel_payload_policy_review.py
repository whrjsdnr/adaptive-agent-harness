"""Exact inert-only policy/materialization review, no file placement or approval activation."""

import argparse
import hashlib
import json
import os
import shutil
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts.run_wheel_payload_materialization import (
    PROTOCOL,
    script_hashes,
    subjects,
    tool_python_identity,
)

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import BridgeDirectABIWatchdogPolicy
from adaptive_agent_harness.contracts.harness import reject_packaging_content
from adaptive_agent_harness.porting.public_certificate import inspect_pem_structure
from adaptive_agent_harness.porting.vision_packaging import (
    inspect_wheel_runtime_payload,
    plan_wheel_runtime_payload,
)
from adaptive_agent_harness.porting.wheel_policy import (
    classify_credential_contexts,
    credential_scanner_hash,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.rootfs_observer import OBSERVER_CONTRACT

PRIOR = Path("artifacts/phase20g-runtime-materialization-20261103")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    with path.open("x") as f:
        json.dump(data, f, indent=2, allow_nan=False)
        f.write("\n")


def prepare(
    output,
    *,
    source_plan=None,
    resume_validation_plan=None,
    synthetic=False,
    resume_source=None,
    source_failure_receipt=None,
    checkpoint_every=None,
    supervised=False,
    resource_aware=False,
    readiness_wait_seconds=0,
    memory_profile="LEGACY10",
    cooperative_io=False,
    maximum_stream_bytes_per_second=8388608,
    independent_io_observation=False,
    io_adaptation_path=None,
):
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    resource_policy = None
    if resume_validation_plan is not None and resume_source is None:
        raise ValueError("PAYLOAD_SUBSET_REQUIRES_READ_ONLY_SOURCE")
    io_proposal = None
    io_contract = None
    if io_adaptation_path is not None:
        from adaptive_agent_harness.orchestration.adaptation_campaign import io_runtime_binding
        from adaptive_agent_harness.runtime.resource_reassessment import require_storage_profile

        no_symlink_ancestors(io_adaptation_path)
        io_proposal = json.loads(Path(io_adaptation_path).read_text())
        io_contract = io_runtime_binding(io_proposal)
        require_storage_profile(io_contract["profile"], output)
        maximum_stream_bytes_per_second = io_contract["strategy"]["stream_bytes_per_second"]
        readiness_wait_seconds = io_contract["strategy"]["wait_seconds"]
        if not independent_io_observation or not cooperative_io:
            raise ValueError("IO_REVIEW_REQUIRES_EXISTING_PROTECTIONS")
    if source_failure_receipt is not None and (resume_source is None or synthetic):
        raise ValueError("PAYLOAD_FAILURE_RECEIPT_REQUIRES_REAL_READ_ONLY_SOURCE")
    if independent_io_observation and (not resource_aware or not supervised):
        raise ValueError("PAYLOAD_IO_OBSERVATION_REQUIRES_RESOURCE_SUPERVISOR")
    if maximum_stream_bytes_per_second not in (
        {1048576, 2097152, 4194304, 8388608} if io_contract else {4194304, 8388608}
    ) or (not cooperative_io and maximum_stream_bytes_per_second != 8388608):
        raise ValueError("PAYLOAD_STREAM_RATE_REVIEW_REQUIRES_COOPERATIVE_IO")
    if memory_profile not in {"LEGACY10", "INERT_DEV_TEST_C20"}:
        raise ValueError("PAYLOAD_MEMORY_PROFILE_UNKNOWN")
    if cooperative_io and memory_profile != "INERT_DEV_TEST_C20":
        raise ValueError("PAYLOAD_COOPERATIVE_IO_REQUIRES_SCOPED_C20")
    if memory_profile == "INERT_DEV_TEST_C20" and (
        not resource_aware
        or readiness_wait_seconds not in ({60, 120, 300} if io_contract else {60})
    ):
        raise ValueError("PAYLOAD_MEMORY_PROFILE_REQUIRES_EXACT_RESOURCE_CONTRACT")
    if readiness_wait_seconds and not resource_aware:
        raise ValueError("READINESS_WAIT_REQUIRES_RESOURCE_CONTRACT")
    if resource_aware:
        from adaptive_agent_harness.runtime.wheel_resources import PayloadResourcePolicy

        if not supervised or checkpoint_every != 64:
            raise ValueError("RESOURCE_REVIEW_REQUIRES_SUPERVISOR_AND_CHECKPOINT_64")
        resource_policy = PayloadResourcePolicy(
            **(
                {"io_strategy": io_contract["strategy"], "io_binding": io_contract["binding"]}
                if io_contract
                else {}
            ),
            maximum_total_pause_seconds=io_contract["strategy"].get("pause_budget_seconds", 120)
            if io_contract
            else 120,
            maximum_pause_seconds=io_contract["strategy"].get("single_pause_seconds", 60)
            if io_contract
            else 60,
            independent_io_observation=independent_io_observation,
            maximum_readiness_wait_seconds=readiness_wait_seconds,
            memory_profile=memory_profile,
            hard_full_percent=20 if memory_profile == "INERT_DEV_TEST_C20" else 10,
            pause_full_percent=10 if memory_profile == "INERT_DEV_TEST_C20" else 5,
            sustained_full_pressure_seconds=15 if memory_profile == "INERT_DEV_TEST_C20" else 0,
            cooperative_io=cooperative_io,
            maximum_stream_bytes_per_second=maximum_stream_bytes_per_second
            if cooperative_io
            else 0,
        ).model_dump()
    output = output.absolute()
    no_symlink_ancestors(output)
    if not synthetic and not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("INERT_REVIEW_PROJECT_OUTPUT_REQUIRED")
    output.mkdir(mode=0o700)
    for name in [
        "manifests",
        "logs",
        "reports",
        "diagrams",
        "charts",
        "screenshots",
        "metrics",
        "ppt-assets",
        "review-final",
    ]:
        (output / name).mkdir(mode=0o700)
    if source_plan is None:
        manifest = json.loads((PRIOR / "evidence-manifest.json").read_text())
        for name, row in manifest["files"].items():
            if sha(PRIOR / name) != row["sha256"]:
                raise ValueError("INERT_REVIEW_PRIOR_EVIDENCE_CHANGED")
        source_plan = json.loads(
            (
                PRIOR / "prepared-final-r3/manifests/wheel-payload-materialization-plan.json"
            ).read_text()
        )
    base_info = (
        {}
        if synthetic
        else json.loads(
            (PRIOR / "prepared-final-r3/manifests/environment.PROPOSED.json").read_text()
        )
    )
    if io_contract is not None and io_contract["payload_requirements"] != {
        "bytes": source_plan["payload_bytes"],
        "files": source_plan["payload_unique_files"],
        "maximum_seconds": 1800,
    }:
        raise ValueError("IO_REVIEW_PAYLOAD_BUDGET_BINDING")
    root = output / "review-final"
    if io_proposal is not None:
        save(root / "io-adaptation-proposal.json", io_proposal)
    review_path = root / "execution-approval-request.json"
    resume = None
    source_session = None
    if resume_source is not None:
        from adaptive_agent_harness.porting.wheel_checkpoint import inspect_resume_source

        if (
            content_hash({k: v for k, v in source_plan.items() if k != "plan_sha256"})
            != source_plan["plan_sha256"]
        ):
            raise ValueError("INERT_REVIEW_SOURCE_PLAN_HASH_CHANGED")
        # A historical descriptor is evidence, not current policy authority.
        # Rebuild its paths/modes/limits under today's planner before inspecting
        # cached bytes; final source/content inspection still runs from scratch.
        resume_source_plan = plan_wheel_runtime_payload(
            list(source_plan["sources"].values()),
            [{**r, "mode": r["source_mode"]} for r in source_plan["members"]],
            [
                {"package": r["package"], "path": r["path"], "reason": r["disposition"][8:]}
                for r in source_plan["members"]
                if r["disposition"].startswith("EXCLUDE_")
            ],
            environment_sha256=source_plan["environment_sha256"],
            max_bytes=source_plan["max_bytes"],
            wheel_data_policy=source_plan["wheel_data_policy"],
            allow_identical_shared_files=source_plan["allow_identical_shared_files"],
        )
        resume = inspect_resume_source(
            resume_source.absolute(),
            resume_source_plan,
            observe=lambda *_: None,
            validation_plan=resume_validation_plan,
        )
        if checkpoint_every is None:
            checkpoint_every = 64
        if not synthetic:
            from adaptive_agent_harness.porting.wheel_checkpoint import halted_source_evidence

            source_session = halted_source_evidence(
                resume_source, failure_receipt=source_failure_receipt
            )
            if resume_validation_plan is not None:
                historical = json.loads(
                    (resume_source.absolute().parent / "plan.json").read_bytes()
                )
                if historical != resume_validation_plan:
                    raise ValueError("PAYLOAD_SUBSET_HISTORICAL_PLAN_CHANGED")
            save(root / "resume-source-session.json", source_session)
    env = {
        "purpose": "INERT_PAYLOAD_RETENTION_ONLY_NOT_INSTALLATION_OR_RUNTIME",
        "implementation_sha256": implementation_hash(),
        "scripts": script_hashes(),
        "tool_python": tool_python_identity(),
        "source_plan_sha256": source_plan["plan_sha256"],
        "uid_gid": [os.getuid(), os.getgid()],
        "output": str(root / "execution/payload"),
        "base_reference": base_info,
        "runtime_mounts": "PROPOSED_ONLY_NOT_APPLIED; NO_LOADER_AUTHORITY",
        "synthetic_fixture_only": synthetic,
    }
    if io_contract is not None:
        env["io_adaptation"] = io_contract
        env["io_adaptation_file_sha256"] = sha(root / "io-adaptation-proposal.json")
    if checkpoint_every is not None:
        env["resumable_payload"] = {
            "checkpoint_every_files": checkpoint_every,
            "resume_source_fingerprint": (
                content_hash(
                    {
                        k: v
                        for k, v in resume.items()
                        if k not in {"target_plan_sha256", "resume_sha256"}
                    }
                )
                if resume is not None
                else None
            ),
            "source_authority_reactivated": False,
            "source_session_evidence_sha256": content_hash(source_session)
            if source_session
            else None,
        }
    if resource_policy is not None:
        env["resource_policy"] = resource_policy
    env_sha = content_hash(env)
    save(output / "manifests/environment.PROPOSED.json", env)
    plan = plan_wheel_runtime_payload(
        list(source_plan["sources"].values()),
        [{**r, "mode": r["source_mode"]} for r in source_plan["members"]],
        [
            {"package": r["package"], "path": r["path"], "reason": r["disposition"][8:]}
            for r in source_plan["members"]
            if r["disposition"].startswith("EXCLUDE_")
        ],
        environment_sha256=env_sha,
        wheel_data_policy=source_plan["wheel_data_policy"],
        allow_identical_shared_files=source_plan["allow_identical_shared_files"],
    )
    recovery = None
    if checkpoint_every is not None:
        from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

        if resume is not None:
            resume["target_plan_sha256"] = plan["plan_sha256"]
            resume["resume_sha256"] = content_hash(
                {k: v for k, v in resume.items() if k != "resume_sha256"}
            )
            save(root / "resume-contract.json", resume)
        recovery = WheelPayloadRecovery(
            root / "execution/payload",
            plan,
            resume=resume,
            checkpoint_every=checkpoint_every,
            resource_policy=resource_policy,
        ).binding()
    checked = 0

    def progress(kind, _):
        nonlocal checked
        if kind == "PREFLIGHT_WHEEL_VERIFIED":
            checked += 1
            print("SOURCE_PREFLIGHT_VERIFIED", checked, len(plan["sources"]), flush=True)

    source_preflight = inspect_wheel_runtime_payload(plan, observe=progress)
    save(root / "source-preflight.json", source_preflight)
    blocked = {(r["package"], r["path"]) for r in source_preflight["content_blockers"]}
    pins = []
    for package, ref in plan["sources"].items():
        path = Path(ref["path"])
        a = ref["artifact"]
        if sha(path) != a["sha256"] or path.stat().st_size != a["size_bytes"]:
            raise ValueError("INERT_REVIEW_ORIGINAL_WHEEL_CHANGED")
        selected = [
            r
            for r in plan["members"]
            if r["package"] == package and (package, r["path"]) in blocked
        ]
        with zipfile.ZipFile(path) as archive:
            for r in selected:
                digest = hashlib.sha256()
                sample = bytearray()
                total = 0
                with archive.open(r["path"]) as stream:
                    while block := stream.read(1024**2):
                        total += len(block)
                        digest.update(block)
                        if len(sample) < 16 * 1024**2:
                            sample.extend(block[: 16 * 1024**2 - len(sample)])
                if total != r["bytes"] or digest.hexdigest() != r["sha256"]:
                    raise ValueError("INERT_REVIEW_MEMBER_CHANGED")
                failure = None
                try:
                    if total > 4 * 1024**2 and not sample.startswith(b"\x7fELF"):
                        raise ValueError("LARGE_NON_ELF_RESOURCE")
                    reject_packaging_content(r["path"], bytes(sample[: 4 * 1024**2]))
                except ValueError as error:
                    failure = type(error).__name__
                if failure:
                    if total > 16 * 1024**2:
                        raise ValueError("INERT_REVIEW_FILE_EXCEEDS_EXACT_RETENTION_LIMIT")
                    contexts = (
                        classify_credential_contexts(bytes(sample), r["path"])
                        if r["path"].endswith(".py")
                        else []
                    )
                    classification = (
                        "DOCUMENTATION_EXAMPLE"
                        if contexts and all(m["context"] == "DOCSTRING" for m in contexts)
                        else "UPSTREAM_SOURCE_LITERAL"
                    )
                    extra = {}
                    if r["path"].endswith(".pem"):
                        pem = inspect_pem_structure(bytes(sample))
                        classification = "PUBLIC_CA_BUNDLE"
                        extra["certificate_blocks"] = pem["certificate_blocks"]
                    elif total > 4 * 1024**2:
                        classification = "PUBLIC_BINARY_RESOURCE"
                    elif sample.startswith(b"\x7fELF"):
                        classification = "UPSTREAM_NATIVE_BINARY"
                    elif Path(r["path"]).suffix in {".pak", ".dat"}:
                        classification = "PUBLIC_BINARY_RESOURCE"
                    pins.append(
                        {
                            "package": a["name"],
                            "version": a["version"],
                            "wheel_sha256": a["sha256"],
                            "path": r["path"],
                            "sha256": r["sha256"],
                            "bytes": r["bytes"],
                            "source_mode": r["source_mode"],
                            "classification": classification,
                            "rule_contexts": contexts,
                            "purpose": "EXACT_INERT_RETENTION_ONLY; NO_TRUST_STORE_OR_INSTALL_OR_EXECUTION",
                            **extra,
                        }
                    )
        print("EXACT_POLICY_REVIEWED", a["name"], len(selected), flush=True)
    content = {
        "protocol": "EXACT_INERT_PAYLOAD_CONTENT_V1",
        "plan_sha256": plan["plan_sha256"],
        "environment_sha256": env_sha,
        "scanner_sha256": credential_scanner_hash(),
        "files": pins,
        "runtime_authorized": False,
    }
    save(root / "payload-plan.json", plan)
    save(root / "content-contract.json", content)
    now = datetime.now(UTC)
    expires = now + timedelta(hours=12)
    scope = {
        "protocol": PROTOCOL,
        "created_at": now.isoformat(),
        "start_before": (expires - timedelta(minutes=30)).isoformat(),
        "expires_at": expires.isoformat(),
        "maximum_seconds": 1800,
        "maximum_attempts": 1,
        "project_root": str(Path.cwd()),
        "execution_root": str(root / "execution"),
        "output": str(root / "execution/payload"),
        "session_id": str(uuid4()),
        "uid_gid": [os.getuid(), os.getgid()],
        "implementation_sha256": implementation_hash(),
        "scripts": script_hashes(),
        "plan_file_sha256": sha(root / "payload-plan.json"),
        "source_preflight_file_sha256": sha(root / "source-preflight.json"),
        "plan_sha256": plan["plan_sha256"],
        "content_file_sha256": sha(root / "content-contract.json"),
        "environment_sha256": env_sha,
        "environment_file_sha256": sha(output / "manifests/environment.PROPOSED.json"),
        "tool_python": tool_python_identity(),
        "resources": {
            "cpu_affinity": sorted(os.sched_getaffinity(0))[:2],
            "address_space_bytes": 3 * 1024**3,
            "real_uid_task_limit": 128,
            "cpu_seconds": 1800,
            "storage_bytes": 8 * 1024**3,
        },
        "storage_budget_bytes": 8 * 1024**3,
        "host_policy": BridgeDirectABIWatchdogPolicy().model_dump(mode="json"),
        "independent_observer": OBSERVER_CONTRACT,
        "network": "none",
        "downloads": 0,
        "installations": 0,
        "runtime_execution": False,
        "restore_command": [
            sys.executable,
            "-m",
            "scripts.run_wheel_payload_materialization",
            "--restore-wait",
            str(review_path),
        ],
        "observer_command": [
            sys.executable,
            "-m",
            "scripts.run_wheel_payload_materialization",
            "--observer",
            str(review_path),
        ],
    }
    if io_contract is not None:
        scope["io_adaptation_file_sha256"] = sha(root / "io-adaptation-proposal.json")
    if recovery is not None:
        scope["recovery"] = recovery
        scope["resume_file_sha256"] = sha(root / "resume-contract.json") if resume else None
        scope["resume_session_file_sha256"] = (
            sha(root / "resume-source-session.json") if source_session else None
        )
    if supervised:
        from scripts.supervise_wheel_payload_materialization import SUPERVISOR_CONTRACT

        scope["supervisor"] = SUPERVISOR_CONTRACT
    if resource_policy is not None:
        scope["resource_policy"] = resource_policy
    if memory_profile == "INERT_DEV_TEST_C20":
        from adaptive_agent_harness.runtime.payload_pressure_policy import memory_policy_contract

        scope["memory_policy_contract"] = memory_policy_contract(scope)
    request = {
        "status": "REQUESTED",
        "mode": "DEV_TEST",
        "scope": scope,
        "approval_subjects": subjects(scope, plan, content),
        "command_template": [
            sys.executable,
            "-m",
            "scripts.supervise_wheel_payload_materialization"
            if supervised
            else "scripts.run_wheel_payload_materialization",
            "--review",
            str(review_path),
            "--sha256",
            "{EXACT_REVIEW_SHA256}",
            "--authorization",
            str(root / "authorization.json"),
        ],
        "policy_boundaries": {
            "inert_retention_only": True,
            "runtime_loader_approval": False,
            "runtime_content_approval": False,
            "rootfs_or_runtime_mount_execution": False,
            "TLS_or_trust_store_change": False,
            "no_post_limit_forks": True,
            "host_global_limits_changed": False,
            "separate_memory_policy_grant_required": memory_profile == "INERT_DEV_TEST_C20",
        },
    }
    if len(scope["resources"]["cpu_affinity"]) != 2 or shutil.disk_usage(output).free < 8 * 1024**3:
        request["status"] = "BLOCKED_NOT_REQUESTED"
    if not synthetic:
        from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
        from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler

        sample = LinuxBuildHostSampler((output,), observe_oom=True).sample()
        pressure = BuildPressureGuard(
            BridgeDirectABIWatchdogPolicy.model_validate(scope["host_policy"])
        )
        reason = pressure.evaluate(sample, sample, sample.monotonic_seconds)
        if sample.available_bytes < 3 * 1024**3:
            reason = reason or "HOST_AVAILABLE_MEMORY_BELOW_TOOL_RESERVE"
        save(
            output / "metrics/preparation-host-preflight.json",
            {
                "sample": sample.model_dump(mode="json"),
                "failure": reason,
                "scope": "PREPARATION_ONLY_RECHECK_REQUIRED_BEFORE_SESSION",
            },
        )
        if reason:
            request["status"] = "BLOCKED_NOT_REQUESTED"
            request["preflight_failure"] = reason
        if resource_policy is not None and not reason:
            from scripts.run_arm64_materialization import RootfsGuard

            from adaptive_agent_harness.runtime.wheel_resources import (
                PayloadResourceControl,
                resource_snapshot,
            )

            readiness = None
            try:
                guard = RootfsGuard(output, scope)
                readiness = PayloadResourceControl(
                    resource_policy,
                    sample=lambda: resource_snapshot(guard),
                    hard_check=lambda: guard.check(force=True),
                    deadline=guard.started + guard.maximum,
                )
                readiness.preflight()
            except (ValueError, TimeoutError, OSError) as error:
                request["status"] = "BLOCKED_NOT_REQUESTED"
                request["preflight_failure"] = str(error)
            save(
                output / "metrics/resource-aware-preflight.json",
                {
                    "scope": "READ_ONLY_PREPARATION_NO_EXECUTION_AUTHORITY",
                    "failure": request.get("preflight_failure"),
                    "readiness": readiness.snapshot() if readiness else None,
                },
            )
    save(review_path, request)
    digest = sha(review_path)
    (root / "execution-approval-request.sha256").write_text(
        digest + "  execution-approval-request.json\n"
    )
    summary = {
        "wheel_count": len(plan["sources"]),
        "source_members": len(plan["members"]),
        "unique_payload_files": plan["payload_unique_files"],
        "payload_bytes": plan["payload_bytes"],
        "exact_policy_files": len(pins),
        "classification_counts": {
            c: sum(r["classification"] == c for r in pins)
            for c in sorted({r["classification"] for r in pins})
        },
        "original_wheels_changed": False,
        "real_materializations": 0,
        "exceptions_active": False,
        "review_sha256": digest,
        "review_status": request["status"],
        "expires_at": scope["expires_at"],
        "start_before": scope["start_before"],
    }
    save(output / "manifests/preparation-summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume-source", type=Path)
    parser.add_argument("--source-failure-receipt", type=Path)
    parser.add_argument("--checkpoint-every", type=int)
    parser.add_argument("--supervised", action="store_true")
    parser.add_argument("--resource-aware", action="store_true")
    parser.add_argument("--readiness-wait-seconds", type=int, choices=[0, 60], default=0)
    parser.add_argument(
        "--memory-profile", choices=["LEGACY10", "INERT_DEV_TEST_C20"], default="LEGACY10"
    )
    parser.add_argument("--cooperative-io", action="store_true")
    parser.add_argument(
        "--maximum-stream-bytes-per-second", type=int, choices=[4194304, 8388608], default=8388608
    )
    parser.add_argument("--independent-io-observation", action="store_true")
    parser.add_argument("--io-adaptation", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            prepare(
                args.output,
                resume_source=args.resume_source,
                source_failure_receipt=args.source_failure_receipt,
                checkpoint_every=args.checkpoint_every,
                supervised=args.supervised,
                resource_aware=args.resource_aware,
                readiness_wait_seconds=args.readiness_wait_seconds,
                memory_profile=args.memory_profile,
                cooperative_io=args.cooperative_io,
                independent_io_observation=args.independent_io_observation,
                io_adaptation_path=args.io_adaptation,
                maximum_stream_bytes_per_second=args.maximum_stream_bytes_per_second,
            ),
            indent=2,
        )
    )
