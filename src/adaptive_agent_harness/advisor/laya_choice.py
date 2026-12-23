"""Pure official-Laya choice projection. Never imports ML packages or starts a Router."""

import json
import statistics
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorInput,
    ChoiceProbability,
    LayaChoiceSignal,
)
from adaptive_agent_harness.contracts.laya_choice import LayaChoiceInput
from adaptive_agent_harness.harness._utils import no_symlink_ancestors

QUESTION_ID = "harness_candidate"


def choice_execution_input(context, *, allow_simulated_fixture=False):
    """Model-facing compact string state, bound separately to full typed evidence.

    INITIAL is lossless JSON. ADAPTATION summarizes repetitions numerically;
    full metrics and opaque integrity digests remain in the AAH context/Receipt.
    Neither path changes the model sequence budget or Core validation.
    """
    payload = build_choice_input(context, allow_simulated_fixture=allow_simulated_fixture)
    state = payload["state"]
    if context.scoring.purpose == "ADAPTATION":
        # Model-facing numeric summaries, not an evidence/approval verifier.
        # The full original metrics and hashes stay in context and the Receipt;
        # the exact deterministic wire projection gets its own bound SHA-256.
        state = json.loads(json.dumps(state))
        state["projection"] = "ADAPTATION_BENCHMARK_SUMMARY_V2"
        state.pop("candidate_set_sha256")
        state["core_constraints"] = {
            "compatibility": "FIT",
            "resource_policy": "PASS",
            "change_scope": "HARNESS_PARALLELISM"
            if any(c.parallelism for c in context.candidates)
            else "HARNESS_RESOURCE_LIMITS",
            "applies_to_all_candidates": True,
        }
        for c in state["candidates"]:
            c.pop("compatibility_sha256")
            for field in ("core_verdict", "resource_policy", "change_scope", "resource_changes"):
                c.pop(field)
        # Before/after settings remain exact in baseline.resources/candidates.resources.
        budget = state["hardware"].get("budget")
        if isinstance(budget, dict) and "schema_version" in budget:
            budget.pop("schema_version")
            budget.pop("created_at", None)
        baseline = state["baseline"]
        baseline.pop("harness_sha256")
        baseline.pop("benchmark_sha256")
        groups = {}
        for m in baseline.pop("metrics"):
            groups.setdefault((m["name"], m["unit"]), []).append(m)
        baseline["metrics_summary"] = [
            {
                "name": name,
                "unit": unit,
                "count": len(items),
                "observed_count": sum(m["value"] is not None for m in items),
                "median": statistics.median([m["value"] for m in items if m["value"] is not None])
                if any(m["value"] is not None for m in items)
                else None,
                "min": min([m["value"] for m in items if m["value"] is not None], default=None),
                "max": max([m["value"] for m in items if m["value"] is not None], default=None),
                "evidence": sorted({m["evidence"] for m in items}),
            }
            for (name, unit), items in sorted(groups.items())
        ]
    if any(c.parallelism for c in context.candidates):
        runtimes = [c.parallelism for c in context.candidates]
        if any(p is None for p in runtimes):
            raise ValueError("LAYA_MIXED_PARALLEL_CONFIGURATION")
        state["parallel_runtime"] = {
            "mechanism": "PROCESS_POOL_SPAWN",
            "seed": 0,
            "work_hashes": 32000,
        }
        for c in state["candidates"]:
            c["worker_processes"] = c.pop("parallelism")["workers"]
        if state.get("baseline") and "parallelism" in state["baseline"]:
            state["baseline"]["worker_processes"] = state["baseline"].pop("parallelism")["workers"]
        for summary in (
            state.get("baseline", {}).get("metrics_summary", []) if state.get("baseline") else ()
        ):
            originals = [
                m
                for m in context.benchmark
                if m.name == summary["name"] and m.unit == summary["unit"]
            ]
            if len(originals) == 1 and originals[0].aggregation == "MEDIAN":
                m = originals[0]
                summary.update(
                    count=m.sample_count,
                    observed_count=m.sample_count,
                    min=m.sample_minimum,
                    max=m.sample_maximum,
                )
    compact = json.dumps(state, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if json.loads(compact) != state:
        raise ValueError("LAYA_CHOICE_SERIALIZATION_CHANGED")
    return {"state": compact, "questions": payload["questions"]}


def _plain(contract):
    if contract is None:
        return None
    return contract.model_dump(mode="json", exclude={"schema_version", "created_at"})


def build_choice_input(context, *, allow_simulated_fixture=False):
    context = AdvisorInput.model_validate_json(context.model_dump_json())
    binding = context.scoring
    if (
        binding is None
        or not 1 <= len(context.candidates) <= 3
        or any(c.compatibility != "FIT" or c.resource_policy != "PASS" for c in context.candidates)
    ):
        raise ValueError("LAYA_CHOICE_CORE_FIT_PASS_REQUIRED")
    if binding.benchmark_evidence == "SIMULATED" and not allow_simulated_fixture:
        raise ValueError("LAYA_CHOICE_SIMULATED_BASELINE_FORBIDDEN")
    if binding.purpose == "ADAPTATION" and binding.baseline_resources is None:
        raise ValueError("LAYA_CHOICE_BASELINE_CONFIGURATION_UNKNOWN")
    details = {c.candidate_id: c for c in binding.candidate_details}
    if len(details) != len(binding.candidate_details) or (
        details
        and (
            set(details) != {c.candidate_id for c in context.candidates}
            or any(
                details[c.candidate_id].resources != c.resources
                or details[c.candidate_id].parallelism != c.parallelism
                for c in context.candidates
            )
        )
    ):
        raise ValueError("LAYA_CHOICE_CANDIDATE_DETAILS_CHANGED")
    before = binding.baseline_resources
    candidates = []
    criteria = {}
    for c in context.candidates:
        resources = _plain(c.resources)
        changes = {
            field: {"before": getattr(before, field), "after": getattr(c.resources, field)}
            for field in ("cpu_cores", "ram_bytes")
            if before is not None and getattr(before, field) != getattr(c.resources, field)
        }
        purpose = details[c.candidate_id].design_purpose if c.candidate_id in details else "UNKNOWN"
        candidates.append(
            {
                "candidate_id": str(c.candidate_id),
                "resources": resources,
                "design_purpose": purpose,
                "change_scope": "HARNESS_PARALLELISM"
                if c.parallelism
                else "HARNESS_RESOURCE_LIMITS",
                **({"parallelism": _plain(c.parallelism)} if c.parallelism else {}),
                "resource_changes": changes if before is not None else None,
                "core_verdict": c.compatibility.value,
                "resource_policy": c.resource_policy,
                "compatibility_sha256": c.compatibility_sha256,
            }
        )
        criteria[str(c.candidate_id)] = (
            f"CPU {c.resources.cpu_cores} cores; RAM {c.resources.ram_bytes} bytes; {purpose}"
            + (f"; process workers {c.parallelism.workers}" if c.parallelism else "")
        )
    state = {
        "purpose": binding.purpose,
        "hardware": _plain(context.hardware),
        "agent": {
            "type": context.agent_type,
            "role": binding.agent_role,
            "requirements": _plain(binding.requirements),
            "python_file_count": binding.python_file_count,
            "dependency_count": binding.dependency_count,
        },
        "objective": context.objective,
        "candidates": candidates,
        "baseline": None
        if binding.purpose == "INITIAL"
        else {
            **(
                {"parallelism": _plain(binding.baseline_parallelism)}
                if binding.baseline_parallelism
                else {}
            ),
            "resources": _plain(before),
            "harness_sha256": list(binding.baseline_harness_sha256),
            "benchmark_sha256": binding.benchmark_sha256,
            "evidence": binding.benchmark_evidence,
            "metrics": [_plain(m) for m in context.benchmark],
        },
        "candidate_set_sha256": binding.candidate_set_sha256,
        "unknowns": ["UNVALIDATED_PREFERENCE_NOT_SUCCESS_OR_SPEEDUP", "USER_APPROVAL_REQUIRED"],
    }
    questions = {
        QUESTION_ID: {
            "type": "choice",
            "instructions": "Compare the candidates against the stated objective and Core-verified constraints. Report a relative preference only; no execution or adoption authority.",
            "criteria": criteria,
        }
    }
    payload = {"state": state, "questions": questions}
    LayaChoiceInput.model_validate(payload)
    return payload


def validate_choice_input(payload, context, *, allow_simulated_fixture=False):
    expected = build_choice_input(context, allow_simulated_fixture=allow_simulated_fixture)
    if content_hash(payload) != content_hash(expected):
        raise ValueError("LAYA_CHOICE_INPUT_OR_CRITERIA_CHANGED")
    return payload


def validate_choice_binding(context, model, signal):
    signal = LayaChoiceSignal.model_validate_json(signal.model_dump_json())
    payload = build_choice_input(context, allow_simulated_fixture=True)
    if (
        signal.input_sha256 != context.digest
        or context.scoring.model != model
        or signal.model != model
        or signal.candidate_set_sha256 != context.scoring.candidate_set_sha256
        or signal.laya_input_sha256 != content_hash(payload)
        or {p.candidate_id for p in signal.probabilities}
        != {c.candidate_id for c in context.candidates}
    ):
        raise ValueError("LAYA_CHOICE_EVIDENCE_CHANGED")
    if signal.wire_input_sha256 is not None and signal.wire_input_sha256 != content_hash(
        choice_execution_input(context, allow_simulated_fixture=True)
    ):
        raise ValueError("LAYA_CHOICE_WIRE_INPUT_CHANGED")
    return signal


def parse_choice_result(
    result, context, model, *, allow_simulated_fixture=False, execution_payload=None
):
    payload = build_choice_input(context, allow_simulated_fixture=allow_simulated_fixture)
    if result.get("usage", {}).get("truncated") is not False:
        raise ValueError("WORKER_INPUT_COVERAGE_UNKNOWN")
    answers = result["answers"]
    if set(answers) != {QUESTION_ID}:
        raise ValueError("LAYA_CHOICE_QUESTION_MISMATCH")
    answer = answers[QUESTION_ID]
    required = {"type", "choice", "probabilities", "confidence"}
    if (
        not required <= set(answer)
        or set(answer) - required - {"answer_confidence", "action"}
        or answer["type"] != "choice"
    ):
        raise ValueError("LAYA_CHOICE_ANSWER_SCHEMA_INVALID")
    expected_ids = set(payload["questions"][QUESTION_ID]["criteria"])
    if set(answer["probabilities"]) != expected_ids or answer["choice"] not in expected_ids:
        raise ValueError("LAYA_CHOICE_CANDIDATE_IDS_CHANGED")
    # The official action score is not an execution instruction; never propagate it.
    if "action" in answer:
        if set(answer["action"]) != {"act_probability"}:
            raise ValueError("LAYA_CHOICE_ACTION_SCHEMA_INVALID")
        ChoiceProbability(
            candidate_id=answer["choice"], probability=answer["action"]["act_probability"]
        )
    signal = LayaChoiceSignal(
        model_selected_candidate_id=answer["choice"],
        probabilities=tuple(
            ChoiceProbability(candidate_id=k, probability=v)
            for k, v in answer["probabilities"].items()
        ),
        confidence=answer["confidence"],
        answer_confidence=answer.get("answer_confidence"),
        model=model,
        candidate_set_sha256=context.scoring.candidate_set_sha256,
        input_sha256=context.digest,
        laya_input_sha256=content_hash(payload),
        wire_input_sha256=content_hash(execution_payload)
        if execution_payload is not None
        else None,
    )
    return validate_choice_binding(context, model, signal)


def require_staged_choice_model(request, model_root):
    """Never hand a repository ID or unreviewed path to Laya's downloading loader."""
    expected = (
        Path(request.output_root) / "stage/model"
        if getattr(request.plan, "operation", "")
        in ("PERSONAL_LAYA_CPU_REASONING_ONCE", "PERSONAL_LAYA_CPU_CHOICE_ONCE")
        else Path("/model")
    )
    if Path(model_root) != expected or not expected.is_absolute():
        raise ValueError("LAYA_CHOICE_MODEL_PATH_MISMATCH")
    no_symlink_ancestors(expected)
    if not expected.is_dir():
        raise ValueError("LAYA_CHOICE_LOCAL_MODEL_REQUIRED")
    for item in request.plan.model_files:
        path = expected / item.path
        if not path.is_file() or path.is_symlink():
            raise ValueError("LAYA_CHOICE_LOCAL_MODEL_REQUIRED")
    return str(expected)
