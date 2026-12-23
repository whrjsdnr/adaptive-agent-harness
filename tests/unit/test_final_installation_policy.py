"""Offline policy and planning fixtures; never install/import an input package."""

import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_environment_provisioning import FakePython
from tests.unit.test_environment_provisioning import environment_case as environment_case

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import (
    DependencyResolution,
    EnvironmentSpecification,
)
from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
)
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.provisioning import EnvironmentBuilder
from adaptive_agent_harness.porting.wheel_policy import (
    authorize_packaging_content,
    credential_matches,
    credential_scanner_hash,
    environment_policy_hash,
)


def digest(body):
    return hashlib.sha256(body).hexdigest()


@pytest.fixture
def credential_case():
    # Deliberately fake credential shape inside a rendering fixture string.
    body = ("html_class = 'sk-" + "f" * 28 + "'\n").encode()
    review = CredentialContentReview(
        distribution="fixture-package",
        version="1.0",
        wheel_sha256="a" * 64,
        member="fixture/render.py",
        member_sha256=digest(body),
        scanner_sha256=credential_scanner_hash(),
        matches=credential_matches(body),
        classification="FALSE_POSITIVE",
        rationale="Inert rendering fixture, not a real credential",
        evidence_reference="fixture:static-review",
    )
    approval = CredentialContentApproval(
        approved_by="fixture operator",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        decision="APPROVE",
        review_sha256=content_hash(review.model_dump(mode="json")),
        environment_sha256="b" * 64,
        risk_acknowledgement="Only exact fixture bytes in one environment",
    )
    return body, review, approval


def authorize(case, **updates):
    body, review, approval = case
    fields = dict(
        path=review.member,
        body=body,
        name=review.distribution,
        version=review.version,
        wheel_sha256=review.wheel_sha256,
        runtime_sha256="b" * 64,
        reviews=(review,),
        approvals=(approval,),
    )
    fields.update(updates)
    return authorize_packaging_content(**fields)


def test_exact_review_and_explicit_approval_required(credential_case):
    authorize(credential_case)
    with pytest.raises(ValueError):
        authorize(credential_case, approvals=())
    with pytest.raises(ValueError):
        authorize(credential_case, reviews=())


@pytest.mark.parametrize(
    "field,value",
    [
        ("body", b"html_class = 'sk-" + b"e" * 28 + b"'\n"),
        ("path", "fixture/other.py"),
        ("name", "other"),
        ("version", "2.0"),
        ("wheel_sha256", "c" * 64),
        ("runtime_sha256", "d" * 64),
        ("runtime_sha256", None),
    ],
)
def test_credential_pin_or_environment_change_invalidates(credential_case, field, value):
    with pytest.raises(ValueError):
        authorize(credential_case, **{field: value})


@pytest.mark.parametrize("classification", ["UNKNOWN", "CONFIRMED_SECRET"])
def test_uncertain_or_secret_review_never_grants_exception(credential_case, classification):
    body, review, approval = credential_case
    review = review.model_copy(update={"classification": classification})
    approval = approval.model_copy(
        update={"review_sha256": content_hash(review.model_dump(mode="json"))}
    )
    with pytest.raises(ValueError):
        authorize((body, review, approval))


@pytest.mark.parametrize("change", ["expiry", "reject", "scanner", "span", "duplicate"])
def test_expiry_scanner_or_span_changes_fail_closed(credential_case, change):
    body, review, approval = credential_case
    if change == "expiry":
        approval = approval.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    elif change == "reject":
        approval = approval.model_copy(update={"decision": "REJECT"})
    elif change == "scanner":
        review = review.model_copy(update={"scanner_sha256": "d" * 64})
    elif change == "span":
        review = review.model_copy(
            update={"matches": (review.matches[0].model_copy(update={"line": 999}),)}
        )
    if change == "duplicate":
        with pytest.raises(ValueError):
            authorize(credential_case, approvals=(approval, approval))
        return
    with pytest.raises(ValueError):
        authorize((body, review, approval))
    assert (
        b"html_class"
        not in json.dumps([m.model_dump(mode="json") for m in review.matches]).encode()
    )


def test_empty_policy_fields_preserve_historical_contract_hash(environment_case):
    _, _, spec, _ = environment_case
    raw = spec.model_dump(mode="json")
    assert "credential_reviews" not in raw and "credential_approvals" not in raw
    assert environment_policy_hash(spec) == content_hash(raw)
    assert EnvironmentSpecification.model_validate_json(spec.model_dump_json()) == spec


@pytest.fixture
def install_case(environment_case, tmp_path):
    managed, inputs, spec, _ = environment_case
    original = spec.dependencies.wheels[0]
    with zipfile.ZipFile(inputs / original.filename, "a") as archive:
        archive.writestr(
            "fixture_dependency-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n"
        )
    artifact = inspect_wheel(inputs, original.filename).artifact
    base = tmp_path / "base-python/bin"
    base.mkdir(parents=True)
    (base / "python3.12").write_bytes(Path(spec.interpreter).read_bytes())
    tools = tmp_path / "base-tools"
    tools.mkdir()
    (tools / "uv").write_bytes(Path(spec.installer).read_bytes())
    spec = spec.model_copy(
        update={
            "dependencies": DependencyResolution(wheels=(artifact,)),
            "interpreter": str(base / "python3.12"),
            "installer": str(tools / "uv"),
        }
    )
    interpreter = Path(spec.interpreter)
    prefix = interpreter.parent.parent
    runtime = tmp_path / "runtime.json"
    runtime.write_text(
        json.dumps(
            {
                "base_prefix": str(prefix),
                "python_version_from_pinned_header": "3.12.14",
                "files": {
                    str(interpreter.relative_to(prefix)): {
                        "source": str(interpreter),
                        "sha256": spec.interpreter_sha256,
                        "size_bytes": interpreter.stat().st_size,
                    }
                },
            }
        )
    )
    libraries = tmp_path / "libraries.json"
    libraries.write_text("{}")
    sandbox = BuildSandbox(
        image_id="sha256:" + "1" * 64,
        docker_binary="/fixture/docker",
        docker_sha256="2" * 64,
        python_version="3.12.14",
        cpu_cores=spec.resource_limits.cpu_cores,
        ram_bytes=spec.resource_limits.ram_bytes,
    )
    return managed, inputs, spec, runtime, libraries, sandbox


def plan(case, **updates):
    managed, inputs, spec, runtime, libraries, sandbox = case
    runtime_adapter = FakePython()
    fields = dict(sandbox=sandbox, runtime_manifest=runtime, libraries_manifest=libraries)
    fields.update(updates)
    result = EnvironmentBuilder(managed, python=runtime_adapter).prepare_offline_installation(
        spec, {w.filename: inputs for w in spec.dependencies.wheels}, **fields
    )
    assert not runtime_adapter.calls
    return result


def test_offline_plan_no_execution_default_userns_fail_closed(install_case):
    p = plan(install_case)
    assert p.readiness.state == "BLOCKED" and not p.execute_authorized
    assert "DISTINCT_USER_NAMESPACE_UNAVAILABLE_ON_REVIEWED_DOCKER" in p.readiness.blockers
    assert p.dependency_status == "SATISFIABLE" and p.archive_verified_wheels == 1
    assert not Path(p.candidate_root).exists()
    assert all(
        flag in p.commands[1].argv
        for flag in ["--offline", "--no-index", "--no-build", "--no-deps", "--require-hashes"]
    )
    assert "--hash=sha256:" in p.requirements_lock
    assert not p.inherit_environment and p.max_attempts == 1


def test_shared_userns_plan_stays_blocked_until_install_sandbox_verified(install_case):
    p = plan(install_case, require_distinct_user_namespace=False)
    assert "DISTINCT_USER_NAMESPACE_UNAVAILABLE_ON_REVIEWED_DOCKER" not in p.readiness.blockers
    assert "INSTALLATION_SANDBOX_ADAPTER_NOT_IMPLEMENTED" in p.readiness.blockers
    assert "PERSISTENT_OUTPUT_UID_AND_CLEANUP_NOT_VERIFIED" in p.readiness.blockers


@pytest.mark.parametrize("change", ["command", "lock", "writable_alias", "ready", "runtime"])
def test_invalid_installation_plan_contract_rejected(install_case, change):
    p = plan(install_case)
    raw = p.model_dump(mode="json")
    if change == "command":
        raw["commands"][1]["argv"] = ["sh", "-c", "false"]
    elif change == "lock":
        raw["requirements_lock"] += "unapproved-package\n"
    elif change == "writable_alias":
        raw["mounts"][1]["source"] = str(Path(p.candidate_root) / "output/alias")
    elif change == "ready":
        raw["readiness"]["state"] = "READY"
    else:
        raw["sandbox"]["python_version"] = "3.12.15"
    with pytest.raises(ValidationError):
        type(p).model_validate(raw)


def test_changed_tool_runtime_or_existing_candidate_blocked(install_case):
    p = plan(install_case)
    Path(p.candidate_root).mkdir()
    with pytest.raises(ValueError, match="ALREADY_EXISTS"):
        plan(install_case)
    Path(p.candidate_root).rmdir()
    Path(install_case[2].interpreter).write_bytes(b"changed")
    with pytest.raises(ValueError, match="TOOL_CHANGED"):
        plan(install_case)


def test_small_disk_budget_cannot_be_ready(install_case):
    p = plan(install_case, disk_budget_bytes=1)
    assert "INSTALL_DISK_BUDGET_INSUFFICIENT" in p.readiness.blockers


def test_wheel_inspection_consumes_only_exact_content_exception(tmp_path, credential_case):
    body, review, approval = credential_case
    name = "fixture_package-1.0-py3-none-any.whl"
    with zipfile.ZipFile(tmp_path / name, "w") as archive:
        archive.writestr(review.member, body)
        archive.writestr(
            "fixture_package-1.0.dist-info/METADATA", "Name: fixture-package\nVersion: 1.0\n"
        )
        archive.writestr(
            "fixture_package-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n"
        )
    review = review.model_copy(update={"wheel_sha256": digest((tmp_path / name).read_bytes())})
    approval = approval.model_copy(
        update={"review_sha256": content_hash(review.model_dump(mode="json"))}
    )
    with pytest.raises(ValueError):
        inspect_wheel(tmp_path, name)
    result = inspect_wheel(
        tmp_path,
        name,
        credential_reviews=(review,),
        credential_approvals=(approval,),
        runtime_sha256="b" * 64,
    )
    assert result.artifact.sha256 == review.wheel_sha256
    with pytest.raises(ValueError):
        inspect_wheel(
            tmp_path,
            name,
            credential_reviews=(review,),
            credential_approvals=(approval,),
            runtime_sha256="d" * 64,
        )


@pytest.fixture
def diagnostic_case(tmp_path):
    """Injected report bytes are unit evidence only, never measured startup claims."""
    tmp_path = tmp_path / "diagnostic"
    tmp_path.mkdir()

    def store(name, value):
        p = tmp_path / name
        p.write_text(json.dumps(value))
        return p

    manifest = store("runtime.json", {"files": {}})
    libraries = store("libraries.json", {})
    sandbox = store("sandbox.json", {})
    pth = b"# inert fixture only\n"
    hook = b"# inert module\n"
    wheel = tmp_path / "setuptools.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("distutils-precedence.pth", pth)
        archive.writestr("_distutils_hack/__init__.py", hook)
    inputs = {"distutils-precedence.pth": digest(pth), "_distutils_hack/__init__.py": digest(hook)}
    driver = tmp_path / "driver.py"
    driver.write_text("# inert unit fixture\n")
    expected = store(
        "expected.json",
        {
            "wheel_sha256": digest(wheel.read_bytes()),
            "input_files": inputs,
            "runtime_manifest_sha256": digest(manifest.read_bytes()),
            "libraries_manifest_sha256": digest(libraries.read_bytes()),
            "observer_sha256": digest(driver.read_bytes()),
        },
    )
    review = store(
        "review.json",
        {
            "runtime_sha256": "a" * 64,
            "image_id": "sha256:" + "b" * 64,
            "runtime_manifest": str(manifest),
            "libraries_manifest": str(libraries),
            "build_sandbox_specification": str(sandbox),
            "preflight_artifact_hashes": {
                str(p): digest(p.read_bytes()) for p in [manifest, libraries, sandbox]
            },
            "driver_inputs": {
                name: {
                    "source": str(p),
                    "sha256": digest(p.read_bytes()),
                    "size_bytes": p.stat().st_size,
                }
                for name, p in [("observer.py", driver), ("expected.json", expected)]
            },
            "wheel": {
                "source": str(wheel),
                "sha256": digest(wheel.read_bytes()),
                "size_bytes": wheel.stat().st_size,
            },
            "input_files": inputs,
            "policy": {"require_distinct_user_namespace": False},
        },
    )
    probes = {
        k: True
        for k in [
            "python31214",
            "all_runtime_file_hashes",
            "all_system_library_hashes",
            "loaded_files_pinned",
            "readonly_mounts",
            "nonroot",
            "pids16",
            "ram512MiB",
            "cpu1",
            "no_caps",
            "nnp",
            "seccomp",
            "pid_distinct",
            "net_distinct",
            "mnt_distinct",
            "ipc_distinct",
        ]
    }
    report = store(
        "report.json",
        {
            "passed": True,
            "isolation_verified": True,
            "probe": probes,
            "python": "3.12.14",
            "meta_path_added": ["_distutils_hack.DistutilsMetaFinder"],
            "meta_path_removed": [],
            "hook_module_path": "/input/_distutils_hack/__init__.py",
            "user_namespace": "UNSUPPORTED_SHARED_WITH_HOST",
            "audit_counts": dict(
                filesystem_write_attempts=0,
                process_attempts=0,
                network_attempts=0,
                audit_overflow=False,
            ),
        },
    )
    receipt = store(
        "receipt.json",
        {
            "approved_review_sha256": digest(review.read_bytes()),
            "status": "PASS_LIMITED_EXPLICIT_PTH_DIAGNOSTIC",
            "runtime_sha256": "a" * 64,
            "image_requested": "sha256:" + "b" * 64,
            "cleanup_verified": True,
            "private_staging_removed": True,
            "all_original_hashes_unchanged": True,
            "budgets_met": True,
            "hook_completed": True,
            "isolation_verified": True,
            "container_exit_state": {"Running": False, "ExitCode": 0, "OOMKilled": False},
        },
    )
    return review, receipt, report


def test_diagnostic_link_preserves_scope_and_denies_tampered_receipt(diagnostic_case):
    from adaptive_agent_harness.porting.wheel_policy import bind_startup_diagnostic

    review, receipt, report = diagnostic_case
    pins = dict(
        review_sha256=digest(review.read_bytes()),
        receipt_sha256=digest(receipt.read_bytes()),
        report_sha256=digest(report.read_bytes()),
    )
    result = bind_startup_diagnostic(review, receipt, report, **pins)
    assert (
        result.scope == "ONE_EXPLICIT_SITE_ADDSITEDIR_ONLY" and not result.installation_authorized
    )
    assert result.user_namespace == "SHARED"
    receipt.write_text(receipt.read_text() + " ")
    with pytest.raises(ValueError, match="EVIDENCE_HASH"):
        bind_startup_diagnostic(review, receipt, report, **pins)


def test_docker_diagnostic_does_not_upgrade_native_scope(install_case, diagnostic_case):
    from adaptive_agent_harness.porting.wheel_policy import bind_startup_diagnostic

    r, c, o = diagnostic_case
    binding = bind_startup_diagnostic(
        r,
        c,
        o,
        review_sha256=digest(r.read_bytes()),
        receipt_sha256=digest(c.read_bytes()),
        report_sha256=digest(o.read_bytes()),
    )
    p = plan(install_case, require_distinct_user_namespace=False, startup_diagnostic=binding)
    assert "STARTUP_DIAGNOSTIC_CONTEXT_MISMATCH" in p.readiness.blockers


def test_credential_exception_does_not_relax_global_scan_or_pth_policy(tmp_path, credential_case):
    from adaptive_agent_harness.contracts.harness import reject_packaging_content

    body, review, approval = credential_case
    authorize(credential_case)
    with pytest.raises(ValueError):
        reject_packaging_content(review.member, body)
    name = "fixture_package-1.0-py3-none-any.whl"
    member = "fixture.pth"
    with zipfile.ZipFile(tmp_path / name, "w") as archive:
        archive.writestr(member, body)
        archive.writestr(
            "fixture_package-1.0.dist-info/METADATA", "Name: fixture-package\nVersion: 1.0\n"
        )
        archive.writestr(
            "fixture_package-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n"
        )
    review = review.model_copy(
        update={"member": member, "wheel_sha256": digest((tmp_path / name).read_bytes())}
    )
    approval = approval.model_copy(
        update={"review_sha256": content_hash(review.model_dump(mode="json"))}
    )
    with pytest.raises(ValueError, match="STARTUP_HOOK"):
        inspect_wheel(
            tmp_path,
            name,
            credential_reviews=(review,),
            credential_approvals=(approval,),
            runtime_sha256="b" * 64,
        )


def test_credential_rule_ids_preserve_legacy_zero_based_indices():
    assert credential_matches(b"-----BEGIN PRIVATE KEY-----")[0].rule_id == "credential-pattern-0"
    assert credential_matches(b'password="' + b"z" * 20 + b'"')[0].rule_id == "credential-pattern-6"
