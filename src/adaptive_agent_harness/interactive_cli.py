"""Lightweight terminal UI; stdin approvals are outside model-controlled conversation."""

import argparse
import json
import os
import re
import shlex
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import IncubationToolInput, LLMConfiguration
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.preparation import PreparationAnswer
from adaptive_agent_harness.data.local import directory_fd
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.llm.configuration import load_configuration
from adaptive_agent_harness.llm.natural_preparation import NaturalPreparationParser
from adaptive_agent_harness.llm.orchestrator import InteractiveOrchestrator
from adaptive_agent_harness.llm.preparation import PreparationAssistant
from adaptive_agent_harness.llm.privacy import redact
from adaptive_agent_harness.llm.providers import RESTProvider
from adaptive_agent_harness.llm.session import policy_hash
from adaptive_agent_harness.llm.session_authorization import (
    open_authorized_session,
    session_open_review,
)
from adaptive_agent_harness.llm.tools import TOOLS, CoreTools
from adaptive_agent_harness.storage.baseline import private_output_root


def unified_main(argv: list[str] | None = None) -> int:
    """Project menu entrypoint; existing chat/onboarding consoles remain available."""
    from adaptive_agent_harness.project_console import main

    return main(argv)


def console_approval(review, action):
    digest = content_hash(review)
    print("Review required / " + action.value)
    print(redact(json.dumps(review, ensure_ascii=False, indent=2), include_paths=False))
    print("SHA-256: " + digest)
    if input("Type approve <SHA-256>, or Enter to deny: ").strip() != "approve " + digest:
        return None
    return IntegrationApproval(
        action=action,
        subject_sha256=digest,
        approved_by="LOCAL_TERMINAL_OPERATOR",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        status="APPROVED",
    )


def emit(event):
    kind = event["type"]
    if kind == "advice":
        print("\n[LLM proposal; unverified] " + redact(event["text"]))
    elif kind == "progress":
        print(
            f"\rReceiving stream: {event['received_bytes']} bytes (text buffered for privacy)",
            end="",
            flush=True,
        )
    else:
        print("\n" + redact(json.dumps(event, ensure_ascii=False, indent=2)))


def simulation_console(state_path: Path) -> int:
    """Existing terminal renderer with a read-only mode, no LLM or chat DB creation."""
    from adaptive_agent_harness.orchestration.simulation_incubation import (
        SIMULATION_COMMANDS,
        inspect_simulation,
        simulation_view,
    )

    print("AAH Simulation Incubation | recorded checkpoint | current liveness UNKNOWN")
    print(" ".join(SIMULATION_COMMANDS) + " /help /quit")
    try:
        inspect_simulation(state_path.absolute())
        while True:
            try:
                line = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                return 0
            if line in ("/quit", "/exit"):
                return 0
            if line == "/help":
                print(
                    " ".join(SIMULATION_COMMANDS)
                    + "; preparation: aah simulation prepare --request FILE --output NEW_DIRECTORY; no execution from this console"
                )
            elif line:
                if line not in SIMULATION_COMMANDS:
                    print("SIMULATION_COMMAND_UNKNOWN; no execution or model dispatch")
                    continue
                emit(
                    {
                        "type": "simulation_incubation",
                        "result": simulation_view(inspect_simulation(state_path.absolute()), line),
                    }
                )
    except (OSError, ValueError, RuntimeError) as error:
        print("SIMULATION_CHECKPOINT_UNAVAILABLE: " + type(error).__name__, file=sys.stderr)
        return 2


def incubation_console(state_path: Path) -> int:
    """Same renderer and dispatcher as CLI; mutations are explicit local commands."""
    import argparse

    from adaptive_agent_harness.onboarding_cli import dispatch
    from adaptive_agent_harness.orchestration.user_incubation import (
        COMMANDS,
        load_project,
        project_view,
    )

    try:
        state = load_project(state_path)
    except (OSError, ValueError, RuntimeError) as error:
        print("INCUBATION_CHECKPOINT_UNAVAILABLE: " + type(error).__name__, file=sys.stderr)
        return 2
    print(
        "AAH Edge Agent Incubation & Porting | " + state.objective + " | device execution UNKNOWN"
    )
    print(" ".join(COMMANDS) + " /help /quit")
    aliases = {"/porting-status": "porting"}
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if line in ("/quit", "/exit"):
            return 0
        if line == "/help":
            print("Inspect: " + " ".join(COMMANDS))
            print("Sensor contracts: /agent data require --help; /hardware data provide --help")
            print(
                "Prepare: /agent register --help; /hardware register --help; /harness generate --help; /maps select --help; /simulation prepare --help; /adaptation prepare; /adaptation inspect; /porting-status prepare"
            )
            print(
                "Actions prepare files only. Simulation execution requires a fresh exact reviewed session."
            )
            continue
        if not line:
            continue
        try:
            values = shlex.split(line)
            command = values[0]
            if command not in COMMANDS:
                raise ValueError("INCUBATION_COMMAND_UNKNOWN")
            if len(values) > 1 and command in ("/agent", "/hardware") and values[1] == "data":
                emit(
                    {
                        "type": "agent_incubation",
                        "result": dispatch(["data", *values[2:]], state_path=state_path),
                    }
                )
                continue
            result = (
                project_view(load_project(state_path), command)
                if len(values) == 1
                else dispatch(
                    [aliases.get(command, command.removeprefix("/")), *values[1:]],
                    state_path=state_path,
                )
            )
            emit({"type": "agent_incubation", "result": result})
        except SystemExit:
            # argparse help/invalid syntax must not terminate the user's TUI.
            continue
        except (OSError, ValueError, RuntimeError, argparse.ArgumentError) as error:
            print("INCUBATION_ACTION_BLOCKED: " + type(error).__name__)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="aah chat", description="Human-approved local Harness planning; no automatic execution"
    )
    p.add_argument("--project", default=".")
    p.add_argument(
        "--incubation-state",
        type=Path,
        help="Personal Agent onboarding project; offline actions and recorded results",
    )
    p.add_argument(
        "--output",
        default=str(Path.home() / ".aah-interactive"),
        help="Private output outside Agent source; creation requires approval",
    )
    p.add_argument(
        "--session",
        default="interactive.sqlite",
        help="Single filename under output; separate from platform DB",
    )
    p.add_argument("--resume", action="store_true")
    p.add_argument(
        "--review-tools-only",
        action="store_true",
        help="Keep model intents PENDING; preview Tool reviews without approval or dispatch",
    )
    p.add_argument(
        "--tool-scope",
        nargs="+",
        choices=sorted(TOOLS),
        help="Limit offered and locally requested registry tools; grants no execution authority",
    )
    p.add_argument(
        "--incubation-input",
        help="Human IncubationToolInput JSON; exact registration/plan references",
    )
    p.add_argument("--configuration", help="LLMConfiguration JSON with no credentials")
    p.add_argument(
        "--preparation", help="Human-reviewed AgentPreparation JSON; never supplied by model"
    )
    p.add_argument(
        "--platform-root",
        help="Optional existing Personal platform state for measured result queries",
    )
    p.add_argument(
        "--receipt", help="Optional exact local failure receipt for static classification"
    )
    p.add_argument("--dev-test-scope", help="Explicit trusted Personal DEV_TEST scope file")
    p.add_argument("--dev-test-sha256", help="Exact operator-approved DEV_TEST scope file hash")
    p.add_argument(
        "--simulation-state",
        type=Path,
        help="Existing Phase14 SQLite checkpoint for the eight offline simulation commands",
    )
    args = p.parse_args(argv)
    if not sys.stdin.isatty():
        print(
            "INTERACTIVE_TTY_REQUIRED; existing non-interactive commands remain available",
            file=sys.stderr,
        )
        return 2
    if args.incubation_state:
        if any(
            (
                args.configuration,
                args.preparation,
                args.dev_test_scope,
                args.platform_root,
                args.incubation_input,
                args.receipt,
                args.simulation_state,
            )
        ):
            print("INCUBATION_CONSOLE_REQUIRES_SEPARATE_MODE", file=sys.stderr)
            return 2
        return incubation_console(args.incubation_state)
    if args.simulation_state and not any(
        (
            args.configuration,
            args.preparation,
            args.dev_test_scope,
            args.platform_root,
            args.incubation_input,
            args.receipt,
        )
    ):
        return simulation_console(args.simulation_state)
    session = None
    tools = None
    dev_authority = None
    approval_gate = console_approval
    try:
        if Path(args.session).name != args.session or args.session in (
            "state.sqlite",
            "llm-request-budget.sqlite",
            ".",
            "..",
        ):
            raise ValueError("INTERACTIVE_SESSION_PATH_INVALID")
        config = load_configuration(args.configuration)
        if bool(args.dev_test_scope) != bool(args.dev_test_sha256):
            raise ValueError("DEV_TEST_EXACT_SCOPE_AND_HASH_REQUIRED")
        if args.dev_test_scope:
            from adaptive_agent_harness.llm.dev_test import DevTestAuthority

            dev_authority = DevTestAuthority(
                Path(args.dev_test_scope).absolute(), args.dev_test_sha256, mode="DEV_TEST"
            )
            if str(Path(args.project).absolute()) != dev_authority.scope.fixture_root or not Path(
                args.output
            ).absolute().is_relative_to(dev_authority.scope.test_root):
                raise ValueError("DEV_TEST_CLI_SCOPE_MISMATCH")
            if args.configuration and content_hash(config.model_dump(mode="json")) != content_hash(
                dev_authority.configuration.model_dump(mode="json")
            ):
                raise ValueError("DEV_TEST_CONFIGURATION_MISMATCH")
            config = dev_authority.configuration
            approval_gate = dev_authority.grant
        preparation = None
        if args.preparation:
            f = Path(args.preparation).absolute()
            raw, _ = read_regular(f.parent, f.name, 1048576, reject_hardlinks=True)
            preparation = AgentPreparation.model_validate_json(raw)
        if dev_authority:
            if preparation is not None:
                dev_authority._check_preparation(preparation.model_dump(mode="json"))
            else:
                preparation = dev_authority.scope.preparation
        output = Path(args.output).absolute()
        project = Path(args.project).absolute()
        if output.is_relative_to(project) or project.is_relative_to(output):
            raise ValueError("INTERACTIVE_OUTPUT_SOURCE_OVERLAP")
        if not output.exists():
            review = {
                "operation": "CREATE_PRIVATE_INTERACTIVE_OUTPUT",
                "path": str(output),
                "mode": "0700",
                "parents_created": False,
                "overwrite": False,
            }
            if approval_gate(review, IntegrationAction.PACKAGE) is None:
                return 2
            no_symlink_ancestors(output)
            with directory_fd(output.parent) as parent:
                info = os.fstat(parent)
                if info.st_uid != os.getuid() or info.st_mode & 0o022:
                    raise ValueError("INTERACTIVE_UNSAFE_OUTPUT_PARENT")
                os.mkdir(output.name, mode=0o700, dir_fd=parent)
                os.fsync(parent)
        with private_output_root(output):
            pass
        incubation_input = None
        if args.incubation_input:
            f = Path(args.incubation_input).absolute()
            raw, _ = read_regular(f.parent, f.name, 65536, reject_hardlinks=True)
            incubation_input = IncubationToolInput.model_validate_json(raw)
        tools = CoreTools(
            Path(args.project),
            output,
            preparation=preparation,
            incubation_input=incubation_input,
            platform_root=Path(args.platform_root).absolute() if args.platform_root else None,
            receipt=Path(args.receipt).absolute() if args.receipt else None,
            advisor_configuration=config.decision_advisor,
        )
        review = session_open_review(
            output / args.session,
            tools,
            config,
            resume=args.resume,
            review_tools_only=args.review_tools_only,
            tool_scope=args.tool_scope,
        )
        approval = approval_gate(review, IntegrationAction.SESSION_OPEN)
        if approval is None:
            return 2
        session = open_authorized_session(
            output / args.session,
            tools,
            config,
            approval,
            resume=args.resume,
            review_tools_only=args.review_tools_only,
            tool_scope=args.tool_scope,
        )
        guided = PreparationAssistant(tools, session)
        harness_flow = None
        guided_review = None
        orchestrator = InteractiveOrchestrator(
            RESTProvider(config),
            tools,
            session,
            approval_gate,
            emit=emit,
            review_tools_only=args.review_tools_only,
            tool_scope=args.tool_scope,
        )

        def propose_preparation(text):
            if not config.network_enabled or not config.structured_output_supported:
                print(
                    "NATURAL_PREPARATION_PROVIDER_BLOCKED; configure a reviewed provider or use /answer explicitly."
                )
                return
            review = NaturalPreparationParser(guided, orchestrator).propose(text)
            emit(
                {
                    "type": "natural_preparation_proposal",
                    "review": review,
                    "sha256": content_hash(review),
                    "choices": "/accept confirms; /edit modifies; /dismiss cancels. Draft unchanged.",
                }
            )

        print(
            "Adaptive Agent Harness CLI\nProvider: " + config.provider + "\nModel: " + config.model
        )
        print(
            "/help /maps /maps-init /world RELATIVE_PATH /simulation-plan FILE /px4-status DB_PATH /ros2-status DB_PATH /porting-status DB_PATH /intents /resume-tool CALL_ID /tools /tool NAME /preparation /questions /answer TEXT /interpret TEXT /proposals /accept /edit /dismiss /review /confirm /preview /save /back /cancel /resume /prepare FILE /configure FILE /model NAME /project PATH /quit"
        )
        if args.simulation_state:
            print(
                "Simulation checkpoint: /agent /harness /maps /simulation /benchmark /adaptation /porting-status /history (read-only; no dispatch)"
            )
        while True:
            try:
                line = input("\n> ").strip()
                if line in ("/quit", "/exit"):
                    return 0
                if not line:
                    continue
                if args.simulation_state:
                    from adaptive_agent_harness.orchestration.simulation_incubation import (
                        SIMULATION_COMMANDS,
                        inspect_simulation,
                        simulation_view,
                    )

                    if line in SIMULATION_COMMANDS:
                        emit(
                            {
                                "type": "simulation_incubation",
                                "result": simulation_view(
                                    inspect_simulation(args.simulation_state.absolute()), line
                                ),
                            }
                        )
                        continue
                if (
                    line.startswith(("/prepare ", "/project ", "/configure ", "/model "))
                    and guided.state is not None
                ):
                    if guided.state.status != "CANCELLED":
                        raise ValueError("PREPARATION_CANCEL_BEFORE_REBIND")
                    session.event(
                        "OPEN",
                        content_hash({"operation": "CLEAR_CANCELLED_PREPARATION"}),
                        preparation=None,
                    )
                    guided_review = None
                if line == "/help":
                    print(
                        "Natural language requests require explicit enabled free-use or paid-price review configuration and per-request approval.\n/tool NAME runs a reviewed local tool without LLM.\nResume with identical --configuration/--project/--preparation/--output and --resume.\n/model and /project require new binding approval; quotas and audit remain. Execution uses existing aah incubate approval CLI separately."
                    )
                    print(
                        "/harness TEXT /harness-status /harness-score REQUEST.json /harness-recommend /harness-select UUID /harness-preview /harness-save; each network/model/write step requires its own approval."
                    )
                elif line.startswith("/harness ") or line.startswith("/harness-"):
                    from adaptive_agent_harness.llm.harness_workflow import PersonalHarnessWorkflow

                    if harness_flow is None or harness_flow.loop is not orchestrator:
                        harness_flow = PersonalHarnessWorkflow(orchestrator)
                    if line.startswith("/harness "):
                        result = harness_flow.propose(line.split(maxsplit=1)[1])
                    elif line == "/harness-status":
                        result = harness_flow.review()
                    elif line.startswith("/harness-score "):
                        from adaptive_agent_harness.advisor.personal_worker import (
                            PersonalLayaChoiceExecutor,
                        )
                        from adaptive_agent_harness.contracts.personal_laya import (
                            PersonalLayaChoiceRequest,
                        )
                        from adaptive_agent_harness.contracts.profiles import ResourceLimits
                        from adaptive_agent_harness.orchestration.environments import (
                            HostHarnessManager,
                        )

                        path = Path(line.split(maxsplit=1)[1]).absolute()
                        raw, _ = read_regular(path.parent, path.name, 120000, reject_hardlinks=True)
                        request = PersonalLayaChoiceRequest.model_validate_json(raw)
                        manager = HostHarnessManager(
                            ResourceLimits(cpu_cores=1, ram_bytes=4 * 1024**3), max_concurrent=1
                        )
                        result = harness_flow.score(
                            request, PersonalLayaChoiceExecutor(manager)
                        ).model_dump(mode="json")
                    elif line == "/harness-recommend":
                        result = harness_flow.recommend()
                    elif line.startswith("/harness-select "):
                        result = harness_flow.confirm(line.split(maxsplit=1)[1])
                    elif line == "/harness-preview":
                        result = harness_flow.preview()
                    elif line == "/harness-save":
                        result = harness_flow.save()
                    else:
                        raise ValueError("HARNESS_COMMAND_UNKNOWN")
                    emit({"type": "personal_harness_workflow", "result": result})
                elif line in ("/maps", "/maps-init") or line.startswith(
                    ("/world ", "/simulation-plan ")
                ):
                    from adaptive_agent_harness.porting.user_world import (
                        discover_user_worlds,
                        inspect_user_world,
                        maps_directory,
                        revalidate_user_world,
                        world_plan_progress,
                        world_progress,
                    )

                    if line == "/maps-init":
                        map_review = {
                            "operation": "PREPARE_USER_MAPS_DIRECTORY",
                            "path": str(tools.project / "maps"),
                            "create_only": True,
                            "world_generation": False,
                        }
                        map_approval = approval_gate(map_review, IntegrationAction.PACKAGE)
                        if map_approval is None:
                            print("MAPS_PREPARATION_DENIED")
                            continue
                        map_approval.require(IntegrationAction.PACKAGE, content_hash(map_review))
                        maps_directory(tools.project, create=True)
                        print(
                            "MAPS_DIRECTORY_READY; add your own SDF world, then reanalyse project"
                        )
                    elif line == "/maps":
                        print(
                            json.dumps(
                                {
                                    "maps": discover_user_worlds(tools.project),
                                    "execution_authority": False,
                                },
                                ensure_ascii=False,
                            )
                        )
                    elif line.startswith("/world "):
                        selected = line.removeprefix("/world ").strip()
                        print(
                            json.dumps(
                                world_progress(inspect_user_world(tools.project, selected)),
                                ensure_ascii=False,
                            )
                        )
                    else:
                        from adaptive_agent_harness.contracts.user_world import UserWorldHarnessPlan

                        path = Path(line.removeprefix("/simulation-plan ").strip()).absolute()
                        raw, _ = read_regular(
                            path.parent, path.name, 1024**2, reject_hardlinks=True
                        )
                        plan = UserWorldHarnessPlan.model_validate_json(raw)
                        revalidate_user_world(tools.project, plan.world)
                        print(json.dumps(world_plan_progress(plan), ensure_ascii=False))
                elif line.startswith("/px4-status "):
                    from adaptive_agent_harness.porting.px4 import telemetry_progress

                    print(
                        json.dumps(
                            telemetry_progress(Path(line.removeprefix("/px4-status ").strip())),
                            ensure_ascii=False,
                        )
                    )
                elif line.startswith("/ros2-status "):
                    from adaptive_agent_harness.porting.ros2 import ros2_progress

                    print(
                        json.dumps(
                            ros2_progress(Path(line.removeprefix("/ros2-status ").strip())),
                            ensure_ascii=False,
                        )
                    )
                elif line.startswith("/porting-status "):
                    from adaptive_agent_harness.porting.edge import live_progress

                    print(
                        json.dumps(
                            live_progress(Path(line.removeprefix("/porting-status ").strip())),
                            ensure_ascii=False,
                        )
                    )
                elif line == "/intents":
                    print(
                        json.dumps([i.model_dump(mode="json") for i in session.state.tool_intents])
                    )
                elif line.startswith("/resume-tool "):
                    orchestrator.resume_tool(line.split(maxsplit=1)[1])
                elif line == "/tools":
                    print(
                        "\n".join(name + ": " + description for name, description in TOOLS.items())
                    )
                elif line in ("/preview", "/save"):
                    if guided.state is not None:
                        guided.verify()
                        if guided.state.status != "MATERIALIZED":
                            raise ValueError("PREPARATION_CONFIRMATION_REQUIRED")
                    if line == "/preview":
                        orchestrator.preview_harness()
                    else:
                        orchestrator.save_preview()
                elif line.startswith("/tool "):
                    if guided.state is not None and line.split(maxsplit=1)[1] in (
                        "generate_harness_plan",
                        "plan_container",
                        "generate_docker_artifacts",
                        "generate_incubation_review",
                    ):
                        guided.verify()
                        if guided.state.status != "MATERIALIZED":
                            raise ValueError("PREPARATION_CONFIRMATION_REQUIRED")
                    orchestrator.tool(line.split(maxsplit=1)[1], {})
                elif line.startswith("/execute-review "):
                    if tools.platform_root is None:
                        raise ValueError("HUMAN_PLATFORM_ROOT_REQUIRED")
                    import hashlib

                    from adaptive_agent_harness.orchestration.personal_incubation import (
                        execute_review,
                    )

                    parts = shlex.split(line)
                    if len(parts) != 3:
                        raise ValueError("EXACT_REVIEW_AND_SHA256_REQUIRED")
                    path = Path(parts[1]).absolute()
                    raw, _ = read_regular(
                        path.parent, path.name, 16 * 1024**2, reject_hardlinks=True
                    )
                    if hashlib.sha256(raw).hexdigest() != parts[2]:
                        raise ValueError("EXECUTION_REVIEW_HASH_MISMATCH")
                    reviewed = json.loads(raw)
                    if (
                        reviewed.get("registration", {}).get("context", {}).get("source_sha256")
                        != tools._source
                    ):
                        raise ValueError("INTERACTIVE_EXECUTION_SOURCE_MISMATCH")
                    review = {
                        "operation": "EXPLICIT_HUMAN_RUNTIME_HANDOFF",
                        "path": str(path),
                        "sha256": parts[2],
                        "scope": reviewed,
                    }
                    grant = approval_gate(review, IntegrationAction.EXECUTE)
                    if grant is None:
                        continue
                    tools.verify()
                    session.event(
                        "TOOL_INTENT",
                        content_hash(review),
                        tool_name="human_runtime_handoff",
                        approval=content_hash(grant.model_dump(mode="json")),
                        approval_reference=grant.approval_id,
                    )
                    result = execute_review(tools.platform_root, path, parts[2])
                    session.event(
                        "TOOL_RESULT",
                        content_hash(review),
                        tool_name="human_runtime_handoff",
                        result=content_hash(result),
                    )
                    emit({"type": "runtime_receipt", "result": result})
                elif line in ("/preparation", "/questions", "/resume"):
                    if (
                        line == "/preparation"
                        and guided.state is not None
                        and guided.state.status == "CANCELLED"
                    ):
                        session.event(
                            "OPEN",
                            content_hash({"operation": "NEW_PREPARATION_AFTER_CANCEL"}),
                            preparation=None,
                        )
                    if guided.state is None:
                        guided.start()
                    elif line == "/resume":
                        guided.resume()
                        tools = guided.tools
                        guided_review = None
                        orchestrator = InteractiveOrchestrator(
                            RESTProvider(config),
                            tools,
                            session,
                            approval_gate,
                            emit=emit,
                            review_tools_only=args.review_tools_only,
                            tool_scope=args.tool_scope,
                        )
                    question = guided.question()
                    emit(
                        {
                            "type": "preparation",
                            "question": question.model_dump(mode="json")
                            if question
                            else "Use /review",
                            "proposal": guided.tools.preparation_proposal(),
                        }
                    )
                elif line == "/review":
                    guided_review = guided.review()
                    emit(
                        {
                            "type": "preparation_review",
                            "review": guided_review,
                            "sha256": content_hash(guided_review),
                        }
                    )
                elif line == "/confirm":
                    if guided_review is None:
                        raise ValueError("PREPARATION_REVIEW_REQUIRED")
                    grant = approval_gate(guided_review, IntegrationAction.TOOL)
                    if grant is None:
                        continue
                    preparation = guided.confirm(guided_review, grant)
                    tools = CoreTools(
                        guided.tools.project,
                        output,
                        preparation=preparation,
                        platform_root=guided.tools.platform_root,
                        receipt=guided.tools.receipt,
                        incubation_input=guided.tools.incubation_input,
                        advisor_configuration=config.decision_advisor,
                    )
                    guided.verify()
                    orchestrator = InteractiveOrchestrator(
                        RESTProvider(config),
                        tools,
                        session,
                        approval_gate,
                        emit=emit,
                        review_tools_only=args.review_tools_only,
                        tool_scope=args.tool_scope,
                    )
                    guided_review = None
                    print(
                        "Preparation MATERIALIZED; /preview continues local Core planning and shows Diff/hashes. /save requires separate PACKAGE approval. Natural language may request the same reviewed tools. No runtime authority."
                    )
                elif line in ("/back", "/cancel"):
                    guided.back() if line == "/back" else guided.cancel()
                    guided_review = None
                    tools = guided.tools
                    orchestrator = InteractiveOrchestrator(
                        RESTProvider(config),
                        tools,
                        session,
                        approval_gate,
                        emit=emit,
                        review_tools_only=args.review_tools_only,
                        tool_scope=args.tool_scope,
                    )
                    print("Preparation changed; previous plan/approval invalidated.")
                elif line.startswith("/interpret "):
                    if guided.state is None:
                        guided.start()
                    propose_preparation(line.split(maxsplit=1)[1])
                elif line in ("/proposals", "/accept", "/edit", "/dismiss"):
                    parser = NaturalPreparationParser(guided, orchestrator)
                    if line in ("/edit", "/dismiss"):
                        parser.dismiss()
                        print(
                            "Proposal dismissed; confirmed values unchanged. Use /answer or /interpret."
                        )
                    else:
                        review = parser.review()
                        if line == "/proposals":
                            emit({"type": "natural_preparation_proposal", "review": review})
                        else:
                            grant = approval_gate(review, IntegrationAction.TOOL)
                            if grant is not None:
                                parser.confirm(review, grant)
                                guided_review = None
                                print(
                                    "Candidate values confirmed; remaining required fields stay UNKNOWN. Use /questions or /review."
                                )
                elif line.startswith("/answer ") or (
                    not line.startswith("/")
                    and guided.state is not None
                    and guided.state.status in ("NEEDS_INPUT", "BLOCKED")
                ):
                    question = guided.question()
                    if question is None:
                        print("All required answers collected; use /review.")
                        continue
                    value = line.split(maxsplit=1)[1] if line.startswith("/answer ") else line
                    if not line.startswith("/answer ") and value.lower() not in (
                        "skip",
                        "unknown",
                        "보류",
                    ):
                        try:
                            guided.validate_answer(question.field_id, value)
                        except (ValueError, OSError):
                            propose_preparation(value)
                            continue
                    question = guided.answer(
                        PreparationAnswer(field_id=question.field_id, value=value, origin="HUMAN")
                    )
                    guided_review = None
                    emit(
                        {
                            "type": "preparation_question",
                            "question": question.model_dump(mode="json")
                            if question
                            else "Use /review",
                        }
                    )
                elif line.startswith("/prepare "):
                    path = Path(line.split(maxsplit=1)[1]).absolute()
                    raw, _ = read_regular(path.parent, path.name, 65536, reject_hardlinks=True)
                    supplied = json.loads(raw)
                    if not isinstance(supplied, dict) or not isinstance(
                        supplied.get("request", {}), dict
                    ):
                        raise ValueError("INTERACTIVE_PREPARATION_SCHEMA_INVALID")
                    tools.verify()
                    supplied.setdefault("request", {}).setdefault(
                        "source_files", tools.agent.source.file_hashes
                    )
                    preparation = AgentPreparation.model_validate(supplied)
                    new_tools = CoreTools(
                        tools.project,
                        output,
                        preparation=preparation,
                        platform_root=tools.platform_root,
                        receipt=tools.receipt,
                        incubation_input=tools.incubation_input,
                        advisor_configuration=config.decision_advisor,
                    )
                    review = {
                        "operation": "CONFIRM_AGENT_PREPARATION",
                        "preparation": preparation.model_dump(mode="json"),
                        "source_sha256": new_tools._source,
                        "planning_sha256": new_tools._planning_fingerprint,
                        "execution_authority": False,
                    }
                    grant = approval_gate(review, IntegrationAction.TOOL)
                    if grant is None:
                        continue
                    new_tools.verify()
                    binding = content_hash(
                        {"context": new_tools.context_hash, "policy": policy_hash()}
                    )
                    session.event(
                        "OPEN",
                        content_hash(review),
                        approval=content_hash(grant.model_dump(mode="json")),
                        source_sha256=new_tools._source,
                        context_sha256=binding,
                    )
                    tools = new_tools
                    guided = PreparationAssistant(tools, session)
                    orchestrator = InteractiveOrchestrator(
                        RESTProvider(config),
                        tools,
                        session,
                        approval_gate,
                        emit=emit,
                        review_tools_only=args.review_tools_only,
                        tool_scope=args.tool_scope,
                    )
                elif line.startswith("/configure "):
                    path = Path(line.split(maxsplit=1)[1]).absolute()
                    raw, _ = read_regular(path.parent, path.name, 65536, reject_hardlinks=True)
                    new_config = LLMConfiguration.model_validate_json(raw)
                    review = {
                        "operation": "CHANGE_LLM_CONFIGURATION",
                        "configuration": new_config.model_dump(mode="json"),
                        "old_configuration_sha256": content_hash(config.model_dump(mode="json")),
                        "preserve_request_budget": True,
                    }
                    grant = approval_gate(review, IntegrationAction.TOOL)
                    if grant is None:
                        continue
                    advisor_changed = content_hash(
                        config.decision_advisor.model_dump(mode="json")
                        if config.decision_advisor
                        else None
                    ) != content_hash(
                        new_config.decision_advisor.model_dump(mode="json")
                        if new_config.decision_advisor
                        else None
                    )
                    config = new_config
                    if advisor_changed:
                        old_tools = tools
                        tools = CoreTools(
                            tools.project,
                            output,
                            preparation=tools.preparation,
                            platform_root=tools.platform_root,
                            receipt=tools.receipt,
                            incubation_input=tools.incubation_input,
                            advisor_configuration=config.decision_advisor,
                        )
                        old_tools.close_advisor()
                        guided = PreparationAssistant(tools, session)
                        guided_review = None
                    session.event(
                        "OPEN",
                        content_hash(review),
                        approval=content_hash(grant.model_dump(mode="json")),
                        configuration=config,
                        context_sha256=content_hash(
                            {"context": tools.context_hash, "policy": policy_hash()}
                        ),
                    )
                    orchestrator = InteractiveOrchestrator(
                        RESTProvider(config),
                        tools,
                        session,
                        approval_gate,
                        emit=emit,
                        review_tools_only=args.review_tools_only,
                        tool_scope=args.tool_scope,
                    )
                elif line.startswith("/model ") or line.startswith("/project "):
                    model_change = line.startswith("/model ")
                    value = line.split(maxsplit=1)[1]
                    review = {
                        "operation": "REBIND_INTERACTIVE_SESSION",
                        "kind": "MODEL" if model_change else "PROJECT",
                        "value": value,
                        "reset_authority": True,
                        "new_model_network_disabled": model_change,
                    }
                    grant = approval_gate(review, IntegrationAction.TOOL)
                    if grant is None:
                        continue
                    if model_change:
                        config = LLMConfiguration.model_validate(
                            {
                                **config.model_dump(),
                                "model": value,
                                "network_enabled": False,
                                "free_usage_confirmed": False,
                                "free_model_allowlist": (),
                                "tools_supported": False,
                                "structured_output_supported": False,
                            }
                        )
                        print(
                            "New model network/capabilities disabled. Use /configure FILE for a separately reviewed model configuration; no paid fallback."
                        )
                    else:
                        tools = CoreTools(
                            Path(value),
                            output,
                            platform_root=tools.platform_root,
                            advisor_configuration=config.decision_advisor,
                        )
                    guided = PreparationAssistant(tools, session)
                    binding = content_hash({"context": tools.context_hash, "policy": policy_hash()})
                    session.event(
                        "OPEN",
                        content_hash(review),
                        approval=content_hash(grant.model_dump(mode="json")),
                        configuration=config,
                        project_reference=str(tools.project),
                        source_sha256=tools._source,
                        context_sha256=binding,
                    )
                    orchestrator = InteractiveOrchestrator(
                        RESTProvider(config),
                        tools,
                        session,
                        approval_gate,
                        emit=emit,
                        review_tools_only=args.review_tools_only,
                        tool_scope=args.tool_scope,
                    )
                elif line.startswith("/"):
                    print("UNKNOWN_LOCAL_COMMAND")
                else:
                    if guided.state is not None and guided.state.status != "MATERIALIZED":
                        print(
                            "Preparation pending: use /questions, /review, /confirm or /cancel. No model action granted."
                        )
                        continue
                    if (
                        tools.preparation is None
                        and guided.state is None
                        and any(
                            word in line.lower() for word in ("harness", "하네스", "dockerfile")
                        )
                    ):
                        guided.start()
                        if config.network_enabled and config.structured_output_supported:
                            propose_preparation(line)
                        emit(
                            {
                                "type": "preparation_question",
                                "question": guided.question().model_dump(mode="json"),
                            }
                        )
                    else:
                        orchestrator.turn(line)
            except (ValueError, OSError, RuntimeError) as error:
                code = (
                    str(error)
                    if re.fullmatch("[A-Z_]{3,90}", str(error))
                    else "INTERACTIVE_OPERATION_FAILED"
                )
                print(
                    code
                    + "; no automatic retry or approval. Local evidence and prior artifacts preserved."
                )
                if getattr(error, "retry_after", None) is not None:
                    print(
                        f"Provider Retry-After: {error.retry_after} seconds; automatic retry disabled"
                    )
                if session.failed:
                    return 2
            finally:
                if dev_authority and session and not session.failed:
                    dev_authority.settle(session)
    except (EOFError, KeyboardInterrupt):
        return 0
    except (ValueError, OSError, RuntimeError):
        print(
            "INTERACTIVE_INITIALIZATION_BLOCKED; verify paths/configuration/source/session integrity",
            file=sys.stderr,
        )
        return 2
    finally:
        try:
            if tools:
                tools.close_advisor()
        finally:
            if session:
                session.close()
            if dev_authority:
                dev_authority.close()
