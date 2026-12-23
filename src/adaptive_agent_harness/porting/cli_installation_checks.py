"""Fixed post-install check specification for a future approved installation driver.

This adapter does not spawn processes, issue approval, or import candidate packages.
Only an isolated installation executor may run these commands after its policy gate.
"""

import json
from pathlib import PurePosixPath


def content_hash(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


# No user-supplied code/argv: inspect the installed distribution and explicit imports.
METADATA_CODE = (
    "import importlib.metadata as m,json,sys; "
    "import adaptive_agent_harness,adaptive_agent_harness.cli; "
    "d=m.distribution('adaptive-agent-harness'); "
    "print(json.dumps({'name':d.metadata['Name'],'version':d.version,"
    "'prefix':sys.prefix,'base_prefix':sys.base_prefix,'sys_path':sys.path,"
    "'module':adaptive_agent_harness.__file__,"
    "'entrypoints':[{ 'name':e.name,'value':e.value,'group':e.group} "
    "for e in d.entry_points]}))"
)


def cli_check_plan(venv: str, *, personal: bool = False) -> dict:
    """Pin help-only CLI commands, sandbox output prefix and non-shell argv."""
    path = PurePosixPath(venv)
    if not path.is_absolute() or ".." in path.parts or str(path) != venv or path.name != "venv":
        raise ValueError("INVALID_CLI_CHECK_PREFIX")
    plan = {
        "schema_version": "1.0",
        "venv": venv,
        "commands": [
            [str(path / "bin/python"), "-I", "-B", "-c", METADATA_CODE],
            *[
                [str(path / "bin/aah"), *args]
                for args in (["--help"], ["chat", "--help"], ["doctor", "--help"])
            ],
        ],
        "per_command_timeout_seconds": 10,
        "stdout_limit_bytes": 65536,
        "inherit_environment": False,
        "execution_authorized": False,
        "required_gate": "EXACT_NEW_INSTALLATION_APPROVAL_AND_SANDBOX_PREFLIGHT",
        "required_conditions": [
            "RECORD_AND_ALL_INSTALLED_FILE_HASHES_VERIFIED",
            "NO_UNAPPROVED_PTH_OR_SITE_CUSTOMIZATION",
            "NO_SYSTEM_SITE_PACKAGES",
            "NO_HOME_OR_DOCKER_SOCKET_MOUNT",
            "NETWORK_NONE_NONROOT_READONLY_INPUTS_RESOURCE_LIMITS",
            "ENTRYPOINT_SHEBANG_RESOLVES_TO_APPROVED_VENV_INTERPRETER",
            "NO_STATE_DATABASE_OR_AUDIT_INITIALIZATION",
            "ALL_INPUTS_UNCHANGED_AFTER_EXECUTION",
        ],
    }

    if personal:
        plan["scope"] = "PERSONAL_CLI_INSTALL"
        plan["required_gate"] = "EXACT_PERSONAL_INSTALL_USER_REVIEW"
        plan["required_conditions"] = [
            condition
            for condition in plan["required_conditions"]
            if condition
            not in (
                "NO_HOME_OR_DOCKER_SOCKET_MOUNT",
                "NETWORK_NONE_NONROOT_READONLY_INPUTS_RESOURCE_LIMITS",
            )
        ] + ["USER_PROCESS_NOT_SECURITY_SANDBOX"]
    return plan


def validate_cli_observations(plan: dict, observations: list[dict]) -> None:
    """Validate bounded executor evidence; does not assert container authenticity."""
    expected = cli_check_plan(plan["venv"], personal=plan.get("scope") == "PERSONAL_CLI_INSTALL")
    if content_hash(plan) != content_hash(expected):
        raise ValueError("CLI_CHECK_PLAN_CHANGED")
    if len(observations) != len(expected["commands"]):
        raise ValueError("CLI_CHECK_RESULTS_MISSING")
    for argv, result in zip(expected["commands"], observations, strict=True):
        if result.get("argv") != argv or result.get("exit_code") != 0:
            raise ValueError("CLI_CHECK_COMMAND_FAILED")
        if result.get("timeout") is not False or result.get("truncated") is not False:
            raise ValueError("CLI_CHECK_OBSERVATION_INCOMPLETE")
        if result.get("state_files_unchanged") is not True:
            raise ValueError("CLI_CHECK_STATE_MUTATION")
    data = observations[0].get("metadata", {})
    prefix = expected["venv"]
    if (
        data.get("name") != "adaptive-agent-harness"
        or data.get("version") != "0.1.0.dev0"
        or data.get("prefix") != prefix
        or not str(data.get("module", "")).startswith(prefix + "/")
        or {"name": "aah", "value": "adaptive_agent_harness.cli:main", "group": "console_scripts"}
        not in data.get("entrypoints", [])
    ):
        raise ValueError("INSTALLED_CLI_METADATA_MISMATCH")


PRODUCT_INSTALL_PINS = {
    "adaptive-agent-harness": "48fcc3cd7a5b01645c7f401d5139959933e5ea687e4d5d46e875382f89b8f323",
    "pydantic": "346a034f080da3755d8e9cb5e00e8b07de1d39e4f6e2c87d8ab7cafa0b269a73",
    "pydantic-core": "0fc5be0abd4a407e200d844b404e33639a554e7bd0d448e7b9ae181be4789ac2",
    "annotated-types": "f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0",
    "typing-extensions": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
    "typing-inspection": "65b8397ba37ccbce054456aaccddfc91e6e3083c92824df348d96ca832f3f147",
    "packaging": "d7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c",
}


def validate_product_install_scope(plan):
    actual = {w.name.replace("_", "-"): w.sha256 for w in plan.specification.dependencies.wheels}
    b = plan.sandbox
    if actual != PRODUCT_INSTALL_PINS or len(plan.specification.dependencies.wheels) != 7:
        raise ValueError("UNREVIEWED_CLI_INSTALL_INPUTS")
    if (b.cpu_cores, b.ram_bytes, b.pids, b.timeout_seconds) != (1, 536870912, 16, 180):
        raise ValueError("CLI_INSTALL_RESOURCE_POLICY_MISMATCH")
    if not plan.require_distinct_user_namespace:
        raise ValueError("CLI_INSTALL_DISTINCT_USER_NAMESPACE_REQUIRED")
