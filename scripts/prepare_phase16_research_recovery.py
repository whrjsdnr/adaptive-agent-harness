"""Prepare a new review over offline recovery evidence, without execution grants."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.prepare_phase16_research_oci import prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--recovery-evidence", type=Path, required=True)
    parser.add_argument("--parent-ledger", type=Path, required=True)
    parser.add_argument("--parent-session", required=True)
    parser.add_argument("--persistent-audit", action="store_true")
    parser.add_argument("--durability-barrier", action="store_true")
    parser.add_argument("--reuse-local-base", type=Path)
    parser.add_argument("--reuse-base-receipt", type=Path)
    args = parser.parse_args()
    root = Path.cwd().resolve()
    parent, evidence = args.parent_ledger.absolute(), args.recovery_evidence.absolute()
    prior = (
        root
        / "artifacts/phase16-r1-research-standalone-20261023/standalone-placement-registration.json"
    )
    agent_hash = json.loads(prior.read_bytes())["agent"]["source"]["content_sha256"]
    data = json.loads(evidence.read_bytes())
    if (
        data.get("offline_recovery_verified") is not True
        or data.get("execution_authority") is not False
    ):
        raise ValueError("RESEARCH_OFFLINE_RECOVERY_EVIDENCE_REQUIRED")
    recovery = {
        "parent_session_id": args.parent_session,
        "parent_ledger": str(parent),
        "parent_ledger_sha256": hashlib.sha256(parent.read_bytes()).hexdigest(),
        "recovery_evidence_path": str(evidence),
        "recovery_evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
        "agent_source_sha256": agent_hash,
    }
    result = prepare(
        root,
        args.output.absolute(),
        recovery=recovery,
        persistent_audit=args.persistent_audit or args.durability_barrier,
        durability_barrier=args.durability_barrier,
        reuse_local_base=args.reuse_local_base.absolute() if args.reuse_local_base else None,
        reuse_base_receipt=args.reuse_base_receipt.absolute() if args.reuse_base_receipt else None,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
