"""Account status defaults to local-only; explicit remote option requires exact approval."""

import json

from adaptive_agent_harness.llm.configuration import load_configuration


def main(argv):
    from adaptive_agent_harness.cli import _Parser
    from adaptive_agent_harness.llm.account_readiness import query_files

    parser = _Parser(prog="aah provider")
    sub = parser.add_subparsers(dest="operation", required=True, parser_class=_Parser)
    status = sub.add_parser("status")
    status.add_argument("--remote", action="store_true")
    status.add_argument("--plan")
    status.add_argument("--approval")
    status.add_argument("--approval-sha256")
    status.add_argument("--configuration", help="LLMConfiguration JSON; overrides environment")
    try:
        args = parser.parse_args(argv)
        configuration = load_configuration(args.configuration)
        if not args.remote:
            if args.plan or args.approval or args.approval_sha256:
                raise ValueError("REMOTE_OPTION_REQUIRED")
            print(
                json.dumps(
                    {
                        "provider": configuration.provider,
                        "model": configuration.model,
                        "scope": "LOCAL_ONLY",
                        "account": "UNKNOWN",
                        "network_requests": 0,
                        "credential_read": False,
                    }
                )
            )
            return 0
        if not all((args.plan, args.approval, args.approval_sha256)):
            raise ValueError("ACCOUNT_APPROVAL_REQUIRED")
        if configuration.provider != "openrouter":
            raise ValueError("ACCOUNT_REMOTE_PROVIDER_UNSUPPORTED")
        result = query_files(args.plan, args.approval, args.approval_sha256)
        print(json.dumps(result))
        return 0 if result["account_verified"] else 1
    except Exception:
        print(json.dumps({"status": "BLOCKED", "error": "ACCOUNT_REVIEW_OR_EXECUTION_FAILED"}))
        return 1
