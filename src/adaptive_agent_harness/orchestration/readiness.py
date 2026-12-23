"""Offline deployment inspection and read-only Personal preflight, not a new runner."""

import ast
import hashlib
import importlib.metadata
import json
import platform
import shutil
import subprocess
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from adaptive_agent_harness.contracts.integration import IntegratedExecutionRequest, OnboardedAgent
from adaptive_agent_harness.contracts.readiness import (
    PersonalPreflight,
    ReadinessCheck,
    RuntimeCapability,
)
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.bootstrap import doctor, load_profile
from adaptive_agent_harness.porting.execution_review import execution_policy_binding
from adaptive_agent_harness.porting.incubation_review import trial_commands
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import private_output_root
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def _read(root: Path, relative: str) -> bytes:
    return read_regular(root, relative, 16 * 1024**2, reject_hardlinks=True)[0]


def deployment_audit(root: Path) -> dict:
    """Static package/lock/entrypoint checks. Does not build, install or resolve online."""
    root = root.absolute()
    project = tomllib.loads(_read(root, "pyproject.toml").decode())
    lock = tomllib.loads(_read(root, "uv.lock").decode())
    p = project["project"]
    errors = []
    packages = lock.get("package", [])
    own = [v for v in packages if canonicalize_name(v["name"]) == canonicalize_name(p["name"])]

    def requirements(values):
        return sorted(str(Requirement(v)) for v in values)

    def metadata(values):
        return sorted(str(Requirement(v["name"] + v.get("specifier", ""))) for v in values)

    if len(own) != 1:
        errors.append("LOCK_PROJECT_MISSING_OR_DUPLICATE")
    else:
        entry = own[0]
        if entry["version"] != p["version"] or requirements(p.get("dependencies", [])) != metadata(
            entry.get("metadata", {}).get("requires-dist", [])
        ):
            errors.append("LOCK_DEPENDENCIES_MISMATCH")
        for group, values in project.get("dependency-groups", {}).items():
            if not all(isinstance(v, str) for v in values):
                errors.append("LOCK_GROUP_UNSUPPORTED")
            elif requirements(values) != metadata(
                entry.get("metadata", {}).get("requires-dev", {}).get(group, [])
            ):
                errors.append("LOCK_DEV_DEPENDENCIES_MISMATCH")
    for declaration in p.get("dependencies", []):
        requirement = Requirement(declaration)
        resolved = [
            v
            for v in packages
            if canonicalize_name(v["name"]) == canonicalize_name(requirement.name)
        ]
        if len(resolved) != 1 or resolved[0]["version"] not in requirement.specifier:
            errors.append("LOCK_RESOLVED_VERSION_MISMATCH")
    for package in packages:
        for dependency in package.get("dependencies", []):
            if not any(
                canonicalize_name(v["name"]) == canonicalize_name(dependency["name"])
                for v in packages
            ):
                errors.append("LOCK_TRANSITIVE_PACKAGE_MISSING")
    # Supported project is exactly Python 3.12; reject unknown lock constraints.
    if p["requires-python"] != ">=3.12,<3.13" or lock.get("requires-python") not in (
        "==3.12.*",
        ">=3.12,<3.13",
    ):
        errors.append("LOCK_PYTHON_MISMATCH")
    if p.get("scripts", {}).get("aah") != "adaptive_agent_harness.cli:main":
        errors.append("CLI_ENTRY_POINT_MISSING")
    if project.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get(
        "wheel", {}
    ).get("packages") != ["src/adaptive_agent_harness"]:
        errors.append("PACKAGE_LAYOUT_UNSUPPORTED")
    source = root / "src/adaptive_agent_harness"
    hashes = {}
    absolute_literals = []
    approval_scope_literals = []
    for path in sorted(source.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        raw = _read(root, relative)
        hashes[relative] = hashlib.sha256(raw).hexdigest()
        tree = ast.parse(raw, filename=relative)
        if relative == "src/adaptive_agent_harness/cli.py" and not any(
            isinstance(node, ast.FunctionDef) and node.name == "main" for node in tree.body
        ):
            errors.append("CLI_FUNCTION_MISSING")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.startswith(("/home/", "/Users/"))
                and len(Path(node.value).parts) > 2
            ):
                # This immutable historical build authority is not a user Runtime path.
                # Retain the finding; only the exact reviewed module/assignment is classified.
                release_scope = (
                    relative == "src/adaptive_agent_harness/porting/trusted_product.py"
                    and hashes[relative]
                    == "854dc42c8a3ba6664d6729fa0db452d7be2f3eca691c52d34aaa9c92766b195b"
                    and any(
                        isinstance(stmt, ast.Assign)
                        and stmt.value is node
                        and len(stmt.targets) == 1
                        and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id == "RELEASE_OUTPUT"
                        for stmt in tree.body
                    )
                )
                finding = {"file": relative, "line": node.lineno}
                if release_scope:
                    approval_scope_literals.append(finding | {"scope": "HISTORICAL_BUILD_ONLY"})
                else:
                    absolute_literals.append(finding)
    for required in ("cli.py", "__main__.py", "dual_cli.py", "orchestration/bootstrap.py"):
        if "src/adaptive_agent_harness/" + required not in hashes:
            errors.append("DISTRIBUTION_MODULE_MISSING:" + required)
    if absolute_literals:
        errors.append("DEVELOPER_ABSOLUTE_PATH")
    build_lock = "UNKNOWN"
    if (root / "requirements-build.lock").exists():
        import re

        requirements = []
        for line in _read(root, "requirements-build.lock").decode().splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]+==[^ ]+) --hash=sha256:([0-9a-f]{64})", line)
            if match is None:
                errors.append("BUILD_HASH_LOCK_INVALID")
                continue
            requirements.append(str(Requirement(match[1])))
        if sorted(requirements) != sorted(
            str(Requirement(v)) for v in project["build-system"]["requires"]
        ):
            errors.append("BUILD_HASH_LOCK_MISMATCH")
        else:
            build_lock = "CANDIDATE_HASH_LOCKED_NOT_ACQUIRED"
    return {
        "status": "BLOCKED" if errors else "STATIC_VERIFIED",
        "errors": errors,
        "package_files": hashes,
        "absolute_path_locations": absolute_literals,
        "historical_build_scope_locations": approval_scope_literals,
        "pyproject_sha256": hashlib.sha256(_read(root, "pyproject.toml")).hexdigest(),
        "lock_sha256": hashlib.sha256(_read(root, "uv.lock")).hexdigest(),
        "dependencies": p.get("dependencies", []),
        "development_dependencies": project.get("dependency-groups", {}),
        "build_requirements": project["build-system"]["requires"],
        "build_backend_lock": build_lock,
        "wheel_build": "NOT_TESTED",
        "clean_install": "NOT_TESTED",
    }


def capability_from_info(info: dict | None) -> RuntimeCapability:
    if not info:
        return RuntimeCapability()
    options = info.get("SecurityOptions", [])
    if not isinstance(options, list) or not all(isinstance(v, str) for v in options):
        return RuntimeCapability()
    names = {v.split(",")[0].removeprefix("name=") for v in options}
    return RuntimeCapability(
        daemon_version=info.get("ServerVersion"),
        security_options=tuple(options),
        cgroup_version=info.get("CgroupVersion"),
        remapping_configured="SUPPORTED" if "userns" in names else "UNSUPPORTED",
        rootless_configured="SUPPORTED" if "rootless" in names else "UNSUPPORTED",
        evidence_kind="DAEMON_QUERY",
    )


def runtime_capability(*, query_daemon: bool = False) -> RuntimeCapability:
    """Optional bounded Unix-socket query; never follows Docker contexts or remote endpoints."""
    if not query_daemon or not Path("/usr/bin/docker").is_file():
        return RuntimeCapability()
    try:
        result = subprocess.run(
            [
                "/usr/bin/docker",
                "--host",
                "unix:///var/run/docker.sock",
                "info",
                "--format",
                '{"ServerVersion":{{json .ServerVersion}},"SecurityOptions":{{json .SecurityOptions}},"CgroupVersion":{{json .CgroupVersion}}}',
            ],
            cwd="/",
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={"PATH": "/usr/bin:/bin", "DOCKER_CONFIG": "/nonexistent-aah-config"},
        )
        return (
            capability_from_info(json.loads(result.stdout))
            if result.returncode == 0
            else RuntimeCapability()
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return RuntimeCapability()


def tooling_status(*, query_uv: bool = False) -> dict:
    uv = shutil.which("uv")
    version = None
    if uv and query_uv:
        try:
            result = subprocess.run(
                [uv, "--version"], cwd="/", capture_output=True, text=True, timeout=3, check=False
            )
            if result.returncode == 0 and result.stdout.startswith("uv "):
                version = result.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    installed = {}
    for name in ("adaptive-agent-harness", "pydantic", "packaging"):
        try:
            installed[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed[name] = None
    try:
        entrypoint = any(
            e.group == "console_scripts"
            and e.name == "aah"
            and e.value == "adaptive_agent_harness.cli:main"
            for e in importlib.metadata.distribution("adaptive-agent-harness").entry_points
        )
    except importlib.metadata.PackageNotFoundError:
        entrypoint = False
    return {
        "installed_cli_entrypoint": entrypoint,
        "python": platform.python_version(),
        "uv": version,
        "uv_installed": uv is not None,
        "installed": installed,
        "clean_install": "NOT_TESTED",
        "action": "Approve an exact installation plan before uv sync --locked; no automatic installation.",
    }


def personal_preflight(
    root: Path,
    project: Path,
    review_path: Path | None = None,
    approved_sha256: str | None = None,
    *,
    probe_tools: bool = False,
) -> PersonalPreflight:
    """One read-only aggregation of existing policy, source, output and SQLite gates."""
    checks = []
    fingerprints = {}

    def add(name, ok, code, action):
        checks.append(
            ReadinessCheck(name=name, status="PASS" if ok else "BLOCKED", code=code, action=action)
        )

    audit = deployment_audit(project)
    add(
        "deployment",
        not audit["errors"],
        "PACKAGE_STATIC_CHECK",
        "Resolve package/lock/entrypoint findings before installation.",
    )
    fingerprints["lock"] = audit["lock_sha256"]
    tools = tooling_status(query_uv=probe_tools)
    add(
        "uv",
        tools["uv"] is not None,
        "UV_VERSION_REQUIRED",
        "Install a reviewed uv version separately; do not auto-download.",
    )
    add(
        "python",
        platform.python_version() in SpecifierSet(">=3.12,<3.13"),
        "PYTHON_312_REQUIRED",
        "Select an approved Python 3.12 interpreter.",
    )
    add(
        "installation",
        all(tools["installed"].values()),
        "INSTALLATION_METADATA_REQUIRED",
        "Approve a clean locked installation; current metadata is not clean-install evidence.",
    )
    add(
        "installed_cli",
        tools["installed_cli_entrypoint"],
        "INSTALLED_CLI_ENTRYPOINT_MISSING",
        "Install the complete reviewed source after approval; module invocation alone is not console installation.",
    )
    installed_ok = True
    for declaration in audit["dependencies"]:
        requirement = Requirement(declaration)
        version = tools["installed"].get(requirement.name)
        installed_ok = installed_ok and version is not None and version in requirement.specifier
    add(
        "installed_dependency_constraints",
        installed_ok,
        "INSTALLED_VERSION_MISMATCH",
        "Review installed distribution metadata against the lock before clean installation.",
    )
    git_status = None
    if probe_tools and (project / ".git").exists():
        try:
            response = subprocess.run(
                [
                    "git",
                    "-c",
                    "core.fsmonitor=false",
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                    "--ignore-submodules=all",
                ],
                cwd=project,
                capture_output=True,
                timeout=5,
                check=False,
            )
            if response.returncode == 0:
                git_status = response.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    add(
        "git_source",
        git_status == b"",
        "SOURCE_REVISION_NOT_CLEAN_OR_UNVERIFIED",
        "Review a complete source manifest/commit candidate; do not commit unrelated work automatically.",
    )
    profile = load_profile(root)  # schema, path and Audit checked by existing read-only store
    fingerprints["profile"] = profile.digest
    health = doctor(root)
    add(
        "host",
        not health["blockers"],
        "HOST_CAPABILITY_UNVERIFIED",
        "Review doctor blockers; verify namespaces with a separately approved fixture.",
    )
    with SQLiteHarnessStateStore(root / "state.sqlite", read_only=True) as store:
        state = store.load()
        add(
            "sqlite_audit_reservations",
            state is not None and not state.host.reservations,
            "RECOVERY_REQUIRED_IF_RESERVED",
            "Reconcile active/unknown reservations; never release based on absence.",
        )
    with private_output_root(root / "results"):
        add(
            "output_root",
            True,
            "PRIVATE_OUTPUT_ROOT",
            "Preserve exclusive creation and no-follow checks at execution.",
        )
    if review_path is None:
        add(
            "approval",
            False,
            "EXACT_REVIEW_REQUIRED",
            "Generate a new review bound to this source/configuration; request explicit approval.",
        )
    else:
        raw = _read(review_path.absolute().parent, review_path.name)
        review = json.loads(raw)
        digest = hashlib.sha256(raw).hexdigest()
        fingerprints["review"] = digest
        add(
            "approval_hash",
            digest == approved_sha256,
            "EXPLICIT_REVIEW_SHA_REQUIRED",
            "A digest input is an attestation by the caller, never automatic approval.",
        )
        add(
            "review_state",
            review.get("status") == "REQUESTED" and not review.get("blockers"),
            "REVIEW_BLOCKED",
            "Resolve blockers and regenerate; never edit or reuse previous approval.",
        )
        add(
            "implementation",
            review.get("implementation_sha256") == implementation_hash()
            and review.get("profile_sha256") == profile.digest,
            "IMPLEMENTATION_OR_PROFILE_CHANGED",
            "Regenerate review after any code/config change.",
        )
        record = OnboardedAgent.model_validate(review["registration"])
        verify_onboarding(PortingManager(), record)
        fingerprints["source"] = record.context.source_sha256
        fingerprints["specification"] = record.context.harness_specification_sha256
        tickets = tuple(IntegratedExecutionRequest.model_validate(t) for t in review["tickets"])
        try:
            bindings = [execution_policy_binding(profile.core, record, t) for t in tickets]
            valid = (
                bindings == review["policy_bindings"]
                and [trial_commands(record, t, docker_binary="/usr/bin/docker") for t in tickets]
                == review["commands"]
            )
        except ValueError:
            valid = False
        add(
            "policy_identity_expiry_commands",
            bool(tickets) and valid,
            "EXECUTION_BINDING_REQUIRED",
            "Resolve policy/expiry/identity mismatch with a new review.",
        )
        output = Path(review["output"])
        add(
            "output_scope",
            output.parent == root / "results" and not output.exists() and not output.is_symlink(),
            "OUTPUT_COLLISION_OR_SCOPE",
            "Use a fresh approved direct child of private results; do not overwrite.",
        )
    add(
        "live_runtime",
        False,
        "LIVE_ISOLATION_NOT_TESTED",
        "Separately approve namespace fixture; preflight never grants runtime authority.",
    )
    return PersonalPreflight(checks=tuple(checks), fingerprints=fingerprints)


def release_inventory(root: Path, paths: list[str]) -> dict:
    """Classify a proposed Git set, never stage it or silently exempt secret findings."""
    from collections import Counter
    from pathlib import PurePosixPath

    from adaptive_agent_harness.contracts.harness import reject_packaging_content

    entries = []
    for relative in sorted(set(paths)):
        path = PurePosixPath(relative)
        if path.is_absolute() or ".." in path.parts or str(path) != relative or "\\" in relative:
            raise ValueError("INVALID_RELEASE_PATH")
        if path.parts[0] in ("artifacts", ".aah"):
            category = "APPROVAL_OR_EXECUTION_RECORD"
        elif any(
            p in (".git", ".venv", ".cache", "__pycache__", "build", "dist") for p in path.parts
        ):
            category = "GENERATED_ARTIFACT"
        elif path.name.startswith((".env", "credentials", "id_rsa")) or path.suffix in (
            ".pem",
            ".key",
            ".p12",
        ):
            category = "POSSIBLE_SECRET"
        elif path.name == ".gitkeep":
            category = "GENERATED_ARTIFACT"
        elif relative.startswith("src/"):
            category = "REQUIRED_SOURCE"
        elif relative.startswith("tests/fixtures/"):
            category = "FIXTURE"
        elif relative.startswith("tests/"):
            category = "TEST"
        elif relative == "uv.lock" or relative.endswith(".lock"):
            category = "LOCKFILE"
        elif relative.startswith("docs/") or relative.endswith(".md"):
            category = "DOCUMENTATION"
        elif relative.startswith("examples/") or relative in (
            ".gitignore",
            ".dockerignore",
            ".python-version",
            "pyproject.toml",
            "aah",
            "LICENSE",
        ):
            category = "CONFIGURATION_OR_TOOLING"
        else:
            category = "UNKNOWN"
        excluded = category in (
            "APPROVAL_OR_EXECUTION_RECORD",
            "GENERATED_ARTIFACT",
            "POSSIBLE_SECRET",
            "UNKNOWN",
        )
        if excluded:
            entries.append(
                {
                    "path": relative,
                    "category": category,
                    "decision": "EXCLUDE_OR_REVIEW",
                    "sha256": None,
                }
            )
            continue  # Never read credentials merely to classify them.
        raw = _read(root.absolute(), relative)
        try:
            reject_packaging_content(relative, raw)
            scan = "NO_KNOWN_PATTERN_DETECTED"
        except ValueError:
            scan = "REQUIRES_CONTENT_REVIEW"
        entries.append(
            {
                "path": relative,
                "category": category,
                "decision": "REVIEW_REQUIRED"
                if scan == "REQUIRES_CONTENT_REVIEW"
                else "INCLUDE_CANDIDATE",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "credential_scan": scan,
            }
        )
    return {
        "entries": entries,
        "counts": dict(Counter(e["category"] for e in entries)),
        "auto_stage": False,
        "credential_scan_limit": "Static patterns cannot prove absence of secrets; findings are not automatically exempted.",
    }


def assess_namespace_probe(host_namespaces: dict, probe: dict) -> dict:
    """Compare an approved fixture's observations; never issue Runtime capability grants."""

    def equal(key, expected):
        if key not in probe or probe[key] is None:
            return "UNKNOWN"
        return "PASS" if probe[key] == expected else "FAIL"

    checks = {
        key: equal(key, value)
        for key, value in {
            "uid": 10001,
            "gid": 10001,
            "pids_max": "16",
            "memory_max": "134217728",
            "cpu_max": "100000 100000",
            "root_write_errno": 30,
        }.items()
    }
    for ns in ("user", "pid", "net", "mnt", "ipc"):
        before = host_namespaces.get(ns)
        namespaces = probe.get("namespaces")
        after = namespaces.get(ns) if isinstance(namespaces, dict) else None
        checks[ns + "_namespace"] = (
            "UNKNOWN" if not before or not after else "PASS" if before != after else "UNSUPPORTED"
        )
    for key in ("uid_map", "gid_map"):
        try:
            rows = [tuple(map(int, line.split())) for line in probe[key].splitlines()]
            valid = bool(rows) and all(
                len(row) == 3 and row[0] >= 0 and row[1] >= 0 and row[2] > 0 for row in rows
            )
            checks[key] = "PASS" if valid and any(a != b for a, b, _ in rows) else "UNSUPPORTED"
        except (KeyError, AttributeError, TypeError, ValueError):
            checks[key] = "UNKNOWN"
    raw_status = probe.get("status")
    status = (
        dict(line.split(":", 1) for line in raw_status.splitlines() if ":" in line)
        if isinstance(raw_status, str)
        else {}
    )
    for key, value in {
        "NoNewPrivs": "1",
        "Seccomp": "2",
        "CapEff": "0000000000000000",
        "CapBnd": "0000000000000000",
    }.items():
        checks[key] = (
            "UNKNOWN" if key not in status else "PASS" if status[key].strip() == value else "FAIL"
        )
    interfaces = probe.get("interfaces")
    names = (
        [line.split(":")[0].strip() for line in interfaces.splitlines() if ":" in line]
        if isinstance(interfaces, str)
        else None
    )
    checks["network_interfaces"] = (
        "UNKNOWN" if names is None else "PASS" if names == ["lo"] else "FAIL"
    )
    return {
        "status": "OBSERVATION_PASS" if all(v == "PASS" for v in checks.values()) else "BLOCKED",
        "checks": checks,
        "execution_authority": False,
        "scope": "Fixture observations only; image/receipt/inspect identity must be verified separately.",
    }
