"""Exact separately-approved ABBA execution; this command never grants permission."""

import argparse
import hashlib
import json
from pathlib import Path

from adaptive_agent_harness.benchmark.paired import PairedBenchmarkRunner, analyze
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.paired_benchmark import PairedBenchmarkPlan
from adaptive_agent_harness.harness._utils import read_regular


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--approval-id", required=True)
    args = parser.parse_args()
    raw, _ = read_regular(args.plan.parent, args.plan.name, 131072, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != args.plan_sha256:
        raise ValueError("ABBA_PLAN_FILE_CHANGED")
    grant, _ = read_regular(args.approval.parent, args.approval.name, 16384, reject_hardlinks=True)
    approval = IntegrationApproval.model_validate_json(grant)
    if str(approval.approval_id) != args.approval_id:
        raise ValueError("ABBA_APPROVAL_ID_CHANGED")
    state = PairedBenchmarkRunner().run(PairedBenchmarkPlan.model_validate_json(raw), approval)
    print(json.dumps({"status": state.status, "comparison": analyze(state)}))
    return 0 if state.status == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
