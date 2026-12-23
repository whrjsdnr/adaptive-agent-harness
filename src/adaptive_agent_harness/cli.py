"""Read-only, privacy-minimal local checkpoint inspection. No execution commands."""

import argparse
import json
import sys
from collections.abc import Sequence
from uuid import UUID

from adaptive_agent_harness.contracts.management import ManagedHarnessSnapshot
from adaptive_agent_harness.orchestration.management import CentralHarnessManager
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


class CLIArgumentError(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's normal diagnostics may echo arbitrary Credential-bearing input.
        raise CLIArgumentError("INVALID_ARGUMENT")


def _parser() -> argparse.ArgumentParser:
    common = _Parser(add_help=False)
    common.add_argument("--db", default=argparse.SUPPRESS, help="기존 private SQLite DB 절대경로")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON 출력")
    common.add_argument("--root", default=argparse.SUPPRESS, help="초기화된 Dual-mode 저장 경로")
    root = _Parser(
        prog="aah",
        description="통합 TUI·프로젝트 준비·명시 승인 실행·읽기 전용 checkpoint 조회",
        parents=[common],
    )
    commands = root.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name in (
        "init",
        "doctor",
        "agent",
        "incubate",
        "incubation",
        "results",
        "preflight",
        "tui",
    ):
        commands.add_parser(name, help="Dual-mode 진입점; aah " + name + " --help")
    commands.add_parser("provider", help="로컬 Provider 상태; 계정 조회는 별도 승인")
    commands.add_parser("platform", help="명시적 변경·실행 명령; 별도 승인 필요")
    commands.add_parser("status", parents=[common], help="저장된 중앙 상태")
    for group, names in (
        ("harness", ("list", "inspect", "generate")),
        ("host", ("resources",)),
        ("security", ("reports", "stale")),
        ("audit", ("list",)),
        ("benchmark", ("list", "paired")),
        ("optimization", ("list",)),
    ):
        parent = commands.add_parser(group, parents=[common])
        children = parent.add_subparsers(dest="operation", required=True, parser_class=_Parser)
        for name in names:
            leaf = children.add_parser(name, parents=[common])
            if name == "inspect":
                leaf.add_argument("harness_id", type=UUID)
            if group in ("security", "audit"):
                leaf.add_argument("--harness-id", type=UUID)
            if group == "audit":
                leaf.add_argument("--limit", type=int, default=100)
    runtime = commands.add_parser("runtime", parents=[common])
    children = runtime.add_subparsers(dest="operation", required=True, parser_class=_Parser)
    children.add_parser("list", parents=[common])
    inspect = children.add_parser("inspect", parents=[common])
    inspect.add_argument("run_id", type=UUID)
    reconcile = children.add_parser("reconcile", parents=[common])
    reconcile.add_argument("--dry-run", required=True, action="store_true")
    for group, operation in (("orphan", "list"), ("recovery", "status")):
        child = children.add_parser(group, parents=[common])
        sub = child.add_subparsers(dest="suboperation", required=True, parser_class=_Parser)
        sub.add_parser(operation, parents=[common])
    return root


def _harness(row: ManagedHarnessSnapshot) -> dict:
    report = row.latest_security_report
    registration = row.registration
    return {
        "harness_id": str(registration.harness_id),
        "agent_id": str(registration.agent_id),
        "host_id": str(registration.host_id),
        "recorded_execution_state": row.execution_status,
        "execution_state": "UNKNOWN"
        if row.execution_status in ("STARTING", "RUNNING")
        else row.execution_status,
        "liveness": "UNKNOWN",
        "reserved_cpu_cores": sum(r.cpu_cores for r in row.reservations.values()),
        "reserved_ram_bytes": sum(r.ram_bytes for r in row.reservations.values()),
        "run_ids_with_reservations": [str(key) for key in row.reservations],
        "last_report_id": str(report.report_id) if report else None,
        "last_report_at": row.last_report_at.isoformat() if row.last_report_at else None,
        "reported_risk": report.overall_risk if report else "UNKNOWN",
        "reported_health": report.agent_health if report else "UNKNOWN",
        "recorded_freshness": row.report_freshness,
        "current_risk": "UNKNOWN",
        "current_health": "UNKNOWN",
        "latest_report_is_current_run": row.latest_report_is_current_run,
        "report_sha256": report.digest if report else None,
        "execution_evidence": "SIMULATED",
    }


def _query(args: argparse.Namespace) -> dict:
    if args.command in (
        "init",
        "doctor",
        "agent",
        "incubate",
        "incubation",
        "results",
        "preflight",
    ) or (args.command == "harness" and args.operation == "generate"):
        raise CLIArgumentError("DUAL_MODE_COMMAND_MUST_PRECEDE_OPTIONS")
    if args.command == "platform":
        raise CLIArgumentError("EXPLICIT_PLATFORM_COMMAND_REQUIRED")
    if not getattr(args, "db", None):
        raise CLIArgumentError("DB_PATH_REQUIRED")
    if args.command == "audit" and not 1 <= args.limit <= 512:
        raise CLIArgumentError("INVALID_AUDIT_QUERY_LIMIT")
    with SQLiteHarnessStateStore(args.db, read_only=True) as store:
        state = store.load()
        if getattr(state, "payload_kind", None) in {"TUI_TASKS_V1", "PROJECT_CHAT_V1"}:
            raise CLIArgumentError("TUI_TASK_DATABASE_REQUIRES_TUI_PROJECT_QUERY")
        from adaptive_agent_harness.contracts.paired_benchmark import PairedBenchmarkState

        if args.command == "benchmark" and args.operation == "paired":
            from adaptive_agent_harness.benchmark.paired import progress

            if not isinstance(state, PairedBenchmarkState):
                raise CLIArgumentError("PAIRED_BENCHMARK_DATABASE_REQUIRED")
            return {
                "schema_version": "aah-cli:v1",
                "scope": "RECORDED_ABBA_CHECKPOINT",
                "read_only": True,
                "database_status": "OK",
                "as_of": state.created_at.isoformat(),
                "host_liveness": "UNKNOWN",
                "storage_integrity": "LOCAL_CHAIN_CHECKED_NOT_AUTHENTICATED",
                "phase6a": {"installation": "BLOCKED", "overall": "INCONCLUSIVE"},
                "data": progress(state),
            }
        if isinstance(state, PairedBenchmarkState):
            raise CLIArgumentError("PAIRED_BENCHMARK_COMMAND_REQUIRED")
        from adaptive_agent_harness.contracts.llm import InteractiveSessionState, LLMRequestLedger

        if isinstance(state, (InteractiveSessionState, LLMRequestLedger)):
            raise CLIArgumentError("MANAGEMENT_DATABASE_REQUIRED_NOT_LLM_SESSION")
        if getattr(state, "payload_kind", None) == "SIMULATION_INCUBATION_V1":
            raise CLIArgumentError("USE_SIMULATION_SHOW_FOR_INCUBATION_CHECKPOINT")
        output = {
            "schema_version": "aah-cli:v1",
            "scope": "RECORDED_SIMULATED_CHECKPOINT",
            "read_only": True,
            "database_status": "OK" if state else "EMPTY",
            "as_of": state.clock.isoformat() if state else None,
            "host_liveness": "UNKNOWN",
            "storage_integrity": "LOCAL_CHAIN_CHECKED_NOT_AUTHENTICATED",
            "phase6a": {"installation": "BLOCKED", "overall": "INCONCLUSIVE"},
        }
        if state is None:
            if args.command == "runtime" and args.operation == "inspect":
                raise ValueError("RUNTIME_NOT_REGISTERED")
            if args.command == "harness" and args.operation == "inspect":
                raise ValueError("HARNESS_NOT_REGISTERED")
            output["data"] = [] if args.command in ("harness", "security", "audit") else {}
            return output
        from adaptive_agent_harness.contracts.integration import IntegratedPlatformState

        if isinstance(state, IntegratedPlatformState):
            return _query_platform(
                args, state, output, CentralHarnessManager.inspect_execution_read_only(store)
            )
        if args.command in ("benchmark", "optimization", "runtime"):
            raise CLIArgumentError("REAL_PLATFORM_CHECKPOINT_REQUIRED")
        manager = CentralHarnessManager.inspect_read_only(store)
        if args.command == "status":
            view = manager.host_status(state.management.host_id)
            output["data"] = {
                "host_id": str(view.host_id),
                "harness_count": len(view.harnesses),
                "recorded_state_counts": view.state_counts,
                "recorded_freshness_counts": view.freshness_counts,
                "reserved_cpu_cores": view.resources.reserved_cpu_cores,
                "reserved_ram_bytes": view.resources.reserved_ram_bytes,
                "pending_deliveries": sum(s.pending is not None for s in state.schedules),
            }
        elif args.command in ("harness", "security"):
            identity = getattr(args, "harness_id", None)
            rows = (manager.harness_status(identity),) if identity else manager.list_harnesses()
            data = [
                _harness(row)
                for row in rows
                if args.command != "security"
                or args.operation != "stale"
                or row.report_freshness == "STALE"
            ]
            output["data"] = (
                data[0] if args.command == "harness" and args.operation == "inspect" else data
            )
        elif args.command == "host":
            view = manager.host_status(state.management.host_id).resources
            output["data"] = {
                "host_id": str(state.management.host_id),
                "configured_cpu_cores": view.configured_capacity.cpu_cores,
                "configured_ram_bytes": view.configured_capacity.ram_bytes,
                "reserved_cpu_cores": view.reserved_cpu_cores,
                "reserved_ram_bytes": view.reserved_ram_bytes,
                "recorded_remaining_cpu_cores": view.remaining_cpu_cores,
                "recorded_remaining_ram_bytes": view.remaining_ram_bytes,
                "availability_evidence": {
                    "cpu": view.availability.cpu_cores.evidence,
                    "ram": view.availability.ram_bytes.evidence,
                },
                "max_concurrent": view.max_concurrent,
            }
        else:
            output["data"] = [
                event.model_dump(mode="json")
                for event in manager.recent_audit(limit=args.limit, harness_id=args.harness_id)
            ]
        return output


def _query_platform(args, state, output, view):
    output["scope"] = "RECORDED_REAL_PLATFORM_CHECKPOINT"
    if args.command == "status":
        output["data"] = view.host_status()
    elif args.command == "benchmark":
        output["data"] = [
            {
                "benchmark_id": str(row.benchmark.benchmark_id),
                "run_id": str(row.benchmark.run_id),
                "receipt_sha256": row.receipt_sha256,
                "evidence": row.benchmark.execution_evidence,
                "functional_status": row.benchmark.functional_validation.status,
                "warmup": row.benchmark.conditions.warmup,
                "metrics": [m.model_dump(mode="json") for m in row.benchmark.metrics],
            }
            for row in state.runs
            if row.benchmark is not None
        ]
    elif args.command == "optimization":
        output["data"] = [
            {
                "record_id": str(r.record_id),
                "kind": r.kind,
                "status": r.status,
                "sha256": r.sha256,
                "candidate_id": str(r.candidate_id) if r.candidate_id else None,
                "automatically_deployed": False,
            }
            for r in state.experiments
        ]
    elif args.command == "runtime":
        if args.operation in ("list", "inspect"):
            rows = view.runtime_status(getattr(args, "run_id", None))
            output["data"] = rows[0] if args.operation == "inspect" else rows
        elif args.operation == "orphan":
            output["data"] = {
                "status": "UNKNOWN",
                "reason": "RUNTIME_NOT_QUERIED",
                "recorded_orphans": [r.model_dump(mode="json") for r in state.orphans],
                "automatic_cleanup": False,
            }
        else:
            output["data"] = view.recovery_status()
            output["data"]["dry_run"] = True
    elif args.command == "host":
        snapshot = view.host.resource_snapshot()
        output["data"] = {
            "configured_cpu_cores": snapshot.configured_capacity.cpu_cores,
            "configured_ram_bytes": snapshot.configured_capacity.ram_bytes,
            "reserved_cpu_cores": snapshot.reserved_cpu_cores,
            "reserved_ram_bytes": snapshot.reserved_ram_bytes,
            "availability": "REVALIDATION_REQUIRED",
        }
    elif args.command == "audit":
        output["data"] = [
            e.model_dump(mode="json")
            for e in view.recent_audit(limit=args.limit, harness_id=args.harness_id)
        ]
    else:
        identity = getattr(args, "harness_id", None)
        rows = (view.harness_status(identity),) if identity else view.list_harnesses()
        rows = [
            row
            for row in rows
            if args.command != "security"
            or args.operation != "stale"
            or row["recorded_freshness"] == "STALE"
        ]
        output["data"] = (
            rows[0] if args.command == "harness" and args.operation == "inspect" else rows
        )
    return output


def _table(output: dict) -> str:
    lines = [
        f"읽기 전용 / {output['scope']} / 현재 생존·위험 UNKNOWN",
        f"DB: {output['database_status']}  기록 시각: {output['as_of'] or 'UNKNOWN'}",
    ]
    data = output["data"]
    rows = data if isinstance(data, list) else [data]
    if not rows or rows == [{}]:
        return "\n".join([*lines, "저장된 항목이 없습니다."])
    for number, record in enumerate(rows, 1):
        if len(rows) > 1:
            lines.append(f"\n[{number}]")
        fields = [
            (
                key,
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list))
                else str(value)
                if value is not None
                else "UNKNOWN",
            )
            for key, value in record.items()
        ]
        width = max(len(key) for key, _ in fields)
        lines.extend([f"{'항목':<{width}} | 값", "-" * width + "-+-" + "-" * 36])
        lines.extend(f"{key:<{width}} | {value}" for key, value in fields)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    values = list(sys.argv[1:] if argv is None else argv)
    if values[:1] == ["adaptation"]:
        from adaptive_agent_harness.onboarding_cli import main as onboarding_main

        return onboarding_main([*values])
    if values[:1] == ["onboarding"]:
        from adaptive_agent_harness.onboarding_cli import main as onboarding_main

        return onboarding_main(values[1:])
    if values[:1] == ["simulation"]:
        from adaptive_agent_harness.simulation_cli import main as simulation_main

        return simulation_main(values[1:])
    if values[:1] == ["porting"]:
        from adaptive_agent_harness.porting.edge import inspect_main

        return inspect_main(values[1:])
    if values[:1] == ["provider"]:
        from adaptive_agent_harness.provider_cli import main as provider_main

        return provider_main(values[1:])
    if (not values and sys.stdin.isatty() and sys.stdout.isatty()) or values[:1] == ["tui"]:
        from adaptive_agent_harness.interactive_cli import unified_main

        return unified_main(values[1:] if values else [])
    if values[:1] == ["chat"]:
        from adaptive_agent_harness.interactive_cli import main as chat_main

        return chat_main(values[1:])
    if values and (
        values[0] in ("init", "doctor", "agent", "incubate", "incubation", "results", "preflight")
        or values[:2] == ["harness", "generate"]
    ):
        from adaptive_agent_harness.dual_cli import main as dual_main

        return dual_main(values)
    if values[:2] == ["runtime", "status"]:
        values[1] = "list"
    if values and values[0] == "platform":
        from adaptive_agent_harness.platform_cli import main as platform_main

        return platform_main(values[1:])
    try:
        args = _parser().parse_args(values)
        if not getattr(args, "db", None):
            from pathlib import Path

            root = Path(getattr(args, "root", ".aah")).absolute()
            if getattr(args, "root", None) or (root / "profile.json").exists():
                from adaptive_agent_harness.orchestration.bootstrap import load_profile

                load_profile(root)
                args.db = str(root / "state.sqlite")
        output = _query(args)
    except (HarnessStateError, CLIArgumentError, ValueError, KeyError, OSError) as error:
        code = (
            str(error)
            if isinstance(error, (HarnessStateError, CLIArgumentError))
            else (
                str(error)
                if isinstance(error, ValueError)
                and str(error) in ("HARNESS_NOT_REGISTERED", "INVALID_AUDIT_QUERY_LIMIT")
                else "STATE_QUERY_FAILED"
            )
        )
        message = (
            "Manager가 DB를 사용 중입니다. 소유권이 해제된 checkpoint를 조회하세요. 자동 재시도하지 않습니다."
            if code == "STATE_DB_BUSY"
            else "조회를 중단했습니다. 명령·DB 경로·권한·스키마·무결성을 확인하세요. DB는 변경하지 않았습니다."
        )
        print(
            json.dumps({"error": {"code": code, "message": message}}, ensure_ascii=False)
            if "--json" in values
            else f"{code}: {message}",
            file=sys.stderr,
        )
        return 2
    print(
        json.dumps(output, ensure_ascii=False, indent=2)
        if getattr(args, "json", False)
        else _table(output)
    )
    return 0
