"""Scope-limited Personal test grants over the existing approval contracts.

This is explicitly activated by a trusted operator with a scope-file SHA. It is
never selected by provider/model output, product name, or Production defaults.
Unknown HTTP usage keeps the conservative reservation; no unbounded retry loop.
"""

import hashlib
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from adaptive_agent_harness.advisor.worker_files import implementation_hash
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.dev_test import (
    DevBenchmarkReservation,
    DevPairedReservation,
    DevTestCall,
    DevTestLedger,
    DevTestScope,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import LLMConfiguration, SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaChoiceRequest
from adaptive_agent_harness.contracts.reasoning_support import ReasoningSupport
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

from .privacy import redact


class DevTestAuthority:
    @property
    def configuration(self) -> LLMConfiguration:
        """Only the local advisor-code fingerprint follows authorized code fixes.

        Prices/model/provider/limits/data scope remain the approved constants.
        Each exact effective request still gets a new grant and ledger entry.
        """
        from adaptive_agent_harness.advisor.service import policy_hash

        cfg = self.scope.configuration
        advisor = cfg.decision_advisor
        if advisor is None:
            return cfg
        return cfg.model_copy(
            update={
                "decision_advisor": advisor.model_copy(
                    update={"reviewed_policy_sha256": policy_hash()}
                )
            }
        )

    def __init__(
        self, scope_file: str | Path, expected_sha256: str, *, mode: str = "PRODUCTION"
    ) -> None:
        if mode != "DEV_TEST":
            raise ValueError("DEV_TEST_EXPLICIT_ACTIVATION_REQUIRED")
        path = Path(scope_file)
        raw, _ = read_regular(
            path.parent, path.name, 131072, reject_hardlinks=True, expected_owner=os.getuid()
        )
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise ValueError("DEV_TEST_SCOPE_HASH_MISMATCH")
        self.scope = DevTestScope.model_validate_json(raw)
        self.scope_sha256 = expected_sha256
        self._active()
        root = Path(self.scope.test_root)
        fixture = Path(self.scope.fixture_root)
        fixtures = Path(__file__).absolute().parents[3] / "tests/fixtures"
        benchmark = self.scope.benchmark_policy or self.scope.paired_policy
        if (
            not root.is_absolute()
            or root.parent.name != "artifacts"
            or not root.name.startswith(
                "phase11-parallel-dev-test-"
                if self.scope.paired_policy
                else "phase11-dev-test-"
                if benchmark
                else "phase10d-dev-test-"
            )
            or not fixture.is_relative_to(fixtures)
            or root.is_relative_to(fixture)
            or (
                benchmark is not None
                and fixture
                != fixtures
                / ("parallel_cpu_agent" if self.scope.paired_policy else "incubation_agent")
            )
        ):
            raise ValueError("DEV_TEST_PATH_SCOPE_INVALID")
        self._path(root)
        info = root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("DEV_TEST_PRIVATE_ROOT_REQUIRED")
        self.store = SQLiteHarnessStateStore(root / "dev-test-budget.sqlite")
        previous = self.store.load()
        if previous is None:
            if benchmark is None:
                previous = DevTestLedger(scope_sha256=self.scope_sha256)
            else:
                with SQLiteHarnessStateStore(
                    Path(benchmark.carryover_ledger), read_only=True
                ) as parent:
                    prior = parent.load()
                self._active()
                if not isinstance(prior, DevTestLedger):
                    raise ValueError("DEV_TEST_PARENT_LEDGER_INVALID")
                previous = DevTestLedger(
                    scope_sha256=self.scope_sha256,
                    calls=prior.calls,
                    laya_requests=prior.laya_requests,
                    granted_subjects=prior.granted_subjects,
                    benchmark_reservations=prior.benchmark_reservations,
                    paired_reservations=prior.paired_reservations,
                    reports=SessionAudit(
                        audit=(
                            SessionEvent(
                                sequence=1, kind="OPEN", subject_sha256=benchmark.carryover_sha256
                            ),
                        )
                    ),
                )
            self.store.save(previous, operation="CHECKPOINT")
        if not isinstance(previous, DevTestLedger) or previous.scope_sha256 != self.scope_sha256:
            self.store.close()
            raise ValueError("DEV_TEST_LEDGER_SCOPE_MISMATCH")
        self._active()

    def _active(self):
        if datetime.now(UTC) >= self.scope.expires_at:
            raise ValueError("DEV_TEST_SCOPE_EXPIRED")
        benchmark = self.scope.benchmark_policy or self.scope.paired_policy
        if benchmark is not None:
            path = Path(benchmark.carryover_ledger)
            expected = self._parent_ledger_path()
            if path != expected:
                raise ValueError("DEV_TEST_PARENT_LEDGER_PATH_INVALID")
            raw, _ = read_regular(
                path.parent,
                path.name,
                16 * 1024**2,
                reject_hardlinks=True,
                expected_owner=os.getuid(),
            )
            if hashlib.sha256(raw).hexdigest() != benchmark.carryover_sha256:
                raise ValueError("DEV_TEST_PARENT_BUDGET_CHANGED")

    def _parent_ledger_path(self) -> Path:
        return Path(__file__).absolute().parents[3] / (
            "artifacts/phase11-dev-test-20261020/dev-test-budget.sqlite"
            if self.scope.paired_policy
            else "artifacts/phase10d-dev-test-20261020/dev-test-budget.sqlite"
        )

    def _path(self, path):
        path = Path(path)
        root = Path(self.scope.test_root)
        if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
            raise ValueError("DEV_TEST_PATH_ESCAPE")
        no_symlink_ancestors(path)
        return path

    @staticmethod
    def _preparation_base(prep):
        return content_hash(prep.model_dump(mode="json", exclude={"request": {"resource_limits"}}))

    def _check_preparation(self, raw):
        prep = AgentPreparation.model_validate(raw)
        base = self.scope.preparation
        if self.scope.paired_policy:
            argv, expected = prep.request.argv, base.request.argv
            if (
                len(argv) != 6
                or argv[:3] != expected[:3]
                or argv[4:] != expected[4:]
                or argv[3] not in ("1", "2", "4")
            ):
                raise ValueError("DEV_TEST_PARALLEL_ARGV_SCOPE_MISMATCH")
            prep = prep.model_copy(
                update={"request": prep.request.model_copy(update={"argv": expected})}
            )
        if self._preparation_base(prep) != self._preparation_base(base):
            raise ValueError("DEV_TEST_PREPARATION_SCOPE_MISMATCH")
        resources, ceiling = (
            prep.request.resource_limits,
            self.scope.preparation.request.resource_limits,
        )
        if (
            resources is None
            or resources.cpu_cores is None
            or resources.ram_bytes is None
            or resources.cpu_cores > ceiling.cpu_cores
            or resources.ram_bytes > ceiling.ram_bytes
        ):
            raise ValueError("DEV_TEST_RESOURCE_SCOPE_MISMATCH")

    def _connect(self, review):
        s = self.scope
        body = review["payload"]
        if (
            review["url"] != s.endpoint
            or review["method"] != "POST"
            or review["configuration_sha256"]
            != content_hash(self.configuration.model_dump(mode="json"))
            or body["model"] != s.model
            or body.get("tools")
            or body.get("store") is not False
            or body.get("stream") is not False
            or review["requests"] != 1
            or review["retry"] != 0
            or review["timeout_seconds"] != 30
            or review["max_output_tokens"] > s.max_output_tokens
            or body["max_output_tokens"] != review["max_output_tokens"]
            or review["files_transmitted"]
        ):
            raise ValueError("DEV_TEST_CONNECT_SCOPE_MISMATCH")
        if redact(json.dumps(body, ensure_ascii=False)) != json.dumps(body, ensure_ascii=False):
            raise ValueError("DEV_TEST_PRIVACY_REJECTED")
        data = json.loads(body["input"][1]["content"])
        if data["request"] not in s.synthetic_prompts:
            raise ValueError("DEV_TEST_SYNTHETIC_PROMPT_REQUIRED")
        if set(data) not in (
            {"request", "hardware_capacity", "static_analysis"},
            {"request", "reference_data", "static_analysis"},
        ):
            raise ValueError("DEV_TEST_PROJECTION_REJECTED")
        if "reference_data" in data:
            support = ReasoningSupport.model_validate(data["reference_data"])
            if support.status != "ADVISORY" or support.choice_signal is None:
                raise ValueError("DEV_TEST_ACCEPTED_SUPPORT_REQUIRED")
        else:
            from adaptive_agent_harness.contracts.decision_advisor import AdvisorMetric
            from adaptive_agent_harness.contracts.profiles import ResourceLimits

            h = data["hardware_capacity"]
            if set(h) != {
                "cpu_capacity",
                "ram_capacity_bytes",
                "gpu_present",
                "confirmed_resource_budget",
                "purpose",
                "objective",
                "baseline_summary",
            }:
                raise ValueError("DEV_TEST_PROJECTION_REJECTED")
            if h["purpose"] not in ("INITIAL", "ADAPTATION") or h["objective"] not in (
                "MEMORY",
                "CPU",
                "LATENCY",
                "RELIABILITY",
                "UNKNOWN",
            ):
                raise ValueError("DEV_TEST_PROJECTION_REJECTED")
            ResourceLimits.model_validate(
                {"cpu_cores": h["cpu_capacity"], "ram_bytes": h["ram_capacity_bytes"]}
            )
            ResourceLimits.model_validate(h["confirmed_resource_budget"])
            if type(h["gpu_present"]) is not bool:
                raise ValueError("DEV_TEST_PROJECTION_REJECTED")
            for m in h["baseline_summary"]:
                AdvisorMetric.model_validate(m)
        a = data["static_analysis"]
        if (
            set(a)
            != {"analyzed_file_count", "dependency_count", "runtime_verified", "missing_values"}
            or any(
                type(a[k]) is not int or a[k] < 0
                for k in ("analyzed_file_count", "dependency_count")
            )
            or a["runtime_verified"] is not False
            or a["missing_values"] != "UNKNOWN; ask the user, never infer permissions"
        ):
            raise ValueError("DEV_TEST_PROJECTION_REJECTED")
        if body["input"][0].get("role") != "system" or len(body["input"]) != 2:
            raise ValueError("DEV_TEST_INPUT_SCOPE_MISMATCH")
        cost = Decimal(review["max_cost_usd"])
        if not cost.is_finite() or not 0 < cost <= Decimal("0.31"):
            raise ValueError("DEV_TEST_COST_RESERVATION_INVALID")
        # Existing provider review uses the full 400k context ceiling, not zero
        # or guessed token counts. Settlement uses validated actual usage only.
        return cost, 400000 + s.max_output_tokens

    def _tool(self, review):
        s = self.scope
        if "plan" in review:
            req = PersonalLayaChoiceRequest.model_validate(review)
            p = req.plan
            if (
                req.context.source_sha256 != s.fixture_sha256
                or p.model_root != s.model_root
                or content_hash([f.model_dump(mode="json") for f in p.model_files])
                != s.model_manifest_sha256
                or p.environment_root != s.environment_root
                or p.environment_sha256 != s.environment_sha256
                or p.lockfile_sha256 != s.lockfile_sha256
                or p.implementation_sha256 != implementation_hash()
                or p.max_sequence_tokens > 1024
                or p.cpu_threads != 1
            ):
                raise ValueError("DEV_TEST_LAYA_SCOPE_MISMATCH")
            if s.benchmark_policy is not None and (
                req.context.scoring.purpose != "ADAPTATION"
                or any(
                    c.resources.cpu_cores != 1
                    or c.resources.ram_bytes > s.benchmark_policy.max_ram_bytes
                    for c in req.context.candidates
                )
            ):
                raise ValueError("DEV_TEST_ADAPTATION_SCOPE_MISMATCH")
            if s.paired_policy is not None and (
                req.context.scoring.purpose != "ADAPTATION"
                or any(
                    c.parallelism is None
                    or c.resources.cpu_cores != 4
                    or c.resources.ram_bytes != s.paired_policy.max_ram_bytes
                    for c in req.context.candidates
                )
            ):
                raise ValueError("DEV_TEST_PARALLEL_SCORING_SCOPE_MISMATCH")
            for path in (req.output_root, req.ledger_path):
                if self._path(path).exists():
                    raise ValueError("DEV_TEST_LAYA_OUTPUT_CONFLICT")
            return req.plan.request_id
        if review.get("operation") == "CONFIRM_HARNESS_CANDIDATE":
            self._check_preparation(review["preparation"])
            return None
        allowed = {
            "inspect_hardware",
            "analyze_agent",
            "inspect_requirements",
            "compare_compatibility",
            "generate_harness_plan",
            "plan_container",
        }
        if (
            review.get("tool") not in allowed
            or review.get("arguments") != {}
            or review.get("source_sha256") != s.fixture_sha256
            or review.get("execution") is not False
            or review.get("network") is not False
            or review.get("side_effect") is not False
        ):
            raise ValueError("DEV_TEST_TOOL_SCOPE_MISMATCH")
        if "output" in review:
            self._path(review["output"])
        return None

    def grant(self, review: dict, action: IntegrationAction) -> IntegrationApproval:
        self._active()
        state = self.store.load()
        subject = content_hash(review)
        if len(state.granted_subjects) >= self.scope.max_grants:
            raise ValueError("DEV_TEST_GRANT_BUDGET")
        cost = tokens = 0
        laya_id = None
        benchmark = None
        paired = None
        if action == IntegrationAction.CONNECT:
            cost, tokens = self._connect(review)
            if (
                len(state.calls) >= self.scope.max_requests
                or sum(c.charged_usd for c in state.calls) + cost > self.scope.max_cost_usd
                or sum(c.charged_tokens for c in state.calls) + tokens > self.scope.max_tokens
            ):
                raise ValueError("DEV_TEST_API_BUDGET_EXHAUSTED")
        elif action == IntegrationAction.TOOL:
            laya_id = self._tool(review)
            if laya_id is not None and (
                laya_id in state.laya_requests
                or len(state.laya_requests) >= self.scope.max_laya_runs
            ):
                raise ValueError("DEV_TEST_LAYA_ATTEMPTS_EXHAUSTED")
        elif action == IntegrationAction.EXECUTE and self.scope.paired_policy is not None:
            from adaptive_agent_harness.contracts.paired_benchmark import (
                PairedBenchmarkPlan,
                ParallelCPUPlan,
            )

            plan = PairedBenchmarkPlan.model_validate(review)
            p = self.scope.paired_policy
            if plan.blocks != p.blocks or plan.execution_count != 22:
                raise ValueError("DEV_TEST_ABBA_SCHEDULE_MISMATCH")
            for cfg in (plan.baseline, plan.adapted):
                if (
                    not isinstance(cfg, ParallelCPUPlan)
                    or cfg.source_root != self.scope.fixture_root
                    or cfg.source_files != p.source_files
                    or cfg.agent.source.content_sha256 != self.scope.fixture_sha256
                    or cfg.python_executable != p.python_executable
                    or cfg.python_sha256 != p.python_sha256
                    or cfg.time_executable != p.time_executable
                    or cfg.time_sha256 != p.time_sha256
                    or cfg.implementation_sha256 != implementation_hash()
                    or cfg.cpu_affinity != p.cpu_affinity
                    or cfg.harness.resource_limits.cpu_cores != 4
                    or cfg.ram_bytes != p.max_ram_bytes
                ):
                    raise ValueError("DEV_TEST_ABBA_SCOPE_MISMATCH")
            workers = plan.adapted.parallelism.workers
            if workers not in (2, 4) or plan.baseline.parallelism.workers != 1:
                raise ValueError("DEV_TEST_ABBA_WORKERS_MISMATCH")
            if (
                sum(q.runs for q in state.paired_reservations) + 22 > p.max_runs
                or workers in {q.adapted_workers for q in state.paired_reservations}
                or plan.plan_id in {q.plan_id for q in state.paired_reservations}
            ):
                raise ValueError("DEV_TEST_ABBA_BUDGET_EXHAUSTED")
            if self._path(plan.output_root).exists():
                raise ValueError("DEV_TEST_ABBA_OUTPUT_CONFLICT")
            paired = plan
        elif action == IntegrationAction.EXECUTE and self.scope.benchmark_policy is not None:
            from adaptive_agent_harness.contracts.personal_benchmark import PersonalBenchmarkPlan

            plan = PersonalBenchmarkPlan.model_validate(review)
            p = self.scope.benchmark_policy
            if (
                plan.source_root != self.scope.fixture_root
                or plan.source_files != p.source_files
                or plan.agent.source.content_sha256 != self.scope.fixture_sha256
                or plan.python_executable != p.python_executable
                or plan.python_sha256 != p.python_sha256
                or plan.time_executable != p.time_executable
                or plan.time_sha256 != p.time_sha256
                or plan.implementation_sha256 != implementation_hash()
                or plan.cpu_affinity != p.cpu_affinity
                or plan.harness.resource_limits.cpu_cores != 1
                or plan.ram_bytes > p.max_ram_bytes
                or plan.timeout_seconds != p.timeout_seconds
                or plan.cleanup_seconds != p.cleanup_seconds
                or plan.benchmark_group not in ("BASELINE", "ADAPTED")
            ):
                raise ValueError("DEV_TEST_BENCHMARK_SCOPE_MISMATCH")
            if self._path(plan.output_root).exists():
                raise ValueError("DEV_TEST_BENCHMARK_OUTPUT_CONFLICT")
            if plan.benchmark_group == "ADAPTED":
                prior = [row for row in state.benchmark_reservations if row.group == "BASELINE"]
                if len(prior) != 1:
                    raise ValueError("DEV_TEST_MEASURED_BASELINE_REQUIRED")
                with SQLiteHarnessStateStore(
                    Path(prior[0].output_root) / "benchmark.sqlite", read_only=True
                ) as db:
                    measured = db.load()
                ids = {
                    row.benchmark.benchmark_id
                    for row in measured.receipts
                    if not row.benchmark.conditions.warmup
                }
                if (
                    measured.plan_sha256 != prior[0].plan_sha256
                    or measured.status != "COMPLETED"
                    or len(ids) != 3
                    or plan.reference_benchmark_id not in ids
                    or any(
                        row.benchmark.execution_evidence != "MEASURED"
                        or row.benchmark.functional_validation.status != "PASS"
                        or row.benchmark.agent_source_sha256 != self.scope.fixture_sha256
                        or row.benchmark.harness_id != plan.harness.parent_harness_id
                        for row in measured.receipts
                    )
                ):
                    raise ValueError("DEV_TEST_MEASURED_BASELINE_REQUIRED")
            runs = plan.repetitions + plan.warmups
            if (
                any(row.plan_id == plan.plan_id for row in state.benchmark_reservations)
                or sum(
                    row.runs
                    for row in state.benchmark_reservations
                    if row.group == plan.benchmark_group
                )
                + runs
                > 4
            ):
                raise ValueError("DEV_TEST_BENCHMARK_BUDGET_EXHAUSTED")
            benchmark = plan
        elif action == IntegrationAction.SESSION_OPEN:
            self._path(review["session_path"])
            if (
                review["project_reference"] != self.scope.fixture_root
                or review["source_sha256"] != self.scope.fixture_sha256
                or review["provider"] != "openai"
                or review["model"] != self.scope.model
            ):
                raise ValueError("DEV_TEST_SESSION_SCOPE_MISMATCH")
        elif action == IntegrationAction.PACKAGE:
            if review.get("operation") == "CREATE_PRIVATE_INTERACTIVE_OUTPUT":
                path = self._path(review["path"])
                if (
                    review.get("mode") != "0700"
                    or review.get("parents_created") is not False
                    or review.get("overwrite") is not False
                    or path.exists()
                ):
                    raise ValueError("DEV_TEST_OUTPUT_CREATION_DENIED")
            else:
                self._package(review)
        else:
            raise ValueError("DEV_TEST_ACTION_DENIED")
        return self._reserve(
            state, subject, action, cost, tokens, laya_id, benchmark=benchmark, paired=paired
        )

    def _package(self, review):
        self._path(review["output"])
        if (
            review.get("tool") != "generate_docker_artifacts"
            or review.get("arguments") != {}
            or review.get("source_sha256") != self.scope.fixture_sha256
            or review.get("execution") is not False
            or review.get("network") is not False
            or review.get("side_effect") is not True
            or len(review["files"]) > 32
            or sum(f["bytes"] for f in review["files"].values()) > 1048576
        ):
            raise ValueError("DEV_TEST_PACKAGE_SCOPE_MISMATCH")

    def _reserve(
        self, state, subject, action, cost, tokens, laya_id, *, benchmark=None, paired=None
    ):
        approval = IntegrationApproval(
            action=action,
            subject_sha256=subject,
            approved_by="DEV_TEST_SCOPE_" + self.scope_sha256,
            expires_at=self.scope.expires_at,
            status="APPROVED",
            review_sha256=self.scope_sha256,
        )
        call = ()
        if action == IntegrationAction.CONNECT:
            # Rates are the reviewed standard prices; the paid provider checks
            # its own model/price/configuration again before credential read.
            call = (
                DevTestCall(
                    approval_id=approval.approval_id,
                    request_sha256=subject,
                    charged_tokens=tokens,
                    charged_usd=cost,
                    input_price=Decimal("0.75"),
                    output_price=Decimal("4.50"),
                ),
            )
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind="REQUEST",
            subject_sha256=subject,
            approval_reference=approval.approval_id,
            approval_sha256=content_hash(approval.model_dump(mode="json")),
        )
        updated = state.model_copy(
            update={
                "calls": state.calls + call,
                "laya_requests": state.laya_requests + ((laya_id,) if laya_id is not None else ()),
                "granted_subjects": (*state.granted_subjects, subject),
                "reports": SessionAudit(audit=(*state.reports.audit, event)),
                "paired_reservations": state.paired_reservations
                + (
                    (
                        DevPairedReservation(
                            plan_id=paired.plan_id,
                            plan_sha256=subject,
                            approval_id=approval.approval_id,
                            adapted_workers=paired.adapted.parallelism.workers,
                            output_root=paired.output_root,
                        ),
                    )
                    if paired is not None
                    else ()
                ),
                "benchmark_reservations": state.benchmark_reservations
                + (
                    (
                        DevBenchmarkReservation(
                            group=benchmark.benchmark_group,
                            plan_id=benchmark.plan_id,
                            plan_sha256=subject,
                            approval_id=approval.approval_id,
                            runs=benchmark.repetitions + benchmark.warmups,
                            output_root=benchmark.output_root,
                        ),
                    )
                    if benchmark is not None
                    else ()
                ),
            }
        )
        self.store.save(
            DevTestLedger.model_validate_json(updated.model_dump_json()), operation="CHECKPOINT"
        )
        return approval

    def settle(self, session):
        """Pair durable REQUEST/RESPONSE subjects, never accept an arbitrary reported cost."""
        if session.failed or session.store.load() != session.state:
            raise ValueError("DEV_TEST_USAGE_EVIDENCE_CHANGED")
        state = self.store.load()
        calls = []
        for call in state.calls:
            requests = [
                e
                for e in session.state.reports.audit
                if e.kind == "REQUEST"
                and e.approval_reference == call.approval_id
                and e.subject_sha256 == call.request_sha256
            ]
            responses = [
                e
                for e in session.state.reports.audit
                if e.kind == "RESPONSE"
                and e.subject_sha256 == call.request_sha256
                and len(requests) == 1
                and e.sequence > requests[0].sequence
                and not any(
                    later.kind == "REQUEST"
                    and later.subject_sha256 == call.request_sha256
                    and requests[0].sequence < later.sequence < e.sequence
                    for later in session.state.reports.audit
                )
            ]
            if call.status == "RESERVED" and len(requests) == len(responses) == 1:
                row = responses[0]
                if row.input_tokens is not None and row.output_tokens is not None:
                    amount = (
                        Decimal(row.input_tokens) * call.input_price
                        + Decimal(row.output_tokens) * call.output_price
                    ) / 1000000
                    used = (
                        row.total_tokens
                        if row.total_tokens is not None
                        else row.input_tokens + row.output_tokens
                    )
                    if amount > call.charged_usd or used > call.charged_tokens:
                        raise ValueError("DEV_TEST_USAGE_EXCEEDS_RESERVATION")
                    call = call.model_copy(
                        update={
                            "status": "SETTLED",
                            "input_tokens": row.input_tokens,
                            "output_tokens": row.output_tokens,
                            "charged_usd": amount,
                            "charged_tokens": used,
                        }
                    )
            calls.append(call)
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind="RESPONSE",
            subject_sha256=self.scope_sha256,
            result_sha256=content_hash([c.model_dump(mode="json") for c in calls]),
        )
        self.store.save(
            state.model_copy(
                update={
                    "calls": tuple(calls),
                    "reports": SessionAudit(audit=(*state.reports.audit, event)),
                }
            ),
            operation="CHECKPOINT",
        )

    def close(self) -> None:
        self.store.close()
