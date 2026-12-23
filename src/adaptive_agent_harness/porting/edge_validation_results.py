"""Authenticate existing Vision receipts before deriving R1 measurement evidence."""

import csv
import json
import math
import sqlite3
import statistics
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.edge_validation import EdgeBenchmarkRecord
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
from adaptive_agent_harness.porting.vision_results import collect_vision_result
from adaptive_agent_harness.porting.vision_standalone_review import digest
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def guest_protection_failure(records: list[dict], stderr: str) -> str | None:
    """Classify isolation/integrity/cleanup failures independently of Audit health."""
    stages = {r.get("stage"): r for r in records}
    errors = stderr + "\n" + "\n".join(str(r.get("error", "")) for r in records)
    for name in ("runtime-bytes", "agent-bytes"):
        if stages.get(name, {}).get("status") == "FAILED":
            return "INTEGRITY_R1_GUEST_FILE"
    if stages.get("imports-mounts", {}).get("status") == "FAILED":
        return "OWNERSHIP_R1_GUEST_MOUNT"
    if "runtime-bytes" in stages and stages.get("guest-cleanup", {}).get("status") != "PASS":
        return "CLEANUP_R1_GUEST_UNVERIFIED"
    if any(
        word in errors
        for word in (
            "VISION_INPUT_CHANGED",
            "VISION_GUEST_FILE_CHANGED",
            "VISION_SUPPORT_HELPER_CHANGED",
            "VISION_OUTPUT_LINK",
        )
    ):
        return "INTEGRITY_R1_GUEST_ARTIFACT"
    if "CLEANUP_R1_GUEST_FAILED" in errors:
        return "CLEANUP_R1_GUEST_FAILED"
    if any(
        word in errors
        for word in (
            "MemoryError",
            "Cannot allocate memory",
            "TIME_OR_STORAGE_LIMIT",
            "VISION_OUTPUT_BUDGET",
        )
    ):
        return "RESOURCE_R1_GUEST_LIMIT"
    return None


def functional_projection(run_root: Path, projection: dict) -> dict:
    """Exclude only reviewed run IDs/timing fields; retain raw hashes separately."""
    result = {}
    for name in ("benchmark_raw.csv", "benchmark_summary.csv"):
        with (run_root / name).open(newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames != projection[name]["columns"]:
                raise ValueError("EDGE_FUNCTIONAL_PROJECTION_HEADER_CHANGED")
            rows = list(reader)
        if any(None in row or None in row.values() for row in rows) or len(rows) > 120:
            raise ValueError("EDGE_FUNCTIONAL_PROJECTION_ROWS_INVALID")
        result[name] = [{key: row[key] for key in projection[name]["retained"]} for row in rows]
    config = json.loads((run_root / "effective_config.json").read_bytes())
    expected = "/work/results/runs/" + run_root.name + "/clips"
    if config["config"]["recording_dir"] != expected:
        raise ValueError("EDGE_FUNCTIONAL_RECORDING_PATH_CHANGED")
    config["config"]["recording_dir"] = "/work/results/runs/<RUN_ID>/clips"
    result["effective_config"] = config
    result["status"] = json.loads((run_root / "status.json").read_bytes())
    result["events"] = digest((run_root / "events.csv").read_bytes())
    result["clips"] = digest((run_root / "clips.csv").read_bytes())
    return result


def frame_latency(run_root: Path) -> dict:
    """Actual Agent total_ms for analyzed non-warmup frames, not publisher latency."""
    with (run_root / "benchmark_raw.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 120 or [int(r["frame_index"]) for r in rows] != list(range(120)):
        raise ValueError("EDGE_AGENT_FRAME_SEQUENCE_INVALID")
    measured = [
        r
        for r in rows
        if r["warmup"] == "False" and r["analyzed"] == "True" and r["dropped"] == "False"
    ]
    if len(measured) != 90:
        raise ValueError("EDGE_AGENT_INTERNAL_WARMUP_INTERVAL_CHANGED")
    values = [float(r["total_ms"]) / 1000 for r in measured]
    if any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("EDGE_AGENT_FRAME_LATENCY_INVALID")
    return {
        "frame_latency_p50_seconds": statistics.median(values),
        "frame_latency_p95_seconds": sorted(values)[math.ceil(len(values) * 0.95) - 1],
        "frame_latency_observations": len(values),
    }


def failed_operation(root: Path, review: dict, ledger: dict) -> dict:
    """Retain retryable setup failures; a Benchmark failure cannot be hidden."""
    no_symlink_ancestors(root)
    session = Path(review["scope"]["execution_root"])
    index = 0 if root == session else int(root.name.removeprefix("attempt-")) - 1
    starts = [e for e in ledger["events"] if e["kind"] == "RESERVE"]
    start = starts[index]
    receipt = json.loads((root / "receipt.json").read_bytes())
    sha = digest((root / "receipt.json").read_bytes())
    assessment = json.loads((root / "live-execution-assessment.json").read_bytes())
    restored = json.loads((root / "independent-restore.json").read_bytes())
    if (
        receipt["status"] != "FAILED_RETRYABLE"
        or not receipt["failures"]
        or assessment["receipt_sha256"] != sha
        or restored["exit_code"] != 0
        or json.loads(restored["stdout"])["receipt_sha256"] != sha
        or receipt["session_id"] != review["scope"]["session_id"]
        or digest((root / "audit.sqlite3").read_bytes()) != receipt["audit_sha256"]
        or not any(
            e["kind"] == "RESULT"
            and e["run_id"] == start["run_id"]
            and e.get("accepted") is False
            and e["receipt_sha256"] == digest((root / "failure.json").read_bytes())
            for e in ledger["events"]
        )
    ):
        raise ValueError("EDGE_FAILED_OPERATION_EVIDENCE_CHANGED")
    verify_attempt_audit(root / "audit.sqlite3", receipt["audit"]["committed"])
    with SQLiteHarnessStateStore(root / "results.sqlite", read_only=True) as store:
        if store.load().artifacts.get("receipt.json") != sha:
            raise ValueError("EDGE_FAILED_OPERATION_SQLITE_CHANGED")
    return {
        "root": str(root),
        "operation": start["phase"],
        "accepted": False,
        "receipt_sha256": sha,
        "run_id": start["run_id"],
    }


def accepted_operation(root: Path, review: dict) -> dict:
    no_symlink_ancestors(root)
    if not root.is_relative_to(Path(review["scope"]["execution_root"])):
        raise ValueError("EDGE_OPERATION_OUTSIDE_SESSION")
    receipt = json.loads((root / "receipt.json").read_bytes())
    assessment = json.loads((root / "live-execution-assessment.json").read_bytes())
    proof = json.loads((root / "independent-restore.json").read_bytes())
    if (
        assessment["status"] != "R1_OPERATION_VERIFIED"
        or receipt["failures"]
        or proof["exit_code"] != 0
        or assessment["failures"]
    ):
        raise ValueError("EDGE_OPERATION_NOT_ACCEPTED")
    receipt_sha = digest((root / "receipt.json").read_bytes())
    if assessment["receipt_sha256"] != receipt_sha:
        raise ValueError("EDGE_OPERATION_RECEIPT_CHANGED")
    if receipt["session_id"] != review["scope"]["session_id"]:
        raise ValueError("EDGE_OPERATION_WRONG_SESSION")
    if digest((root / "audit.sqlite3").read_bytes()) != receipt["audit_sha256"]:
        raise ValueError("EDGE_OPERATION_AUDIT_CHANGED")
    verify_attempt_audit(root / "audit.sqlite3", receipt["audit"]["committed"])
    with SQLiteHarnessStateStore(root / "results.sqlite", read_only=True) as store:
        state = store.load()
        if not state or state.artifacts.get("receipt.json") != receipt_sha:
            raise ValueError("EDGE_OPERATION_STATE_CHANGED")
        if (
            str(state.agent.analysis.agent_id) != review["scope"]["source_registration_id"]
            or state.agent.analysis.source.content_sha256 != review["scope"]["agent_source_sha256"]
            or receipt["Agent_id"] != review["scope"]["agent_id"]
            or receipt["Harness_id"] != review["scope"]["harness_id"]
        ):
            raise ValueError("EDGE_OPERATION_AGENT_HARNESS_IDENTITY_CHANGED")
    with sqlite3.connect("file:" + str(root / "results.sqlite") + "?mode=ro", uri=True) as db:
        rows = db.execute("SELECT payload FROM vision_execution_results").fetchall()
        if len(rows) != 1 or json.loads(rows[0][0]) != receipt:
            raise ValueError("EDGE_OPERATION_STATE_PAYLOAD_CHANGED")
    (outcome,) = receipt["outcomes"]
    phase = outcome["phase"]
    journal = root / (phase + "-journal.json")
    if digest(journal.read_bytes()) != outcome["journal_sha256"] or outcome["exit_code"] != 0:
        raise ValueError("EDGE_OPERATION_JOURNAL_CHANGED")
    from adaptive_agent_harness.runtime.edge_validation import (
        EdgeValidationAuthority,
        EdgeValidationSessionPolicy,
    )

    session_root = Path(review["scope"]["execution_root"])
    authority = EdgeValidationAuthority.__new__(EdgeValidationAuthority)
    authority.policy = EdgeValidationSessionPolicy.model_validate_json(
        (session_root / "session-policy.json").read_bytes()
    )
    authority.db = sqlite3.connect(
        "file:" + str(session_root / "session.sqlite") + "?mode=ro", uri=True
    )
    try:
        ledger = authority.snapshot()
    finally:
        authority.close()
    if authority.policy.review_sha256 != receipt["review_sha256"] or not any(
        e["kind"] == "RESULT"
        and e.get("accepted") is True
        and e["run_id"] == outcome["run_id"]
        and e["receipt_sha256"] == outcome["journal_sha256"]
        and e["phase"] == assessment["operation"]
        for e in ledger["events"]
    ):
        raise ValueError("EDGE_OPERATION_LEDGER_RESULT_MISSING")
    if ledger["halted"]:
        raise ValueError("EDGE_OPERATION_SESSION_HALTED")
    host = json.loads(journal.read_bytes())
    for suffix, key in (("created", "host_created_sha256"), ("finished", "host_finished_sha256")):
        if digest((root / (phase + "-" + suffix + ".json")).read_bytes()) != host[key]:
            raise ValueError("EDGE_OPERATION_HOST_EVIDENCE_CHANGED")
    start = next(
        e for e in ledger["events"] if e["kind"] == "RESERVE" and e["run_id"] == outcome["run_id"]
    )
    selected = "probe" if phase == "probe" else "adapted" if start.get("arm") == "B" else "agent"
    if host["executed_argv_sha256"] != content_hash(review["commands"][selected]):
        raise ValueError("EDGE_OPERATION_EXECUTED_COMMAND_CHANGED")
    created = json.loads((root / (phase + "-created.json")).read_bytes())
    finished = json.loads((root / (phase + "-finished.json")).read_bytes())
    h = created["HostConfig"]
    ram = 2 * 1024**3 if selected == "adapted" else 3 * 1024**3
    if not (
        h["Memory"] == h["MemorySwap"] == ram
        and h["NanoCpus"] == 2000000000
        and h["PidsLimit"] == 128
        and h["NetworkMode"] == "none"
        and h["ReadonlyRootfs"]
        and h["CgroupnsMode"] == "private"
        and created["Image"] == review["scope"]["image_id"]
        and created["Config"]["User"] == "65532:65532"
        and created["Config"]["Labels"]["aah.session"] == review["scope"]["session_id"]
        and finished["State"]["ExitCode"] == 0
        and not finished["State"]["OOMKilled"]
        and not finished["State"]["Running"]
        and finished["State"]["Pid"] == 0
    ):
        raise ValueError("EDGE_OPERATION_RESOURCE_EVIDENCE_INVALID")
    records = host["records"]
    if phase == "probe":
        return {"operation": "probe", "receipt_sha256": receipt_sha, "outcome": outcome}
    plan = json.loads(Path(review["scope"]["support_root"], "guest-plan.json").read_bytes())
    runs = list((root / "outputs/runs").iterdir())
    if len(runs) != 1:
        raise ValueError("EDGE_OPERATION_RESULT_COUNT")
    collected = collect_vision_result(
        runs[0],
        expected_video_sha256=plan["input_sha256"],
        expected_frames=120,
        columns={k: tuple(v) for k, v in plan["output_columns"].items()},
    )
    if collected != json.loads((root / "collector.json").read_bytes()):
        raise ValueError("EDGE_OPERATION_COLLECTOR_CHANGED")
    for name, expected in receipt["output_files"].items():
        if digest((root / "outputs" / name).read_bytes()) != expected:
            raise ValueError("EDGE_OPERATION_OUTPUT_CHANGED")
    measurements = [r for r in records if r.get("stage") == "agent-measurement"]
    if len(measurements) != 1 or measurements[0]["status"] != "PASS":
        raise ValueError("EDGE_FINAL_WAIT4_MEASUREMENT_REQUIRED")
    measurement = measurements[0]["result"]
    if (
        digest(json.dumps(measurement, sort_keys=True, allow_nan=False).encode())
        != measurements[0]["output_sha256"]
    ):
        raise ValueError("EDGE_MEASUREMENT_HASH_INVALID")
    return {
        "operation": assessment["operation"],
        "receipt_sha256": receipt_sha,
        "outcome": outcome,
        "measurement": measurement,
        "collector": collected,
        "frame_latency": frame_latency(runs[0]),
        "functional_output_sha256": content_hash(
            {
                "source": review["scope"]["agent_source_sha256"],
                "input": plan["input_sha256"],
                "frames": collected["frames_processed"],
                "drops": collected["queue_drops"],
                "events": collected["file_sha256"]["events.csv"],
                "clips": collected["file_sha256"]["clips.csv"],
                "functional_projection": functional_projection(
                    runs[0], review["scope"]["functional_projection"]
                ),
            }
        ),
        "raw_output_sha256": content_hash(receipt["output_files"]),
    }


def require_candidate(session_root: Path, review: dict) -> dict:
    """Only a context-bound measured baseline can justify the reviewed RAM experiment.

    This is a candidate, never a claim of reduced minimum memory or optimization.
    Every real measured run must still pass the full runtime/output/resource gate.
    """
    candidate = json.loads((session_root / "candidate.json").read_bytes())
    from adaptive_agent_harness.contracts.adaptation import ExecutableCandidatePlan

    plan = ExecutableCandidatePlan.model_validate(candidate["planner"])
    if (
        plan.patch.field != "resource_limits.ram_bytes"
        or plan.patch.before != 3 * 1024**3
        or plan.patch.after != 2 * 1024**3
        or plan.candidate.baseline_agent_sha256 != review["scope"]["agent_source_sha256"]
        or str(plan.candidate.parent_harness_id) != review["scope"]["harness_id"]
        or content_hash(plan.experiment.baseline.model_dump(mode="json"))
        != content_hash(candidate["measured_baseline"])
    ):
        raise ValueError("EDGE_CANDIDATE_PLANNER_CONTEXT_CHANGED")
    with sqlite3.connect(
        "file:" + str(session_root / "session.sqlite") + "?mode=ro", uri=True
    ) as db:
        anchors = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events ORDER BY seq")]
    if not any(
        e["kind"] == "R1_CANDIDATE"
        and e["sha256"] == digest((session_root / "candidate.json").read_bytes())
        for e in anchors
    ):
        raise ValueError("EDGE_CANDIDATE_LEDGER_BINDING_MISSING")
    baseline = accepted_operation(Path(candidate["baseline_root"]), review)
    if (
        candidate["baseline_receipt_sha256"] != baseline["receipt_sha256"]
        or baseline["operation"] != "harness"
        or baseline["measurement"]["kernel_swap_disabled"] is not True
        or baseline["measurement"]["lifetime_peak_rss_bytes"] > 1024**3
        or type(baseline["measurement"].get("cgroup_memory_peak_at_agent_reap_bytes")) is not int
        or not 0 < baseline["measurement"]["cgroup_memory_peak_at_agent_reap_bytes"] <= 1024**3
        or candidate["before"] != 3 * 1024**3
        or candidate["after"] != 2 * 1024**3
    ):
        raise ValueError("EDGE_CANDIDATE_BASELINE_INVALID")
    return candidate


def plan_memory_candidate(baseline_root: Path, review: dict) -> dict:
    """Reuse CandidatePlanner after actual baseline; fixed resource-only experiment."""
    from adaptive_agent_harness.contracts.adaptation import ConfigurationPatch
    from adaptive_agent_harness.contracts.base import EvidenceKind
    from adaptive_agent_harness.contracts.incubation import (
        BenchmarkResult,
        ChangeScope,
        ExpectedEffect,
        ExperimentConditions,
        FunctionalValidation,
        Metric,
    )
    from adaptive_agent_harness.contracts.integration import OnboardedAgent
    from adaptive_agent_harness.contracts.optimization import (
        BottleneckFinding,
        ExperimentBudget,
        OptimizationHypothesis,
    )
    from adaptive_agent_harness.contracts.runtime import BaselinePlan
    from adaptive_agent_harness.harness._utils import canonical_json
    from adaptive_agent_harness.optimizer.planner import CandidatePlanner

    baseline = accepted_operation(baseline_root, review)
    if (
        baseline["operation"] != "harness"
        or baseline["measurement"]["kernel_swap_disabled"] is not True
        or baseline["measurement"]["lifetime_peak_rss_bytes"] > 1024**3
    ):
        raise ValueError("EDGE_BASELINE_HEADROOM_NOT_ESTABLISHED")
    peak = baseline["measurement"].get("cgroup_memory_peak_at_agent_reap_bytes")
    if type(peak) is not int or not 0 < peak <= 1024**3:
        raise ValueError("EDGE_CGROUP_HEADROOM_UNKNOWN_OR_INSUFFICIENT")
    binding = OnboardedAgent.model_validate_json(
        Path(review["scope"]["harness_binding"]).read_bytes()
    )
    run_id = UUID(baseline["outcome"]["run_id"])
    metrics = tuple(
        Metric(
            name=name,
            value=baseline["measurement"][key],
            unit=unit,
            evidence=EvidenceKind.MEASURED,
            source=str(baseline_root / "agent-journal.json"),
            run_id=run_id,
        )
        for name, key, unit in (
            ("wall_clock", "wall_seconds", "s"),
            ("cpu_time", "cpu_seconds_final", "s"),
            ("peak_rss", "lifetime_peak_rss_bytes", "bytes"),
        )
    )
    measured = BenchmarkResult(
        run_id=run_id,
        agent_id=binding.agent.agent_id,
        agent_source_sha256=binding.agent.source.content_sha256,
        harness_id=binding.specification.harness_id,
        harness_sha256=digest(canonical_json(binding.specification.model_dump(mode="json"))),
        host=binding.host,
        target=binding.target,
        execution_evidence=EvidenceKind.MEASURED,
        conditions=ExperimentConditions(
            input_sha256=review["scope"]["input_sha256"],
            evaluator_sha256=review["scope"]["measurement_sha256"],
            repetition=1,
            execution_mode="DOCKER",
            environment_sha256=review["environment_sha256"],
            data_fingerprints={
                "dependency_lock": review["scope"]["static_lock_sha256"],
                "payload_manifest": review["scope"]["runtime_manifest_sha256"],
            },
            notes=(
                "Existing Generated Harness with exact R1 explicit runtime recipe; no image build",
                "Agent process launch-to-reap including imports; not camera or frame latency",
            ),
        ),
        metrics=metrics,
        functional_validation=FunctionalValidation(
            status="PASS", test_result_references=(str(baseline_root / "collector.json"),)
        ),
    )
    hypothesis = OptimizationHypothesis(
        baseline_id=measured.benchmark_id,
        scope=ChangeScope.HARNESS,
        reason="Measured process and cgroup peak below 1GiB; test reduced 2GiB ceiling without performance claims",
        evidence_run_ids=(run_id,),
        changed_fields=("resource_limits.ram_bytes",),
        findings=(
            BottleneckFinding(
                kind="UNKNOWN",
                evidence_run_ids=(run_id,),
                observations=metrics,
                possible_causes=("Observed resource headroom; performance effect UNKNOWN",),
                uncertainty="HIGH",
                additional_measurements=("ABBA and full output/resource checks",),
            ),
        ),
        expected_effects=(
            ExpectedEffect(
                description="May reserve 1GiB less; speed and quality remain unverified"
            ),
        ),
    )
    candidate = CandidatePlanner().plan(
        hypothesis,
        ConfigurationPatch(
            field="resource_limits.ram_bytes", before=3 * 1024**3, after=2 * 1024**3
        ),
        baseline=measured,
        baseline_run_ids=(run_id,),
        specification=binding.specification,
        runtime_plan=BaselinePlan(
            input_sha256=review["scope"]["input_sha256"], timeout_seconds=120
        ),
        agent=binding.agent,
        target=binding.target,
        budget=ExperimentBudget(max_runs=22, max_total_seconds=28800),
        repetitions=10,
        warmups=1,
    )
    return {
        "baseline_root": str(baseline_root),
        "baseline_receipt_sha256": baseline["receipt_sha256"],
        "before": 3 * 1024**3,
        "after": 2 * 1024**3,
        "planner": candidate.model_dump(mode="json"),
        "measured_baseline": measured.model_dump(mode="json"),
        "optimization_verified": False,
    }


def benchmark_record(root: Path, review: dict, event: dict) -> EdgeBenchmarkRecord:
    result = accepted_operation(root, review)
    m = result["measurement"]
    if event["run_id"] != result["outcome"]["run_id"] or result["operation"] != "benchmark":
        raise ValueError("EDGE_BENCHMARK_LEDGER_BINDING_CHANGED")
    s = review["scope"]
    return EdgeBenchmarkRecord(
        run_id=UUID(event["run_id"]),
        order=event["order"],
        arm=event["arm"],
        block=event["block"],
        warmup=event["warmup"],
        evidence="MEASURED",
        source_sha256=s["agent_source_sha256"],
        input_sha256=s["input_sha256"],
        image_id=s["image_id"].removeprefix("sha256:"),
        dependency_lock_sha256=s["static_lock_sha256"],
        measurement_sha256=s["measurement_sha256"],
        configuration_sha256=content_hash(
            review["commands"]["agent" if event["arm"] == "A" else "adapted"]
        ),
        receipt_sha256=result["receipt_sha256"],
        functional_output_sha256=result["functional_output_sha256"],
        raw_output_sha256=result["raw_output_sha256"],
        started_monotonic=m["started_monotonic"],
        completed_monotonic=m["completed_monotonic"],
        wall_seconds=m["wall_seconds"],
        cpu_seconds_final=m["cpu_seconds_final"],
        lifetime_peak_rss_bytes=m["lifetime_peak_rss_bytes"],
        lifetime_peak_rss_swap_bytes=m["lifetime_peak_rss_swap_bytes"],
        kernel_swap_disabled=m["kernel_swap_disabled"],
        processed_frames=result["collector"]["frames_processed"],
        queue_drops=result["collector"]["queue_drops"],
        storage_bytes=s["storage"]["sealed_input_bytes"] + m["final_writable_storage_bytes"],
        exit_code=m["exit_code"],
        timed_out=False,
        oom=False,
        output_schema_verified=True,
        resource_limits_verified=True,
        audit_verified=True,
        independent_restore_verified=True,
        cleanup_verified=True,
        **result["frame_latency"],
    )
