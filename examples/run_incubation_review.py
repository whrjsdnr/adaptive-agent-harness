"""Exact approved Phase 8C command. All Agent execution goes through Host FIFO."""

import argparse
import hashlib
import json
import signal
import sys
import time
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.adaptation import (
    AdaptationBudget,
    ApprovedCandidateRequest,
)
from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    OnboardedAgent,
    PlatformConfiguration,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.orchestration.host_runner import HostBaselineRunner
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.execution_review import (
    accept_reviewed_request,
    execution_policy_binding,
)
from adaptive_agent_harness.porting.incubation_review import (
    measured_summary,
    read_baseline,
    require_comparable_baseline,
    trial_commands,
)
from adaptive_agent_harness.porting.manager import CandidatePackage, PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def validate_review(path: Path, digest: str):
    no_symlink_ancestors(path)
    if path.stat().st_nlink != 1 or sha(path) != digest:
        raise ValueError("EXACT_REVIEW_SHA_REQUIRED")
    review = json.loads(path.read_bytes())
    if review["phase"] != "8C" or review["stage"] not in ("BASELINE", "CANDIDATES"):
        raise ValueError("PHASE8C_REVIEW_REQUIRED")
    if implementation_hash() != review["implementation_sha256"]:
        raise ValueError("EXECUTION_IMPLEMENTATION_CHANGED")
    for filename, expected in review["protected_files"].items():
        if sha(filename) != expected:
            raise ValueError("PROTECTED_INPUT_CHANGED")
    if sha(review["workload_file"]) != review["workload_sha256"]:
        raise ValueError("WORKLOAD_CHANGED")
    record = OnboardedAgent.model_validate(review["registration"])
    records = {record.context.harness_id: record}
    for candidate in review["candidate_reviews"]:
        derived = OnboardedAgent.model_validate(candidate["registration"])
        records[derived.context.harness_id] = derived
    for enrolled in records.values():
        verify_onboarding(PortingManager(), enrolled)
    tickets = tuple(IntegratedExecutionRequest.model_validate(t) for t in review["tickets"])
    maximum = 4 if review["stage"] == "BASELINE" else 12
    if not 1 <= len(tickets) <= maximum or len({t.context.run_id for t in tickets}) != len(tickets):
        raise ValueError("INVALID_RUN_COUNT")
    if len(review["commands"]) != len(tickets):
        raise ValueError("COMMAND_COUNT_MISMATCH")
    configuration = PlatformConfiguration.model_validate(review["configuration"])
    policy_bindings = [
        execution_policy_binding(configuration, records[t.context.harness_id], t) for t in tickets
    ]
    if review.get("policy_bindings") != policy_bindings:
        raise ValueError("EXECUTION_POLICY_BINDING_MISMATCH")
    execution_root = Path(review["execution_root"])
    no_symlink_ancestors(execution_root)
    if execution_root.parent != path.parent or execution_root.exists():
        raise ValueError("EXECUTION_ALREADY_ATTEMPTED_OR_PATH_CHANGED")
    for index, ticket in enumerate(tickets):
        ticket.runtime_approval.require_current()
        output = Path(ticket.output_directory)
        no_symlink_ancestors(output)
        if output.exists() or not output.is_relative_to(path.parent) or output == path.parent:
            raise ValueError("OUTPUT_NOT_FRESH_OR_OUTSIDE_REVIEW")
        if ticket.baseline_plan.input_sha256 != review["workload_sha256"]:
            raise ValueError("WORKLOAD_BINDING_MISMATCH")
        enrolled = records[ticket.context.harness_id]
        if (
            trial_commands(enrolled, ticket, docker_binary=review["docker_binary"])
            != review["commands"][index]
        ):
            raise ValueError("REVIEW_COMMAND_CHANGED")
        if any(g.status != "REQUESTED" for g in ticket.approvals):
            raise ValueError("NEW_REQUESTED_APPROVAL_REQUIRED")
    if review["stage"] == "CANDIDATES":
        if sha(review["baseline_db"]) != review["baseline_db_sha256"]:
            raise ValueError("BASELINE_DB_CHANGED")
        _, baseline = read_baseline(
            Path(review["baseline_db"]), tuple(UUID(i) for i in review["baseline_run_ids"])
        )
        require_comparable_baseline(record, baseline)
    return review, record, tickets


def run(review, record, tickets, digest):
    execution_root = Path(review["execution_root"])
    execution_root.mkdir(mode=0o700, exist_ok=False)  # Once-only claim, before any external effect.
    deadline = time.monotonic() + review["total_seconds"] - 20
    config = PlatformConfiguration.model_validate(review["configuration"])
    approved = tuple(
        accept_reviewed_request(
            t, review_sha256=digest, actor_reference="explicit Phase 8C exact review approval"
        )
        for t in tickets
    )
    for ticket in tickets:
        path = Path(ticket.output_directory)
        if not path.parent.exists():
            path.parent.mkdir(mode=0o700)
        path.mkdir(mode=0o700, exist_ok=False)
    db = (
        Path(review["baseline_db"])
        if review["stage"] == "CANDIDATES"
        else execution_root / "central.sqlite"
    )
    store = SQLiteHarnessStateStore(db)
    platform = None
    try:
        if review["stage"] == "BASELINE":
            platform = IntegratedHarnessPlatform(
                store,
                config,
                availability=sample_admission_pool(config.capacity, {}),
                host_id=record.host.host_id,
            )
            platform.register(record)
        else:
            platform = IntegratedHarnessPlatform.resume(store)

        def availability():
            return sample_admission_pool(
                config.capacity, platform.host.resource_snapshot().reservations
            )

        if review["stage"] == "BASELINE":
            results = HostBaselineRunner(
                platform, approved, availability=availability, stop_on_failed_run=True
            ).run(
                Path(record.package_directory),
                approval=approved[0].runtime_approval.execution,
                agent=record.agent,
                host=record.host,
                target=record.target,
                plan=BaselinePlan.model_validate(review["baseline_plan"]),
                max_total_seconds=deadline - time.monotonic(),
            )
            if len(results) != len(tickets):
                raise ValueError("INCOMPLETE_BASELINE")
            require_comparable_baseline(record, results)
            report = {"candidate_decisions": [], "next_stage": "NEW_CANDIDATE_REVIEW_REQUIRED"}
        else:
            baseline = platform.baseline_results(tuple(UUID(i) for i in review["baseline_run_ids"]))
            require_comparable_baseline(record, baseline)
            packages, requests = {}, []
            for entry in review["candidate_reviews"]:
                if entry["status"] != "REQUESTED":
                    raise ValueError("CANDIDATE_REVIEW_STATE_INVALID")
                request = ApprovedCandidateRequest(
                    plan=entry["plan"], authorization=entry["authorization"]
                )
                derived = OnboardedAgent.model_validate(entry["registration"])
                packages[request.plan.candidate.candidate_id] = CandidatePackage(
                    Path(derived.package_directory), derived.specification, None
                )
                requests.append(request)
            experiments = execution_root / "experiments"
            experiments.mkdir(mode=0o700)
            engine = platform.incubation_engine(
                tickets=approved,
                packages=packages,
                experiment_directory=experiments,
                availability=availability,
                stop_on_failed_run=True,
            )
            adaptation = engine.run(
                requests,
                baseline_package=Path(record.package_directory),
                baseline=baseline,
                agent=record.agent,
                host=record.host,
                target=record.target,
                output_root=execution_root,
                budget=AdaptationBudget.model_validate(review["budget"]),
            )
            results = tuple(r for o in adaptation.outcomes for r in o.results)
            report = {
                "incubation": adaptation.model_dump(mode="json"),
                "candidate_decisions": [
                    {
                        "candidate_id": str(o.request.plan.candidate.candidate_id),
                        "decision": "ACCEPT"
                        if o.status == "IMPROVED"
                        else "REJECT"
                        if o.status in ("REGRESSED", "INVALID", "UNSUPPORTED")
                        else "HOLD",
                        "reasons": o.reasons,
                        "resource_patch": o.request.plan.patch.model_dump(mode="json"),
                    }
                    for o in adaptation.outcomes
                ],
            }
        if platform.host.resource_snapshot().reservations:
            raise ValueError("RESERVATIONS_REMAIN")
        for filename, expected in review["protected_files"].items():
            if sha(filename) != expected:
                raise ValueError("PROTECTED_INPUT_CHANGED_AFTER_EXECUTION")
        # Receipt identities and hashes are checked again via the public platform API.
        platform.baseline_results(tuple(r.runtime.run_id for r in results))
        write_new(
            execution_root / "outcome.json",
            {
                "review_sha256": digest,
                "stage": review["stage"],
                "scope": "REAL_SMALL_AGENT_ONLY",
                "measurements": measured_summary(
                    results, completed_units=review["completed_units"]
                ),
                "phase6a": "BLOCKED/INCONCLUSIVE",
                **report,
            },
        )
    except BaseException as exc:
        write_new(
            execution_root / "failure.json",
            {
                "exception_type": type(exc).__name__,
                "code": str(exc)
                if str(exc).replace("_", "").isalnum() and str(exc).isupper()
                else "EXECUTION_STOPPED",
                "retry": False,
                "outcome": "INCONCLUSIVE",
                "review_sha256": digest,
            },
        )
        raise
    finally:
        try:
            if platform is not None:
                try:
                    # Only this batch; cancellation is not proof of termination.
                    for ticket in approved:
                        if ticket.context.run_id in platform.host.resource_snapshot().reservations:
                            platform.cancel(ticket.context.run_id)
                finally:
                    platform.close()
        finally:
            store.close()
    with SQLiteHarnessStateStore(db, read_only=True) as read_only:
        restored = read_only.load()
        if restored.host.reservations:
            raise ValueError("RESTORED_RESERVATIONS_REMAIN")
        write_new(
            execution_root / "restore-verification.json",
            {
                "local_audit_chain": "PASS",
                "runs": len(restored.runs),
                "experiment_references": len(restored.experiments),
                "reservations": 0,
                "audit_events": len(restored.reports.audit),
                "automatic_reexecution": False,
            },
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    parser.add_argument("--execute-approved", action="store_true")
    args = parser.parse_args()
    if not args.execute_approved:
        raise ValueError("EXPLICIT_EXECUTION_APPROVAL_REQUIRED")
    review, record, tickets = validate_review(args.review.absolute(), args.approved_sha256)
    expected = [
        args.approved_sha256 if x == "<this-file-sha256>" else x for x in review["command"][4:]
    ]
    if expected != [sys.executable, *sys.argv]:
        raise ValueError("EXACT_COMMAND_REQUIRED")

    def terminate(_signum, _frame):
        raise TimeoutError("REVIEW_DEADLINE_REACHED")

    signal.signal(signal.SIGTERM, terminate)
    run(review, record, tickets, args.approved_sha256)


if __name__ == "__main__":
    main()
