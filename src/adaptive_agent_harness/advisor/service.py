"""Schema and evidence gate; advice never changes Core results or issues approvals."""

import hashlib
import json
import time
from pathlib import Path
from threading import Lock

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorConfiguration,
    AdvisorInput,
    AdvisorRecord,
    AdvisorResponse,
)

from .adapters import AdvisorUnavailable, DecisionAdvisor, DisabledAdapter, LayaAdapter, MockAdapter


def policy_hash() -> str:
    root = Path(__file__).parent.parent
    paths = sorted((root / "advisor").glob("*.py")) + [
        root / "contracts/decision_advisor.py",
        root / "contracts/reasoning_support.py",
        root / "contracts/laya_worker.py",
        root / "contracts/laya_choice.py",
        root / "contracts/personal_laya.py",
        root / "runtime/laya_sandbox.py",
        root / "runtime/build_sandbox.py",
        root / "runtime/docker.py",
        root / "optimizer/advisor.py",
        root / "analyzer/compatibility.py",
        root / "optimizer/evaluator.py",
    ]
    return content_hash(
        {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    )


class DecisionAdvisorService:
    def __init__(
        self,
        configuration: AdvisorConfiguration | None = None,
        *,
        adapter: DecisionAdvisor | None = None,
    ) -> None:
        self.configuration = AdvisorConfiguration.model_validate_json(
            (configuration or AdvisorConfiguration()).model_dump_json()
        )
        self._adapter = adapter
        self._lock = Lock()

    def evaluate_candidates(self, context: AdvisorInput) -> AdvisorRecord:
        context = AdvisorInput.model_validate_json(context.model_dump_json())
        cfg = self.configuration
        started = time.monotonic()
        ids = tuple(c.candidate_id for c in context.candidates)
        fit = tuple(
            c.candidate_id
            for c in context.candidates
            if c.compatibility == "FIT" and c.resource_policy == "PASS"
        )

        def result(status, *, response=None, error=None):
            order = (
                tuple(
                    s.candidate_id
                    for s in sorted(response.scores, key=lambda s: (-s.score, str(s.candidate_id)))
                )
                if response
                else ()
            )
            return AdvisorRecord(
                context=context,
                input_sha256=context.digest,
                configuration=cfg,
                status=status,
                response=response,
                core_order=ids,
                eligible_candidate_ids=fit,
                advisory_order=order,
                elapsed_ms=(time.monotonic() - started) * 1000,
                evidence_kind="DISABLED"
                if status == "DISABLED"
                else "MOCK_VERIFIED"
                if response and cfg.backend == "MOCK"
                else "UNVERIFIED",
                error_code=error,
                score_meaning="UNVALIDATED_CHOICE_DISTRIBUTION_NOT_SUCCESS_OR_SPEEDUP"
                if response and response.choice_signal is not None
                else "UNVALIDATED_BINARY_SIGNAL_NOT_CALIBRATED_OR_SPEEDUP"
                if response and response.worker_evidence is not None
                else "UNVALIDATED_NORMALIZED_ORDINAL_NOT_PROBABILITY_OR_SPEEDUP",
            )

        if cfg.mode == "DISABLED":
            return result("DISABLED")
        if (
            context.scoring is not None
            and context.scoring.benchmark_evidence == "SIMULATED"
            and cfg.backend != "MOCK"
        ):
            return result("ADVISOR_UNAVAILABLE", error="EVIDENCE_CHANGED")
        if context.scoring is not None and (
            context.scoring.model != cfg.model
            or context.scoring.scoring_policy_sha256 != cfg.reviewed_policy_sha256
        ):
            return result("ADVISOR_UNAVAILABLE", error="EVIDENCE_CHANGED")
        if cfg.reviewed_policy_sha256 != policy_hash():
            return result("ADVISOR_UNAVAILABLE", error="POLICY_CHANGED")
        if (
            len(json.dumps(context.model_dump(mode="json"), ensure_ascii=False).encode())
            > cfg.max_input_bytes
        ):
            return result("ADVISOR_UNAVAILABLE", error="INPUT_LIMIT")
        if not self._lock.acquire(blocking=False):
            return result("ADVISOR_UNAVAILABLE", error="BUSY")
        try:
            if self._adapter is None:
                self._adapter = {
                    "DISABLED": DisabledAdapter,
                    "MOCK": MockAdapter,
                    "LAYA": LayaAdapter,
                }[cfg.backend]()
            binding = getattr(self._adapter, "configuration_sha256", None)
            if binding is not None and binding != content_hash(cfg.model_dump(mode="json")):
                return result("ADVISOR_UNAVAILABLE", error="POLICY_CHANGED")
            # Reuse the existing bounded main-thread deadline; no new executor or worker.
            from .time_budget import bounded

            with bounded(cfg.timeout_seconds):
                method = {
                    "CANDIDATE_PRIORITY": "evaluate_candidates",
                    "COMPATIBILITY": "score_compatibility",
                    "FAILURE_CAUSE": "classify_failure",
                }[context.task]
                raw = getattr(self._adapter, method)(context)
            raw = raw.model_dump(mode="json") if isinstance(raw, AdvisorResponse) else raw
            if len(json.dumps(raw, allow_nan=False).encode()) > cfg.max_output_bytes:
                return result("ADVISOR_UNAVAILABLE", error="INVALID_RESPONSE")
            response = AdvisorResponse.model_validate(raw)
            if content_hash(response.model.model_dump(mode="json")) != content_hash(
                cfg.model.model_dump(mode="json")
            ):
                return result("ADVISOR_UNAVAILABLE", error="MODEL_CHANGED")
            if response.input_sha256 != context.digest:
                return result("ADVISOR_UNAVAILABLE", error="EVIDENCE_CHANGED")
            if (
                response.simulated_memory_peak_bytes is not None
                and response.simulated_memory_peak_bytes > cfg.memory_budget_bytes
            ):
                return result("ADVISOR_UNAVAILABLE", error="OOM")
            # The record validator checks complete/unique IDs, ranks and failure evidence.
            return result("ADVISORY", response=response)
        except ModuleNotFoundError:
            return result("ADVISOR_UNAVAILABLE", error="MODEL_NOT_INSTALLED")
        except TimeoutError:
            return result("ADVISOR_UNAVAILABLE", error="TIMEOUT")
        except MemoryError:
            return result("ADVISOR_UNAVAILABLE", error="OOM")
        except AdvisorUnavailable:
            return result("ADVISOR_UNAVAILABLE", error="MODEL_EXECUTION_NOT_APPROVED")
        except (ValueError, TypeError, KeyError):
            return result("ADVISOR_UNAVAILABLE", error="INVALID_RESPONSE")
        except Exception:
            return result("ADVISOR_UNAVAILABLE", error="ADAPTER_ERROR")
        finally:
            self._lock.release()

    def score_compatibility(self, context: AdvisorInput) -> AdvisorRecord:
        if context.task != "COMPATIBILITY" or len(context.candidates) != 1:
            raise ValueError("ADVISOR_SINGLE_COMPATIBILITY_INPUT_REQUIRED")
        return self.evaluate_candidates(context)

    def classify_failure(self, context: AdvisorInput) -> AdvisorRecord:
        if context.task != "FAILURE_CAUSE" or context.candidates:
            raise ValueError("ADVISOR_FAILURE_INPUT_REQUIRED")
        return self.evaluate_candidates(context)

    def restore(self, record: AdvisorRecord) -> AdvisorRecord:
        record = AdvisorRecord.model_validate_json(record.model_dump_json())
        if content_hash(record.configuration.model_dump(mode="json")) != content_hash(
            self.configuration.model_dump(mode="json")
        ):
            raise ValueError("ADVISOR_CONFIGURATION_CHANGED")
        if (
            self.configuration.mode != "DISABLED"
            and self.configuration.reviewed_policy_sha256 != policy_hash()
        ):
            raise ValueError("ADVISOR_POLICY_CHANGED")
        return record

    def close(self) -> None:
        if not self._lock.acquire(blocking=False):
            raise ValueError("ADVISOR_BUSY")
        try:
            if self._adapter:
                self._adapter.close()
                self._adapter = None
        finally:
            self._lock.release()
