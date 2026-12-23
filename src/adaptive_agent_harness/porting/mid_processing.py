"""R4 exact prior-native-ABI evidence reuse, never reuse of execution grants."""

import json
import sqlite3
from pathlib import Path
from typing import Literal

from adaptive_agent_harness.porting.edge_validation_review import EdgeDispatchContext
from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
from adaptive_agent_harness.porting.vision_standalone_review import digest
from adaptive_agent_harness.runtime.scheduler_lifecycle import (
    STOP_CONTRACT,
    LifecycleAuthority,
    LifecycleSessionPolicy,
)

MID_CONTRACT = dict(
    STOP_CONTRACT,
    trigger="OBSERVED_FRAME_PROGRESS",
    minimum_processed_frames=2,
    maximum_processed_frames=119,
    signal_stack_must_be_in_active_frame_loop=True,
    source_modification=False,
    observer="READ_ONLY_SYS_SETTRACE_AND_SIGNAL_STACK",
    original_cli_addition=["--experiment-kind", "realtime"],
    exact_native_apply_instruction_verified=False,
)


def verify_abi_reuse(scope: dict) -> dict:
    ref = scope.get("abi_reuse")
    if not isinstance(ref, dict) or not {
        "review_path",
        "receipt_root",
        "review_sha256",
        "receipt_sha256",
    } <= set(ref):
        raise ValueError("MID_ABI_REUSE_REFERENCE_REQUIRED")
    path, root = Path(ref["review_path"]), Path(ref["receipt_root"])
    if digest(path.read_bytes()) != ref["review_sha256"]:
        raise ValueError("INTEGRITY_MID_ABI_REVIEW_CHANGED")
    old = json.loads(path.read_bytes())
    if root != Path(old["scope"]["execution_root"]):
        raise ValueError("MID_ABI_ROOT_MISMATCH")
    for key in (
        "image_id",
        "static_lock_sha256",
        "runtime_manifest_sha256",
        "agent_source_sha256",
        "library_search_path",
        "input_sha256",
    ):
        if scope[key] != old["scope"][key]:
            raise ValueError("MID_ABI_CONTEXT_CHANGED:" + key)
    receipt = json.loads((root / "receipt.json").read_bytes())
    assessment = json.loads((root / "live-execution-assessment.json").read_bytes())
    if (
        digest((root / "receipt.json").read_bytes()) != ref["receipt_sha256"]
        or receipt["review_sha256"] != ref["review_sha256"]
        or receipt["session_id"] != old["scope"]["session_id"]
        or receipt["failures"]
        or assessment["status"] != "LIFECYCLE_ABI_VERIFIED"
        or assessment["receipt_sha256"] != ref["receipt_sha256"]
        or receipt["audit_sha256"] != digest((root / "audit.sqlite3").read_bytes())
        or json.loads((root / "independent-restore.json").read_bytes())["exit_code"] != 0
    ):
        raise ValueError("MID_ABI_PRIOR_EVIDENCE_UNVERIFIED")
    verify_attempt_audit(root / "audit.sqlite3", receipt["audit"]["committed"])
    journal = json.loads((root / "probe-journal.json").read_bytes())
    outcome = receipt["outcomes"][0]
    if digest((root / "probe-journal.json").read_bytes()) != outcome["journal_sha256"]:
        raise ValueError("INTEGRITY_MID_ABI_JOURNAL_CHANGED")
    if journal["container_exit_code"] != 0 or outcome["exit_code"] != 0:
        raise ValueError("MID_ABI_PRIOR_PROCESS_FAILED")
    for suffix in ("created", "finished"):
        if digest((root / f"probe-{suffix}.json").read_bytes()) != journal[f"host_{suffix}_sha256"]:
            raise ValueError("INTEGRITY_MID_ABI_KERNEL_EVIDENCE_CHANGED")
    if json.loads((root / "probe-created.json").read_bytes())["Image"] != scope["image_id"]:
        raise ValueError("MID_ABI_PRIOR_IMAGE_MISMATCH")
    stages = {r.get("stage"): r for r in journal["records"]}
    for key in (
        "runtime-bytes",
        "agent-bytes",
        "versions",
        "dynamic-loader",
        "schema",
        "decoder",
        "guest-cleanup",
    ):
        if stages.get(key, {}).get("status") != "PASS":
            raise ValueError("MID_ABI_STAGE_UNVERIFIED:" + key)
    from adaptive_agent_harness.runtime.scheduler_lifecycle import (
        LifecycleAuthority,
        LifecycleSessionPolicy,
    )

    obj = LifecycleAuthority.__new__(LifecycleAuthority)
    obj.policy = LifecycleSessionPolicy.model_validate_json(
        (root / "session-policy.json").read_bytes()
    )
    if (
        obj.policy.review_sha256 != ref["review_sha256"]
        or str(obj.policy.session_id) != old["scope"]["session_id"]
    ):
        raise ValueError("MID_ABI_PRIOR_POLICY_MISMATCH")
    obj.db = sqlite3.connect("file:" + str(root / "session.sqlite") + "?mode=ro", uri=True)
    try:
        state = obj.snapshot()
    finally:
        obj.close()
    if (
        not state["completed"]
        or state["halted"]
        or not any(
            e["kind"] == "RESULT"
            and e.get("phase") == "probe"
            and e.get("accepted")
            and e.get("run_id") == outcome["run_id"]
            and e.get("receipt_sha256") == outcome["journal_sha256"]
            for e in state["events"]
        )
    ):
        raise ValueError("MID_ABI_PRIOR_LEDGER_UNVERIFIED")
    return {"native_ABI_evidence_reused": True, "old_execution_grants_reused": False}


class MidProcessingPolicy(LifecycleSessionPolicy):
    authority: Literal["EXPLICIT_USER_PHASE17_R4_MID_PROCESSING"] = (
        "EXPLICIT_USER_PHASE17_R4_MID_PROCESSING"
    )
    max_runs: Literal[10] = 10


class MidProcessingAuthority(LifecycleAuthority):
    counters = {"scheduler": 10}
    requires_probe = False

    def __init__(self, *args, scope, **kwargs):
        verify_abi_reuse(scope)
        super().__init__(*args, scope=scope, **kwargs)


class MidProcessingDispatchContext(EdgeDispatchContext):
    protocol = "PHASE17_R4_MID_PROCESSING_STOP_V1"
    counters = MidProcessingAuthority.counters
    policy_type = MidProcessingPolicy
    authority_class = MidProcessingAuthority

    def validate(self, path, expected, *, fresh=True):
        view = super().validate(path, expected, fresh=fresh)
        if view["scope"].get("stop_contract") != MID_CONTRACT:
            raise ValueError("MID_PROCESSING_CONTRACT_CHANGED")
        verify_abi_reuse(view["scope"])
        return view
