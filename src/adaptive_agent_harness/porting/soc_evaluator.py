"""Container-only driver for the existing SOC synthetic scenario.

Importing this module does not import SOC or execute an Agent. Its exact source
is embedded in a separately approved Harness; it never modifies Agent code.
"""

import asyncio
import importlib.metadata
import json
import os
import stat
import sys
import time
from pathlib import Path

EXPECTED_FACTS = {
    "scenario": "b",
    "synthetic": True,
    "incidents": 1,
    "waiting_for_human": True,
    "terminal": False,
    "assessment_severity": "high",
    "incident_severity": "info",
    "read_tool_results": 1,
    "reported_failures": 3,
    "reported_successes": 0,
    "tool_evidence_bound": True,
    "decision_present": True,
    "model_coverage": ["not_run"],
    "trace_valid": True,
    "response_execution": 0,
    "human_reviews": 0,
    "human_review_requests": 0,
    "promotions": 0,
    "integrity": "ok",
}


def validate_facts(facts: dict) -> dict:
    """Require actual semantic evidence and its types, never an exit message."""
    if json.dumps(facts, sort_keys=True) != json.dumps(EXPECTED_FACTS, sort_keys=True):
        raise ValueError("SOC_FUNCTIONAL_CONTRACT_FAILED")
    return facts


def expected_stdout() -> str:
    return json.dumps(EXPECTED_FACTS, sort_keys=True, separators=(",", ":")) + "\n"


def read_cases(path: str) -> list[dict]:
    if path != "/opt/data/input.jsonl":
        raise ValueError("SOC_DATA_PATH_REJECTED")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o222 or info.st_size > 4096:
            raise ValueError("SOC_DATA_ACCESS_REJECTED")
        lines = stream.read(4097).splitlines()
    if len(lines) != 10:
        raise ValueError("SOC_DATA_RECORD_COUNT")
    cases = [json.loads(line) for line in lines]
    if any(case != {"scenario": "b"} for case in cases):
        raise ValueError("SOC_DATA_SCHEMA_REJECTED")
    return cases


def validate_dependencies() -> None:
    for requirement in Path("/opt/harness/dependency-lock.txt").read_text().splitlines():
        name, version = requirement.split("==")
        if importlib.metadata.version(name) != version:
            raise ValueError("SOC_INSTALLED_DEPENDENCY_MISMATCH")


def batch_stdout() -> str:
    return (
        json.dumps(
            {"cases": 10, "results": [EXPECTED_FACTS] * 10}, sort_keys=True, separators=(",", ":")
        )
        + "\n"
    )


def inspect_result(service, value) -> dict:
    if len(value.incidents) != 1:
        raise ValueError("SOC_INCIDENT_COUNT")
    identity = value.incidents[0]
    checkpoint = service.checkpoint(identity)
    state = service.incident(identity).state
    if len(state.evidence) != 1:
        raise ValueError("SOC_TOOL_EVIDENCE_COUNT")
    evidence = state.evidence[0]
    envelope = json.loads(evidence.raw_data)
    payload = envelope["output"]
    receipt = service.ingestion.load(identity)
    assessment = checkpoint.artifacts.assessment
    if assessment is None:
        raise ValueError("SOC_ASSESSMENT_MISSING")
    # The existing reader verifies trace hashes, sequence and snapshot lineage.
    trace = service.trace(identity)
    if not trace.entries or checkpoint.artifacts.execution_intent_id is not None:
        raise ValueError("SOC_WORKFLOW_BOUNDARY_FAILED")
    with service.store.database.transaction(write=False) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        execution = connection.execute("SELECT count(*) FROM execution_records").fetchone()[0]
        reviews = connection.execute("SELECT count(*) FROM reviews").fetchone()[0]
        requests = connection.execute("SELECT count(*) FROM review_requests").fetchone()[0]
        promotions = connection.execute("SELECT count(*) FROM authorizations").fetchone()[0]
    return {
        "scenario": "b",
        "synthetic": receipt.event.synthetic and receipt.event.source == "synthetic-demo",
        "incidents": len(value.incidents),
        "waiting_for_human": checkpoint.result.waiting_for_human,
        "terminal": checkpoint.result.terminal,
        "assessment_severity": assessment.threat_assessment.severity,
        "incident_severity": state.severity,
        "read_tool_results": len(state.evidence),
        "reported_failures": payload.get("reported_failures"),
        "reported_successes": payload.get("reported_successes"),
        "tool_evidence_bound": (
            evidence.incident_id == identity
            and evidence.tool_name == envelope.get("tool_name") == "read_demo_authentication"
            and payload.get("canonical_digest") == receipt.canonical_digest
            and payload.get("source") == "synthetic-demo"
        ),
        "decision_present": checkpoint.artifacts.decision is not None,
        "model_coverage": [entry.status for entry in assessment.model_derived_context.coverage],
        "trace_valid": bool(trace.entries),
        "response_execution": execution,
        "human_reviews": reviews,
        "human_review_requests": requests,
        "promotions": promotions,
        "integrity": integrity,
    }


def main() -> None:
    # Additional accident prevention, not an approval token or a Docker sandbox.
    if os.geteuid() != 65532 or not Path("/.dockerenv").is_file() or len(sys.argv) != 2:
        raise ValueError("APPROVED_SOC_CONTAINER_REQUIRED")
    started = time.perf_counter()
    cases = read_cases(sys.argv[1])
    delivery_seconds = time.perf_counter() - started
    validate_dependencies()
    directory = Path("/tmp/soc-harness")
    if directory.exists():
        raise ValueError("SOC_FRESH_STATE_REQUIRED")
    # Intentionally delayed until actual, separately approved container execution.
    from soc_agent.demo.command_center import open_demo, seed

    directory.mkdir(mode=0o700)
    results = []
    for index, case in enumerate(cases):
        current = directory / str(index)
        value = asyncio.run(seed(current, case["scenario"]))
        results.append(validate_facts(inspect_result(open_demo(current), value)))
    print(
        json.dumps(
            {"cases": len(results), "results": results}, sort_keys=True, separators=(",", ":")
        )
    )
    print(
        json.dumps(
            {"contract": "soc-data-read:v1", "records": len(cases), "seconds": delivery_seconds}
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
