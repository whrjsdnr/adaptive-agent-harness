"""Prepare a single bounded R1 review using the existing sealed Vision preparer."""

import argparse
import csv
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.edge_validation_review import EdgeDispatchContext, edge_command
from adaptive_agent_harness.porting.vision_standalone_review import (
    digest,
    save_once,
    seal_tree,
    stage_member,
)
from adaptive_agent_harness.runtime.edge_validation import COUNTERS
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.vision_standalone import approval_subjects


def measured_guest(raw: bytes) -> bytes:
    text = raw.decode()
    replacements = {
        'total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file())': 'total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file() and not p.is_relative_to("/work/input"))',
        'argv, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True': 'argv, cwd="/work", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True',
        '    argv = plan["agent_argv"]': '    from adaptive_agent_harness.runtime.child_measurement import MeasuredChild\n    argv = plan["agent_argv"]',
        "        process = subprocess.Popen(": "        process = MeasuredChild(",
        'record("dynamic-loader", ["readelf", "ldd"], lambda: native_loader(plan["native_paths"]))': 'record("dynamic-loader", ["readelf", "ldd"], lambda: native_loader(plan["native_paths"])) if phase == "probe" else record("dynamic-loader", ["reuse-session-ABI-with-actual-imports"], lambda: {"full_loader_probe_performed": False, "evidence": "REUSED_HOST_GATED_ACCEPTED_SESSION_PROBE"})',
        'record("schema", ["pydantic-schema"], schema)': 'record("schema", ["pydantic-schema"], schema) if phase == "probe" else record("schema", ["reuse-session-schema"], lambda: {"schema_probe_performed": False, "evidence": "REUSED_HOST_GATED_ACCEPTED_SESSION_PROBE"})',
        'record("decoder", ["cv2-FFMPEG-decode"], lambda: decode(plan))': 'record("decoder", ["cv2-FFMPEG-decode"], lambda: decode(plan)) if phase == "probe" else record("decoder", ["reuse-hash-bound-input-decoder"], lambda: {"decoder_probe_performed": False, "evidence": "REUSED_HOST_GATED_ACCEPTED_SESSION_PROBE_AGENT_DECODE_CHECKED_BY_COLLECTOR"})',
        '    record(\n        "agent-process",': """    if process.measurement is None:
        raise ValueError("EDGE_FINAL_WAIT4_MISSING")
    measurement = dict(process.measurement)
    no_swap = Path("/sys/fs/cgroup/memory.swap.max").read_text().strip() == "0"
    measurement.update(kernel_swap_disabled=no_swap,
        cgroup_memory_peak_at_agent_reap_bytes=int(Path("/sys/fs/cgroup/memory.peak").read_text().strip()),
        lifetime_peak_rss_swap_bytes=measurement["lifetime_peak_rss_bytes"] if no_swap else None,
        final_writable_storage_bytes=sum(p.stat().st_size for p in Path("/work").rglob("*")
            if p.is_file() and not p.is_relative_to("/work/input")))
    record("agent-measurement", argv, lambda: measurement)
    record(
        "agent-process",""",
    }
    if "process = MeasuredChild.from_agent_plan(" in text:
        del replacements['    argv = plan["agent_argv"]']
        del replacements["        process = subprocess.Popen("]
        del replacements[
            'argv, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
        ]
        replacements[
            'plan, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
        ] = 'plan, cwd="/work", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
    legacy_loader = (
        'record("dynamic-loader", ["readelf", "ldd"], lambda: native_loader(plan["native_paths"]))'
    )
    updated_loader = legacy_loader.replace('["readelf", "ldd"]', '["native-loader"]')
    if updated_loader in text:
        replacements[updated_loader] = replacements.pop(legacy_loader).replace(
            '["readelf", "ldd"]', '["native-loader"]'
        )
    for before, after in replacements.items():
        if text.count(before) != 1:
            raise ValueError("EDGE_GUEST_REVISION_CONTEXT_CHANGED")
        text = text.replace(before, after)
    start = text.index('        for path in Path("/work").iterdir():')
    end = text.index(
        '        print(json.dumps({"stage": "guest-cleanup", "status": "PASS"}), flush=True)', start
    )
    end += len(
        '        print(json.dumps({"stage": "guest-cleanup", "status": "PASS"}), flush=True)'
    )
    text = (
        text[:start]
        + """        from adaptive_agent_harness.runtime.child_measurement import cleanup_owned_work
        record("guest-cleanup", ["cleanup_owned_work"], lambda: cleanup_owned_work(Path("/work")))"""
        + text[end:]
    )
    compile(text, "vision_standalone_guest.py", "exec")
    return text.encode()


def prepare(root: Path, previous_review: Path, *, lifecycle=False, mid_processing=False) -> dict:
    lifecycle = lifecycle or mid_processing
    project = Path.cwd()
    root = root.absolute()
    no_symlink_ancestors(root)
    # Existing preparer validates source, lock, generated Harness, 2599 payload
    # identities and sealed AVI; it never executes or installs anything.
    path = project / "scripts/prepare_vision_integrated_review.py"
    spec = importlib.util.spec_from_file_location("existing_vision_preparer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    prior = module.prepare(root / "input-preparation", reuse_runtime=previous_review)
    review = json.loads(Path(prior["review"]).read_bytes())
    s = dict(review["scope"])
    support = root / "support"
    support.mkdir()
    manifest = {}
    old_support = Path(s["support_root"])
    for p in old_support.iterdir():
        raw = p.read_bytes()
        if mid_processing and p.name == "guest-plan.json":
            from adaptive_agent_harness.runtime.mid_processing import loop_bounds

            plan = json.loads(raw)
            original = list(plan["agent_argv"]) + ["--experiment-kind", "realtime"]
            plan["mid_processing"] = {
                "original_argv": original,
                "pipeline_sha256": plan["agent_files"]["src/pipeline.py"]["sha256"],
            }
            source = (Path(s["harness_package"]) / "agent/src/pipeline.py").read_bytes()
            if digest(source) != plan["mid_processing"]["pipeline_sha256"]:
                raise ValueError("MID_PROCESSING_PIPELINE_CHANGED")
            plan["mid_processing"]["source_loop_bounds"] = list(loop_bounds(source))
            plan["agent_argv"] = [
                "/usr/bin/python3",
                "-B",
                "/opt/vision-support/mid_processing_entry.py",
                "/opt/vision-support/guest-plan.json",
                original[2],
            ]
            raw = json.dumps(plan, indent=2).encode()
        if p.name == "vision_standalone_guest.py":
            raw = measured_guest(raw)
            if lifecycle:
                text = raw.decode()
                start, end = text.index("def agent(plan):"), text.index("\ndef main():")
                text = (
                    text[:start]
                    + """def agent(plan):
    from adaptive_agent_harness.runtime.scheduler_lifecycle import run_stoppable_agent
    return run_stoppable_agent(plan, record)

"""
                    + text[end:]
                )
                compile(text, "vision_standalone_guest.py", "exec")
                raw = text.encode()
            if mid_processing:
                raw = raw.replace(
                    b"REUSED_HOST_GATED_ACCEPTED_SESSION_PROBE_AGENT_DECODE_CHECKED_BY_COLLECTOR",
                    b"REUSED_PINNED_R2_DECODER_ACTUAL_SOURCE_FRAME_PROGRESS_CHECKED_SEPARATELY",
                )
                raw = raw.replace(
                    b"REUSED_HOST_GATED_ACCEPTED_SESSION_PROBE",
                    b"REUSED_PINNED_PHASE17_R2_NATIVE_ABI_EVIDENCE_RECHECKED_IMPORTS",
                )
        manifest[p.name] = stage_member(support, p.name, raw, digest(raw))
    if mid_processing:
        raw = b"from pathlib import Path\nimport sys\nfrom adaptive_agent_harness.runtime.mid_processing import observed_main\nif __name__ == '__main__':\n    observed_main(Path(sys.argv[1]))\n"
        manifest["mid_processing_entry.py"] = stage_member(
            support, "mid_processing_entry.py", raw, digest(raw)
        )
    seal_tree(support)
    now = datetime.now(UTC)
    binding = (
        project
        / "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/project/harness-binding.json"
    )
    old_created = project / (
        "artifacts/phase16-k-integrated-standalone-20261028/approval-final/execution/"
        "attempt-6/agent-created.json"
    )
    env = json.loads(old_created.read_bytes())["Config"]["Env"]
    library_path = dict(v.split("=", 1) for v in env).get("LD_LIBRARY_PATH", "")
    for extra in (
        "/opt/vision-runtime/opencv_contrib_python.libs",
        "/usr/local/lib/python3.12/dist-packages/pillow.libs",
    ):
        if extra not in library_path.split(":"):
            library_path = ":".join(filter(None, (library_path, extra)))
    s.update(
        protocol="PHASE17_R1_VISION_VALIDATION_V1",
        session_id=str(uuid4()),
        created_at=now.isoformat(),
        expires_at=(now + timedelta(hours=24)).isoformat(),
        session_seconds=28800,
        operation_counters=COUNTERS,
        execution_root=str(root / "execution"),
        ledger_path=str(root / "execution/session.sqlite"),
        results_sqlite=str(root / "execution/results.sqlite"),
        support_root=str(support),
        support_manifest_sha256=content_hash(manifest),
        implementation_sha256=implementation_hash(),
        harness_binding=str(binding),
        input_sha256=json.loads((support / "guest-plan.json").read_bytes())["input_sha256"],
        measurement_sha256=manifest["vision_standalone_guest.py"]["sha256"],
        library_search_path=library_path,
        candidate_rule={
            "field": "resource_limits.ram_bytes",
            "before": 3 * 1024**3,
            "after": 2 * 1024**3,
            "maximum_baseline_process_and_cgroup_peak": 1024**3,
            "requires_new_baseline": True,
            "planner": "CandidatePlanner.plan",
        },
        benchmark_scope="Fixed synthetic Standalone AVI; no Camera/DDS/real-device latency claim",
        compatibility_unknowns_policy="Keep six dimensions UNKNOWN; bounded diagnostic trial only, no deployment acceptance",
        ordinary_recovery="Unchanged reviewed bytes can retry failed probe/harness/scheduler within counters. Benchmark failures retained, trial HOLD. Changed implementation requires reviewed revision before further dispatch.",
    )
    (previous_run,) = list((old_created.parent / "outputs/runs").iterdir())
    retained = {
        "benchmark_raw.csv": [
            "source",
            "pipeline_mode",
            "resolution",
            "variant",
            "repeat",
            "experiment_kind",
            "mock",
            "frame_index",
            "cycle",
            "media_time_s",
            "source_fps",
            "analyzed",
            "dropped",
            "warmup",
        ],
        "benchmark_summary.csv": [
            "source",
            "pipeline_mode",
            "resolution",
            "variant",
            "repeat",
            "experiment_kind",
            "mock",
            "source_fps",
            "run_status",
            "input_frames",
            "analyzed_frames",
            "drop_rate",
            "skip_rate",
        ],
    }
    s["functional_projection"] = {}
    for name, fields in retained.items():
        with (previous_run / name).open(newline="") as stream:
            header = next(csv.reader(stream))
        if not set(fields) <= set(header):
            raise ValueError("EDGE_FUNCTIONAL_PROJECTION_SOURCE_CHANGED")
        s["functional_projection"][name] = {
            "columns": header,
            "retained": fields,
            "excluded": [f for f in header if f not in fields],
        }
    evidence_root = project / "artifacts/phase17-edge-adaptation-20261029"
    s["compatibility"] = json.loads((evidence_root / "x86_64/compatibility.json").read_bytes())
    s["per_operation_ram_bytes"] = {
        "probe": 3 * 1024**3,
        "harness": 3 * 1024**3,
        "scheduler": 3 * 1024**3,
        "benchmark_A": 3 * 1024**3,
        "benchmark_B": 2 * 1024**3,
    }
    s["source_registration_id"] = json.loads(Path(s["original_manifest"]).read_bytes())["analysis"][
        "agent_id"
    ]
    s["local_tools"] = {}
    for name, path in (("docker", Path("/usr/bin/docker")), ("host_python", Path(sys.executable))):
        resolved = path.resolve(strict=True)
        no_symlink_ancestors(resolved)
        s["local_tools"][name] = {
            "dispatch_path": str(path),
            "resolved_path": str(resolved),
            "sha256": digest(resolved.read_bytes()),
        }
    lock = json.loads(Path(s["static_lock_path"]).read_bytes())
    arm64 = {
        "purpose": "ARM64_EDGE_TARGET_REPRESENTATIVE_ONLY",
        "actual_device": None,
        "status": "BLOCKED_NATIVE_DEPENDENCIES_NOT_ARM64",
        "execution_scope": "STATIC_ONLY",
        "dependencies": [
            {
                "name": p["name"],
                "version": p["version"],
                "existing_architecture": p["architecture"],
                "arm64_reuse": "ADDITIONAL_CONTEXT_APPROVAL_REQUIRED"
                if p["architecture"] == "pure_python"
                else "INCOMPATIBLE_X86_64_ARTIFACT",
                "arm64_artifact_sha256": None,
                "python_abi": "CPython3.12_REQUIRED_NOT_ARM64_RUNTIME_VERIFIED",
            }
            for p in lock["packages"]
        ],
        "additional_native_support": ["pydantic-core 2.46.5 ARM64 Artifact/ABI required"],
        "glibc_libstdcxx": "UNKNOWN",
        "ros2": "UNKNOWN",
        "sensors": "UNKNOWN",
        "container_runtime": "UNKNOWN",
        "deployment": "PLAN_ONLY_NO_ARM64_IMAGE_OR_DEVICE",
        "rollback": "Retain source/base image/lock; no deployment performed, rollback untested",
        "emulation": "NOT_INCLUDED_IN_THIS_APPROVAL_NO_PINNED_ARM64_IMAGE_OR_EMULATOR",
        "performance": None,
    }
    if lifecycle:
        from adaptive_agent_harness.porting.manager import PortingManager

        method = (
            PortingManager().plan_arm64_dependencies
            if mid_processing
            else PortingManager().review_arm64_readiness
        )
        arm64 = method(
            Path(s["static_lock_path"]),
            s["static_lock_sha256"],
            evidence_root / "aarch64/hardware-profile.json",
        )
    save_once(root / "arm64-static-manifest.json", arm64)
    s["mounts"] = dict(s["mounts"])
    del s["mounts"][str(old_support)]
    s["mounts"][str(support)] = "/opt/vision-support"
    if lifecycle:
        from adaptive_agent_harness.runtime.scheduler_lifecycle import (
            STOP_CONTRACT,
            LifecycleAuthority,
        )

        s.update(
            protocol="PHASE17_R2_SCHEDULER_STOP_V1",
            operation_counters=LifecycleAuthority.counters,
            stop_contract=STOP_CONTRACT,
            candidate_rule=None,
            benchmark_scope="NO_BENCHMARK_EXECUTION",
            per_operation_ram_bytes={"probe": 3 * 1024**3, "scheduler": 3 * 1024**3},
            arm64_probe_attempts=0,
        )
    if mid_processing:
        from adaptive_agent_harness.porting.mid_processing import (
            MID_CONTRACT,
            MidProcessingAuthority,
        )

        old = json.loads(previous_review.read_bytes())
        old_root = Path(old["scope"]["execution_root"])
        s.update(
            protocol="PHASE17_R4_MID_PROCESSING_STOP_V1",
            operation_counters=MidProcessingAuthority.counters,
            stop_contract=MID_CONTRACT,
            per_operation_ram_bytes={"scheduler": 3 * 1024**3},
            x86_probe_attempts=0,
            abi_reuse={
                "review_path": str(previous_review.absolute()),
                "review_sha256": digest(previous_review.read_bytes()),
                "receipt_root": str(old_root),
                "receipt_sha256": digest((old_root / "receipt.json").read_bytes()),
            },
        )
    s.pop("probe_attempts", None)
    s.pop("agent_attempts", None)
    review.update(
        scope=s,
        status="REQUESTED_NOT_AUTHORIZED",
        execution_ready=True,
        support_manifest=manifest,
        environment_sha256=content_hash(s),
        commands={
            "probe": edge_command(s, "probe", 3 * 1024**3),
            "agent": edge_command(s, "agent", 3 * 1024**3),
            "adapted": edge_command(s, "agent", 2 * 1024**3),
        },
        authorization_subjects=approval_subjects(s),
    )
    review["content_approval"] = dict(
        review["content_approval"], environment_sha256=content_hash(s)
    )
    if lifecycle:
        review["commands"].pop("adapted")
    if mid_processing:
        review["commands"].pop("probe")
    review["completion_contract"] = {
        "sequence": [
            "ABI probe",
            "measured baseline Harness",
            "CandidatePlanner RAM-only candidate",
            "Host Manager actual runner Handle and checkpoint",
            "two warmups plus five ABBA blocks",
            "authenticate all receipts",
            "block bootstrap",
            "independent aggregate SQLite restore",
        ],
        "benchmark_operations": 22,
        "harness_operations": 5,
        "probe_operations": 5,
        "scheduler_operations": 5,
        "maximum_total_operations": 37,
        "unknown_or_missing_final_metrics": "HOLD",
        "failures_counted": True,
        "benchmark_failure": "Trial HOLD; no dropped runs or replacement beyond 22 operations",
        "statistics_scope": "Agent process start to reap, not per-frame latency",
        "memory_scope": "wait4 process lifetime RSS, kernel swap disabled; cgroup limits sampled separately",
        "storage_scope": "Measured final writable snapshot plus fixed retained input, not lifetime storage peak",
        "functional_scope": "120 frames, strict Collector and complete events/clips CSV content hashes",
        "arm64": "Static report only; wrong architecture is not compatible or device verified",
    }
    if lifecycle:
        review["completion_contract"] = {
            "sequence": [
                "one bounded x86 ABI context probe",
                "HostHarnessManager active Stop",
                "guest SIGTERM delivery proof",
                "empty process group/cgroup",
                "Drain/Audit/Receipt/SQLite independent restore",
            ],
            "scheduler_operations": 10,
            "probe_operations": 1,
            "maximum_total_operations": 11,
            "arm64_execution": False,
            "processing_before_stop": "UNKNOWN_UNLESS_MEASURED; startup Stop is a distinct scope",
            "missed_stop_window": "FAILED_CHARGED_ATTEMPT_NOT_SUCCESS",
        }
    if mid_processing:
        review["completion_contract"] = {
            "sequence": [
                "verify pinned R2 native ABI proof without reusing execution grants",
                "original Agent realtime CLI plus read-only source-frame observer",
                "observed frames>=2 and SIGTERM stack within active source frame loop",
                "interrupted files classified without completed promotion",
                "Host Manager Stop/cleanup/Receipt/Audit/SQLite independent restore",
            ],
            "scheduler_operations": 10,
            "maximum_total_operations": 10,
            "x86_probe_operations": 0,
            "ARM64_probe_operations": 0,
            "native_apply_instruction_claim": False,
            "partial_result_is_completed": False,
        }
    for p in (
        Path(__file__),
        binding,
        old_created,
        project / "scripts/run_edge_validation.py",
        project / "scripts/run_vision_integrated_review.py",
        project / "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/input/input.avi",
    ):
        review["bound_files"][str(p.absolute())] = digest(p.read_bytes())
    if lifecycle:
        for p in (
            project / "scripts/run_scheduler_lifecycle_review.py",
            previous_review.parent / "live-final-report.md",
            previous_review.parent / "live-final-report.json",
        ):
            review["bound_files"][str(p)] = digest(p.read_bytes())
    if mid_processing:
        for name in [
            "receipt.json",
            "probe-journal.json",
            "independent-restore.json",
            "audit.sqlite3",
            "session.sqlite",
        ]:
            p = Path(s["abi_reuse"]["receipt_root"]) / name
            review["bound_files"][str(p)] = digest(p.read_bytes())
    for p in (
        root / "arm64-static-manifest.json",
        evidence_root / "x86_64/compatibility.json",
        evidence_root / "x86_64/hardware-profile.json",
        evidence_root / "aarch64/hardware-profile.json",
    ):
        review["bound_files"][str(p)] = digest(p.read_bytes())
    save_once(root / "execution-approval-request.json", review)
    sha = digest((root / "execution-approval-request.json").read_bytes())
    context_type = EdgeDispatchContext
    if lifecycle:
        from adaptive_agent_harness.porting.scheduler_lifecycle import LifecycleDispatchContext

        context_type = LifecycleDispatchContext
    if mid_processing:
        from adaptive_agent_harness.porting.mid_processing import MidProcessingDispatchContext

        context_type = MidProcessingDispatchContext
    context = context_type(
        root / "execution-approval-request.json",
        sha,
        "scheduler" if mid_processing else "probe",
        root / "authorization.json",
    )
    context.validate(context.path, sha)
    save_once(
        root / "preparation-verification.json",
        {
            "review_sha256": sha,
            "static_preflight": "PASS",
            "new_session_open": False,
            "Docker_calls": 0,
            "benchmark_runs": 0,
            "agent_runs": 0,
            "fresh_grants_required": True,
            "content_11_new_environment_approval_required": True,
        },
    )
    return {"review": str(root / "execution-approval-request.json"), "sha256": sha}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--lifecycle", action="store_true")
    parser.add_argument("--mid-processing", action="store_true")
    parser.add_argument(
        "--reuse-review",
        type=Path,
        default=Path(
            "artifacts/phase16-k-integrated-standalone-20261028/approval-final/execution-approval-request.json"
        ),
    )
    args = parser.parse_args()
    print(
        json.dumps(
            prepare(
                args.output,
                args.reuse_review,
                lifecycle=args.lifecycle,
                mid_processing=args.mid_processing,
            ),
            indent=2,
        )
    )
