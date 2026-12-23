"""Personal venv planning and offline simulation only. No installation subprocess."""

import configparser
import hashlib
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from packaging.utils import parse_wheel_filename

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.personal_cli_installation import (
    PersonalInstallPlan,
    PersonalInstallRequest,
    PersonalInstallResult,
    PersonalInstallReview,
    PersonalInstallVerification,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.build_backends import verified_members
from adaptive_agent_harness.porting.cli_installation_checks import (
    PRODUCT_INSTALL_PINS,
    cli_check_plan,
    validate_cli_observations,
)
from adaptive_agent_harness.porting.personal_installation import PINNED_INSTALLER, PINNED_RUNTIME
from adaptive_agent_harness.porting.wheel_review import review_wheels


def implementation_hash() -> str:
    from adaptive_agent_harness.contracts import personal_cli_installation
    from adaptive_agent_harness.porting import (
        build_backends,
        cli_installation_checks,
        dependencies,
        wheel_review,
    )

    return hashlib.sha256(
        b"".join(
            Path(m.__file__).read_bytes()
            for m in (
                personal_cli_installation,
                cli_installation_checks,
                wheel_review,
                dependencies,
                build_backends,
            )
        )
        + Path(__file__).with_name("personal_install_executor.py").read_bytes()
        + Path(__file__).read_bytes()
    ).hexdigest()


def validate_target(target: str) -> None:
    p = Path(target)
    if not p.is_absolute() or ".." in p.parts or str(p) != target or p.name != "venv":
        raise ValueError("PERSONAL_TARGET_MUST_BE_NEW_VENV")
    no_symlink_ancestors(p.parent)
    parent = p.parent.resolve(strict=True)
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022 or not info.st_mode & 0o200:
        raise ValueError("PERSONAL_OUTPUT_PARENT_UNSAFE")
    if p.exists() or p.is_symlink():
        raise ValueError("PERSONAL_TARGET_EXISTS")
    if any(x in p.parts for x in (".venv", "site-packages", "conda", "envs")):
        raise ValueError("EXISTING_ENVIRONMENT_SCOPE_FORBIDDEN")


def prepare_personal_install(request: PersonalInstallRequest) -> PersonalInstallPlan:
    """Read exact inputs; content warnings inform user choice, not managed exceptions."""
    r = PersonalInstallRequest.model_validate_json(request.model_dump_json())
    validate_target(r.target)
    for name, digest, expected in (
        (r.interpreter, r.interpreter_sha256, PINNED_RUNTIME),
        (r.installer, r.installer_sha256, PINNED_INSTALLER),
    ):
        p = Path(name)
        raw, _ = read_regular(p.parent, p.name, 256 * 1024**2, reject_hardlinks=True)
        if digest != expected or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("PERSONAL_RUNTIME_OR_TOOL_CHANGED")
    lockpath = Path(r.requirements_path)
    no_symlink_ancestors(lockpath.parent)
    lockpath.parent.resolve(strict=True)
    if (
        ".." in lockpath.parts
        or str(lockpath) != r.requirements_path
        or lockpath.is_relative_to(r.target)
    ):
        raise ValueError("PERSONAL_LOCK_PATH_INVALID")
    actual = {str(parse_wheel_filename(Path(w.path).name)[0]): w.sha256 for w in r.wheels}
    if actual != PRODUCT_INSTALL_PINS:
        raise ValueError("PERSONAL_PRODUCT_MANIFEST_MISMATCH")
    inputs = [dict(path=w.path, sha256=w.sha256, size_bytes=w.size_bytes) for w in r.wheels]
    report = review_wheels(inputs, python_version=r.python_version)
    # Credential findings remain visible but do not manufacture a managed exception.
    findings = tuple(x for x in report["blockers"] if ":CONTENT_POLICY_REJECTED:" in x)
    if report["dependency_status"] != "SATISFIABLE" or set(report["blockers"]) - set(findings):
        raise ValueError("PERSONAL_DEPENDENCIES_UNSATISFIED")
    product = next(
        w for w in r.wheels if w.sha256 == PRODUCT_INSTALL_PINS["adaptive-agent-harness"]
    )
    p = Path(product.path)
    artifact = WheelArtifact(
        name="adaptive-agent-harness",
        version="0.1.0.dev0",
        filename=p.name,
        sha256=product.sha256,
        size_bytes=product.size_bytes,
    )
    members = verified_members(p.parent, artifact, limit=64 * 1024**2)
    ep = next((v for k, v in members.items() if k.endswith(".dist-info/entry_points.txt")), None)
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(ep.decode() if ep else "")
    if parser.get("console_scripts", "aah", fallback=None) != "adaptive_agent_harness.cli:main":
        raise ValueError("PERSONAL_ENTRYPOINT_MISSING")
    lock = "".join(
        f"{parse_wheel_filename(Path(w.path).name)[0]} @ {Path(w.path).as_uri()} --hash=sha256:{w.sha256}\n"
        for w in sorted(r.wheels, key=lambda w: w.path)
    )
    if lockpath.exists() or lockpath.is_symlink():
        raw, _ = read_regular(lockpath.parent, lockpath.name, 65536, reject_hardlinks=True)
        if raw != lock.encode():
            raise ValueError("PERSONAL_LOCK_COLLISION")
    commands = (
        (
            r.installer,
            "venv",
            "--offline",
            "--no-config",
            "--no-project",
            "--no-python-downloads",
            "--python",
            r.interpreter,
            r.target,
        ),
        (
            r.installer,
            "pip",
            "install",
            "--offline",
            "--no-config",
            "--no-index",
            "--no-build",
            "--no-deps",
            "--require-hashes",
            "--python",
            r.target + "/bin/python",
            "--requirement",
            r.requirements_path,
        ),
    )
    return PersonalInstallPlan(
        request=r,
        implementation_sha256=implementation_hash(),
        manifest_sha256=content_hash(actual),
        dependency_graph=report["graph"],
        requirements_lock=lock,
        commands=commands,
        cli_checks=cli_check_plan(r.target, personal=True),
        content_findings=findings,
    )


def validate_personal_approval(plan: PersonalInstallPlan, review: PersonalInstallReview) -> None:
    r = PersonalInstallReview.model_validate_json(review.model_dump_json())
    fresh = prepare_personal_install(plan.request)
    if content_hash(fresh.model_dump(mode="json")) != content_hash(plan.model_dump(mode="json")):
        raise ValueError("PERSONAL_PLAN_CHANGED")
    if (
        r.decision != "APPROVE"
        or r.expires_at <= datetime.now(UTC)
        or r.plan_sha256 != content_hash(plan.model_dump(mode="json"))
        or not r.acknowledges_user_process_execution
        or not r.acknowledges_no_security_sandbox
        or (plan.content_findings and not r.acknowledges_content_findings)
    ):
        raise ValueError("PERSONAL_APPROVAL_REQUIRED_OR_MISMATCH")


def simulate_personal_install(
    plan: PersonalInstallPlan,
    review: PersonalInstallReview,
    *,
    install_exit_code: int,
    cli_observations: list[dict],
    timeout: bool = False,
) -> PersonalInstallResult:
    validate_personal_approval(plan, review)
    error = None
    if timeout or install_exit_code != 0:
        error = "PERSONAL_INSTALL_TIMEOUT" if timeout else "PERSONAL_INSTALL_FAILED"
    else:
        try:
            validate_cli_observations(plan.cli_checks, cli_observations)
        except (ValueError, KeyError, TypeError):
            error = "PERSONAL_CLI_VERIFICATION_FAILED"
    return PersonalInstallResult(
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        state="SIMULATED_FAILED" if error else "SIMULATED_SUCCESS",
        verification=PersonalInstallVerification(cli_passed=error is None, error_code=error),
        audit=("SIMULATED_APPROVAL_CHECKED", "SIMULATED_INSTALL_RESULT", "SIMULATED_CLI_RESULT"),
    )
