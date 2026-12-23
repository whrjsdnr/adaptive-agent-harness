"""Handcrafted archives and injected facts only; no backend/build/Agent is executed."""

import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import EvidenceKind, ExecutionMode, ResourceLimits, known
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DependencyResolution,
    EnvironmentSpecification,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.wheel_build import (
    SourceBuildApproval,
    SourceBuildBudget,
    SourceBuildRequest,
    SourceSnapshot,
)
from adaptive_agent_harness.contracts.wheel_policy import (
    DistributionSourceApproval,
    PthExceptionApproval,
    PthStartupValidation,
)
from adaptive_agent_harness.porting.dependencies import (
    EnvironmentDependencyResolver,
    audit_wheel,
    inspect_wheel,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder, installation_readiness
from adaptive_agent_harness.porting.wheel_policy import (
    analyze_pth,
    analyze_wheel_pth,
    validate_distribution_request,
)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def archive(
    root, name="demo", version="1.0", *, payload=None, extra=None, requires=(), tag="py3-none-any"
):
    filename = name.replace("-", "_") + "-" + version + "-" + tag + ".whl"
    dist = name.replace("-", "_") + "-" + version + ".dist-info/"
    metadata = (
        "Metadata-Version: 2.1\nName: "
        + name
        + "\nVersion: "
        + version
        + "\nRequires-Python: >=3.12\n"
        + "".join("Requires-Dist: " + r + "\n" for r in requires)
    ).encode()
    with zipfile.ZipFile(root / filename, "w") as z:
        for path, body in (payload or {}).items():
            z.writestr(path, body)
        z.writestr(dist + "METADATA", metadata)
        z.writestr(dist + "WHEEL", "Wheel-Version: 1.0\nTag: " + tag + "\n")
        for path, body in (extra or {}).items():
            z.writestr(path, body)
    return WheelArtifact(
        name=name,
        version=version,
        filename=filename,
        size_bytes=(root / filename).stat().st_size,
        sha256=sha((root / filename).read_bytes()),
        metadata_sha256=sha(metadata),
        origin="LOCAL",
    )


@pytest.fixture
def build_case(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "src/demo").mkdir(parents=True)
    (source / "src/demo/__init__.py").write_text(
        'raise RuntimeError("Never execute fixture source")\n'
    )
    (source / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="1.0"\nrequires-python=">=3.12"\n[build-system]\nrequires=["uv_build>=0.12.8,<0.13"]\nbuild-backend="uv_build"\n'
    )
    backend_dir = tmp_path / "backend"
    backend_dir.mkdir()
    backend = archive(
        backend_dir,
        "uv-build",
        "0.12.8",
        payload={"uv_build/__init__.py": b'raise RuntimeError("Never execute backend")'},
    )
    python = tmp_path / "python"
    python.write_bytes(b"not executable Python")
    uv = tmp_path / "uv"
    uv.write_bytes(b"not executable uv")
    output = tmp_path / "managed"
    output.mkdir(mode=0o700)
    files = {
        p.relative_to(source).as_posix(): sha(p.read_bytes())
        for p in source.rglob("*")
        if p.is_file()
    }
    request = SourceBuildRequest(
        source=SourceSnapshot(
            name="demo",
            version="1.0",
            root=str(source),
            files=files,
            inventory_sha256=content_hash(files),
        ),
        backend=backend,
        backend_root=str(backend_dir),
        interpreter=str(python),
        interpreter_sha256=sha(python.read_bytes()),
        installer=str(uv),
        installer_sha256=sha(uv.read_bytes()),
        output_root=str(output),
        target=CompatibilityTarget(python_version="3.12.14", compatible_tags=("py3-none-any",)),
    )
    return request


def approved(plan):
    return SourceBuildApproval(
        approved_by="offline fixture operator",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )


def result_archive(plan, *, payload=None, extra=None, requires=(), tag="py3-none-any"):
    root = Path(plan.request.output_root) / str(uuid4())
    root.mkdir()
    if payload is None:
        payload = {
            n: (Path(plan.request.source.root) / "src" / n).read_bytes()
            for n in plan.expected_payload
        }
    return root, archive(root, payload=payload, extra=extra, requires=requires, tag=tag)


def test_plan_only_exact_backend_commands_and_original_unchanged(build_case):
    before = {n: (Path(build_case.source.root) / n).read_bytes() for n in build_case.source.files}
    plan = PortingManager().plan_source_wheel(build_case)
    assert (
        not plan.execute_implemented and "BUILD_EXECUTION_ADAPTER_NOT_IMPLEMENTED" in plan.blockers
    )
    assert len(plan.commands) == 3 and "--offline" in plan.commands[1].argv
    assert (
        "--require-hashes" in plan.commands[1].argv
        and plan.environment["UV_PYTHON_DOWNLOADS"] == "never"
    )
    assert plan.permission == "UNPRIVILEGED_BUILD_ONLY"
    assert not list(Path(build_case.output_root).iterdir())
    assert before == {
        n: (Path(build_case.source.root) / n).read_bytes() for n in build_case.source.files
    }
    SourceWheelBuilder().validate_approval(plan, approved(plan))


@pytest.mark.parametrize("attack", ["changed", "added", "symlink", "inventory"])
def test_source_changes_fail_closed(build_case, attack):
    p = Path(build_case.source.root)
    if attack == "changed":
        (p / "src/demo/__init__.py").write_text("changed")
    elif attack == "added":
        (p / "extra.py").write_text("new")
    elif attack == "symlink":
        (p / "src/link.py").symlink_to(p / "pyproject.toml")
    else:
        build_case = build_case.model_copy(
            update={"source": build_case.source.model_copy(update={"inventory_sha256": "a" * 64})}
        )
    with pytest.raises(ValueError):
        SourceWheelBuilder().plan(build_case)


@pytest.mark.parametrize(
    "budget", [{"timeout_seconds": 601}, {"output_bytes": 2**31}, {"max_processes": 65}]
)
def test_unbounded_build_budget_rejected(budget):
    with pytest.raises(ValidationError):
        SourceBuildBudget(**budget)


def test_source_size_budget_and_approval_expiry_and_elapsed(build_case):
    with pytest.raises(ValueError):
        SourceWheelBuilder().plan(
            build_case.model_copy(update={"budget": SourceBuildBudget(max_source_bytes=10)})
        )
    plan = SourceWheelBuilder().plan(build_case)
    with pytest.raises(ValueError, match="EXPIRED"):
        SourceWheelBuilder().validate_approval(
            plan,
            approved(plan).model_copy(
                update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
            ),
        )
    with pytest.raises(ValueError, match="BUDGET"):
        SourceWheelBuilder().validate_approval(plan, approved(plan), elapsed_seconds=1000)
    altered = plan.model_copy(
        update={"commands": (plan.commands[0].model_copy(update={"argv": ("sh", "-c", "bad")}),)}
    )
    with pytest.raises(ValueError, match="TAMPERED"):
        SourceWheelBuilder().validate_approval(altered, approved(altered))


def test_handcrafted_artifact_verification_is_not_build_execution(build_case):
    plan = SourceWheelBuilder().plan(build_case)
    root, w = result_archive(plan)
    result = SourceWheelBuilder().verify_result(
        plan, approved(plan), root, w.filename, elapsed_seconds=1
    )
    assert result.state == "VERIFIED_ARTIFACT" and result.original_integrity_verified
    assert not result.agent_execution_verified and result.artifact.sha256 == w.sha256
    assert json.loads(result.model_dump_json())["state"] == "VERIFIED_ARTIFACT"


@pytest.mark.parametrize(
    "attack", ["extra", "missing", "modified", "distinfo_code", "entrypoint", "metadata", "tag"]
)
def test_generated_wheel_cannot_add_or_change_code(build_case, attack):
    plan = SourceWheelBuilder().plan(build_case)
    kwargs = {}
    if attack == "extra":
        kwargs["extra"] = {"demo/injected.py": b"bad"}
    elif attack == "missing":
        kwargs["payload"] = {"demo/other.py": b"bad"}
    elif attack == "modified":
        kwargs["payload"] = {"demo/__init__.py": b"changed"}
    elif attack == "distinfo_code":
        kwargs["extra"] = {"demo-1.0.dist-info/hook.py": b"bad"}
    elif attack == "entrypoint":
        kwargs["extra"] = {
            "demo-1.0.dist-info/entry_points.txt": b"[console_scripts]\ninjected=demo:main\n"
        }
    elif attack == "metadata":
        kwargs["requires"] = ("unreviewed>=1",)
    else:
        kwargs["tag"] = "cp311-cp311-linux_x86_64"
    root, w = result_archive(plan, **kwargs)
    with pytest.raises(ValueError):
        SourceWheelBuilder().verify_result(
            plan, approved(plan), root, w.filename, elapsed_seconds=1
        )
    SourceWheelBuilder().verify_source(build_case)


def test_failure_receipt_and_changed_original_are_explicit(build_case):
    builder = SourceWheelBuilder()
    plan = builder.plan(build_case)
    root = Path(build_case.output_root)
    r = builder.record_failure(plan, root, "BUILD_TIMEOUT")
    assert r.state == "FAILED"
    (Path(build_case.source.root) / "src/demo/__init__.py").write_text("external change")
    r = builder.record_failure(plan, root, "BUILD_INTERRUPTED")
    assert r.state == "UNKNOWN" and not r.original_integrity_verified
    assert len(list(root.glob("failed-build-*.json"))) == 2


@pytest.mark.parametrize(
    "body,code,unsafe",
    [
        (b'import os; os.environ.get("NAME")\n', True, False),
        (b"../outside\n", False, True),
        (b"subdir\n", False, False),
        (b"# comment\n", False, False),
    ],
)
def test_pth_static_classification_does_not_execute(body, code, unsafe):
    result = analyze_pth("example.pth", body)
    assert result.contains_code == code and result.unsafe_paths == unsafe
    assert "contents" not in result.model_dump()


def pth_case(tmp_path):
    w = archive(tmp_path, extra={"demo.pth": b'import os; raise RuntimeError("Do not execute")\n'})
    analysis = analyze_wheel_pth(tmp_path, w)[0]
    a = PthExceptionApproval(
        approved_by="fixture operator",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        decision="APPROVE",
        distribution="demo",
        version="1.0",
        wheel_sha256=w.sha256,
        path=analysis.path,
        pth_sha256=analysis.sha256,
        analysis_sha256=content_hash(analysis.model_dump(mode="json")),
        runtime_sha256="b" * 64,
        allowed_effects=("fixture classified startup effect",),
        risks=("executes at interpreter startup",),
    )
    v = PthStartupValidation(
        approval_id=a.approval_id,
        wheel_sha256=w.sha256,
        pth_sha256=analysis.sha256,
        runtime_sha256="b" * 64,
        run_id=uuid4(),
        report_sha256="c" * 64,
        evidence_reference="unit fixture injected observer; NOT actual startup validation",
        status="PASS",
    )
    return w, a, v


@pytest.mark.parametrize(
    "mode",
    [
        "absent",
        "rejected",
        "expired",
        "wrong_hash",
        "wrong_runtime",
        "no_startup",
        "failed_startup",
        "unverified_startup",
        "wrong_analysis",
    ],
)
def test_pth_requires_exact_approval_and_separate_observer(tmp_path, mode):
    w, a, v = pth_case(tmp_path)
    if mode == "rejected":
        a = a.model_copy(update={"decision": "REJECT"})
    if mode == "expired":
        a = a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    if mode == "wrong_hash":
        a = a.model_copy(update={"wheel_sha256": "f" * 64})
    if mode == "failed_startup":
        v = v.model_copy(update={"status": "FAIL"})
    if mode == "unverified_startup":
        v = v.model_copy(update={"evidence": "DECLARED"})
    if mode == "wrong_analysis":
        a = a.model_copy(update={"analysis_sha256": "f" * 64})
    with pytest.raises(ValueError):
        inspect_wheel(
            tmp_path,
            w.filename,
            expected=w,
            pth_approvals=() if mode == "absent" else (a,),
            startup_validations=() if mode == "no_startup" else (v,),
            runtime_sha256="d" * 64 if mode == "wrong_runtime" else "b" * 64,
        )


def test_exact_pth_exception_does_not_whitelist_other_archives(tmp_path):
    w, a, v = pth_case(tmp_path)
    assert (
        inspect_wheel(
            tmp_path,
            w.filename,
            expected=w,
            pth_approvals=(a,),
            startup_validations=(v,),
            runtime_sha256="b" * 64,
        ).artifact
        == w
    )
    # Same name/version, changed contents and archive digest require a new approval.
    other = archive(tmp_path, extra={"demo.pth": b'import os; print("different")\n'})
    with pytest.raises(ValueError):
        inspect_wheel(
            tmp_path,
            other.filename,
            expected=other,
            pth_approvals=(a,),
            startup_validations=(v,),
            runtime_sha256="b" * 64,
        )


def test_vendored_metadata_allowed_but_second_top_level_denied(tmp_path):
    w = archive(
        tmp_path, extra={"demo/_vendor/other-1.dist-info/METADATA": b"Name: other\nVersion: 1\n"}
    )
    assert inspect_wheel(tmp_path, w.filename, expected=w).artifact == w
    w = archive(tmp_path, extra={"other-1.dist-info/METADATA": b"Name: other\nVersion: 1\n"})
    with pytest.raises(ValueError, match="METADATA_REQUIRED"):
        inspect_wheel(tmp_path, w.filename, expected=w)


def source_approval(w, url):
    return DistributionSourceApproval(
        approved_by="fixture operator",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        url=url,
        filename=w.filename,
        size_bytes=w.size_bytes,
        sha256=w.sha256,
        metadata_sha256=w.metadata_sha256,
        tags=tuple(
            map(
                str,
                __import__(
                    "packaging.utils", fromlist=["parse_wheel_filename"]
                ).parse_wheel_filename(w.filename)[3],
            )
        ),
    )


def test_r2_exact_url_local_version_and_original_provenance(tmp_path, agent):
    w = archive(tmp_path, "torch", "2.14.1+cpu")
    url = "https://download-r2.pytorch.org/whl/cpu/" + w.filename.replace("+", "%2B")
    a = source_approval(w, url)
    pinned = WheelArtifact(
        **{**w.model_dump(exclude={"created_at"}), "source_url": url, "source_approval": a}
    )
    assert inspect_wheel(tmp_path, w.filename, expected=pinned).artifact.source_url == url
    lock = (
        '[[package]]\nname="torch"\nversion="2.14.1+cpu"\nwheels=[{url="'
        + url
        + '",hash="sha256:'
        + w.sha256
        + '",size='
        + str(w.size_bytes)
        + "}]"
    ).encode()
    r = EnvironmentDependencyResolver().resolve(
        agent,
        locks=(lock,),
        python_version="3.12.14",
        compatible_tags=("py3-none-any",),
        extra_requirements=("torch==2.14.1+cpu",),
        distribution_sources=(a,),
    )
    assert next(x for x in r.wheels if x.name == "torch").source_url == url
    with pytest.raises(ValueError):
        EnvironmentDependencyResolver().resolve(
            agent,
            locks=(lock,),
            python_version="3.12.14",
            compatible_tags=("py3-none-any",),
            extra_requirements=("torch==2.14.1+cpu",),
        )
    for request in (url + "?extra=1", url.replace("download-r2", "other")):
        with pytest.raises(ValueError):
            validate_distribution_request(pinned, request)
    with pytest.raises(ValueError):
        validate_distribution_request(pinned, url, redirects=1)


@pytest.mark.parametrize(
    "field,value",
    [
        ("size_bytes", 1),
        ("sha256", "f" * 64),
        ("metadata_sha256", "f" * 64),
        ("source_url", "https://files.pythonhosted.org/other.whl"),
    ],
)
def test_source_exception_does_not_allow_hash_size_or_url_changes(tmp_path, field, value):
    w = archive(tmp_path)
    url = "https://download-r2.pytorch.org/whl/cpu/" + w.filename
    a = source_approval(w, url)
    data = {**w.model_dump(), "source_url": url, "source_approval": a, field: value}
    with pytest.raises(ValueError):
        WheelArtifact.model_validate(data)


def test_wheel_internal_tags_and_raw_metadata_are_checked(tmp_path):
    w = archive(tmp_path)
    for field in ("metadata_sha256", "sha256", "size_bytes"):
        bad = w.model_copy(update={field: 1 if field == "size_bytes" else "f" * 64})
        with pytest.raises(ValueError):
            inspect_wheel(tmp_path, w.filename, expected=bad)
    with zipfile.ZipFile(tmp_path / w.filename, "r") as z:
        files = {n: z.read(n) for n in z.namelist()}
    files["demo-1.0.dist-info/WHEEL"] = b"Wheel-Version: 1.0\nTag: cp311-cp311-linux_x86_64\n"
    with zipfile.ZipFile(tmp_path / w.filename, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    with pytest.raises(ValueError, match="TAG_MISMATCH"):
        inspect_wheel(tmp_path, w.filename)


def readiness_case(request, w):
    from adaptive_agent_harness.analyzer import AgentAnalyzer

    spec = EnvironmentSpecification(
        agent_id=uuid4(),
        agent_source_sha256=AgentAnalyzer().analyze(request.source.root).source.content_sha256,
        source_root=request.source.root,
        target_sha256="b" * 64,
        backend=ExecutionMode.PYTHON,
        python_version="3.12.14",
        compatible_tags=("py3-none-any",),
        interpreter=request.interpreter,
        interpreter_sha256=request.interpreter_sha256,
        installer=request.installer,
        installer_sha256=request.installer_sha256,
        dependencies=DependencyResolution(wheels=(w,)),
        resource_limits=ResourceLimits(cpu_cores=1.0, ram_bytes=2**28),
    )
    return spec


def test_readiness_unknown_blocked_and_verified_static_ready(build_case):
    root = Path(build_case.output_root)
    w = archive(root)
    spec = readiness_case(build_case, w)
    kw = {"required_versions": {"demo": "1.0"}, "managed_root": root, "source_plans": ()}
    r = installation_readiness(spec, {w.filename: root}, **kw)
    assert r.state == "UNKNOWN" and "NATIVE_ABI_COMPATIBILITY_NOT_VERIFIED" in r.unknowns
    measured = known(True, "injected unit ABI observation", EvidenceKind.MEASURED)
    r = installation_readiness(spec, {w.filename: root}, native_compatibility=measured, **kw)
    assert r.state == "READY" and not r.installed
    assert installation_readiness(spec, {}, native_compatibility=measured, **kw).state == "BLOCKED"
    plan = SourceWheelBuilder().plan(build_case)
    kw["source_plans"] = (plan,)
    assert (
        installation_readiness(spec, {w.filename: root}, native_compatibility=measured, **kw).state
        == "BLOCKED"
    )
    kw["source_plans"] = None
    assert (
        installation_readiness(spec, {w.filename: root}, native_compatibility=measured, **kw).state
        == "UNKNOWN"
    )


def test_readiness_rechecks_actual_dependencies_and_pth_denial(build_case):
    root = Path(build_case.output_root)
    w = archive(root, requires=("missing>=1",))
    spec = readiness_case(build_case, w)
    r = installation_readiness(
        spec,
        {w.filename: root},
        required_versions={"demo": "1.0"},
        source_plans=(),
        managed_root=root,
    )
    assert r.state == "BLOCKED" and any("UNSATISFIED" in x for x in r.blockers)
    w = archive(root, extra={"hook.pth": b"import os\n"})
    spec = readiness_case(build_case, w)
    assert (
        installation_readiness(
            spec,
            {w.filename: root},
            required_versions={"demo": "1.0"},
            source_plans=(),
            managed_root=root,
        ).state
        == "BLOCKED"
    )


def test_backend_hash_and_plan_payload_are_not_caller_overrides(build_case):
    backend = build_case.backend.model_copy(update={"sha256": "f" * 64})
    with pytest.raises(ValueError):
        SourceWheelBuilder().plan(build_case.model_copy(update={"backend": backend}))
    plan = SourceWheelBuilder().plan(build_case)
    raw = plan.model_dump(mode="json")
    raw["expected_payload"]["injected.py"] = "a" * 64
    from adaptive_agent_harness.contracts.wheel_build import SourceBuildPlan

    with pytest.raises(ValueError):
        SourceBuildPlan.model_validate(raw)


def test_replaced_source_root_and_managed_root_symlink_are_rejected(build_case, tmp_path):
    source = Path(build_case.source.root)
    saved = tmp_path / "saved-source"
    source.rename(saved)
    source.symlink_to(saved, target_is_directory=True)
    with pytest.raises(ValueError):
        SourceWheelBuilder().plan(build_case)
    source.unlink()
    saved.rename(source)
    alias = tmp_path / "managed-alias"
    alias.symlink_to(build_case.output_root, target_is_directory=True)
    with pytest.raises(ValueError):
        SourceWheelBuilder().plan(build_case.model_copy(update={"output_root": str(alias)}))


def test_failure_receipt_io_failure_does_not_touch_source(build_case, monkeypatch):
    plan = SourceWheelBuilder().plan(build_case)
    before = {n: (Path(build_case.source.root) / n).read_bytes() for n in build_case.source.files}

    def fail(*args, **kwargs):
        raise OSError("injected receipt write failure")

    monkeypatch.setattr("adaptive_agent_harness.porting.wheel_build.exclusive_json", fail)
    with pytest.raises(OSError):
        SourceWheelBuilder().record_failure(plan, Path(build_case.output_root), "BUILD_FAILED")
    assert before == {
        n: (Path(build_case.source.root) / n).read_bytes() for n in build_case.source.files
    }


def test_readiness_revalidates_source_bound_artifact(build_case):
    plan = SourceWheelBuilder().plan(build_case)
    root, w = result_archive(plan)
    result = SourceWheelBuilder().verify_result(
        plan, approved(plan), root, w.filename, elapsed_seconds=1
    )
    spec = readiness_case(build_case, result.artifact)
    opts = {
        "required_versions": {"demo": "1.0"},
        "source_plans": (plan,),
        "source_results": (result,),
        "managed_root": Path(build_case.output_root),
        "native_compatibility": known(True, "unit observed ABI", EvidenceKind.MEASURED),
    }
    assert installation_readiness(spec, {w.filename: root}, **opts).state == "READY"
    (Path(build_case.source.root) / "src/demo/__init__.py").write_text("external change")
    assert installation_readiness(spec, {w.filename: root}, **opts).state == "BLOCKED"


def test_source_url_policy_rejects_unapproved_hosts_tags_and_expiry(tmp_path):
    w = archive(tmp_path)
    url = "https://download-r2.pytorch.org/whl/cpu/" + w.filename
    a = source_approval(w, url)
    for patch in (
        {"url": url.replace("https:", "http:")},
        {"url": url.replace("download-r2.pytorch.org", "example.com")},
        {"tags": ("cp311-cp311-linux_x86_64",)},
    ):
        with pytest.raises(ValueError):
            DistributionSourceApproval.model_validate({**a.model_dump(), **patch})
    a = a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    pinned = WheelArtifact(**{**w.model_dump(), "source_url": url, "source_approval": a})
    with pytest.raises(ValueError, match="EXPIRED"):
        validate_distribution_request(pinned, url)


def test_installer_cannot_change_verified_archive_before_attestation(build_case):
    from adaptive_agent_harness.porting.provisioning import EnvironmentBuilder

    root = Path(build_case.output_root)
    inputs = root / "inputs"
    inputs.mkdir()
    w = archive(inputs)
    spec = readiness_case(build_case, w)
    from adaptive_agent_harness.contracts.environment import ProvisionApproval, ProvisionOperation
    from adaptive_agent_harness.contracts.optimization import ExperimentBudget

    approval = ProvisionApproval(
        approved_by="unit fixture",
        specification_sha256=content_hash(spec.model_dump(mode="json")),
        operations=(ProvisionOperation.CREATE, ProvisionOperation.INSTALL),
        budget=ExperimentBudget(max_runs=1, max_total_seconds=10),
    )
    managed = root / "environments"
    managed.mkdir(mode=0o700)

    class TamperingAdapter:
        def create(self, uv, interpreter, environment, **kwargs):
            environment.mkdir()
            (environment / "pyvenv.cfg").write_text("include-system-site-packages = false\n")

        def install(self, uv, environment, requirements, wheelhouse, **kwargs):
            p = next(wheelhouse.iterdir())
            p.chmod(0o600)
            p.write_bytes(b"tampered fixture archive")

        def attest(self, *args, **kwargs):
            pytest.fail("must reject tampering before starting Python")

    result = EnvironmentBuilder(managed, python=TamperingAdapter()).build_python(
        spec, approval, wheel_root=inputs, install=True
    )
    assert result.state == "FAILED" and result.error_code == "WHEEL_CHANGED_DURING_INSTALL"
    assert sha((inputs / w.filename).read_bytes()) == w.sha256


def test_metadata_audit_never_authorizes_startup_or_installation(build_case):
    from adaptive_agent_harness.porting.provisioning import EnvironmentBuilder

    root = Path(build_case.output_root)
    inputs = root / "inputs"
    inputs.mkdir()
    wheel = archive(inputs, extra={"demo.pth": b'import os; raise RuntimeError("Never run")\n'})
    result = audit_wheel(inputs, wheel.filename, expected=wheel)
    assert result.distribution.artifact == wheel
    assert result.distribution.requires_python == ">=3.12"
    assert not result.installation_authorized
    assert len(result.startup_hooks) == 1 and result.startup_hooks[0].contains_code
    assert result.startup_hooks[0].executable_lines == (1,)
    with pytest.raises(ValueError, match="STARTUP_HOOK"):
        inspect_wheel(inputs, wheel.filename, expected=wheel)
    spec = readiness_case(build_case, result.distribution.artifact)
    state = installation_readiness(
        spec,
        {wheel.filename: inputs},
        required_versions={"demo": "1.0"},
        source_plans=(),
        managed_root=root,
    )
    assert state.state == "BLOCKED"
    assert "WHEEL_OR_STARTUP_POLICY_REJECTED:demo" in state.blockers
    managed = root / "new-managed"
    managed.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="STARTUP_HOOK"):
        EnvironmentBuilder(managed)._copy_wheels(spec, inputs, managed / "wheels")
    assert sha((inputs / wheel.filename).read_bytes()) == wheel.sha256


@pytest.mark.parametrize("field", ["sha256", "metadata_sha256", "size_bytes"])
def test_metadata_audit_keeps_exact_integrity_checks(tmp_path, field):
    wheel = archive(tmp_path, extra={"demo.pth": b"import os\n"})
    wrong = wheel.model_copy(
        update={field: wheel.size_bytes + 1 if field == "size_bytes" else "a" * 64}
    )
    with pytest.raises(ValueError, match="MISMATCH"):
        audit_wheel(tmp_path, wheel.filename, expected=wrong)


def test_metadata_audit_does_not_ignore_tag_or_archive_path_safety(tmp_path):
    wheel = archive(tmp_path, extra={"../escape.py": b"raise RuntimeError('Never run')\n"})
    with pytest.raises(ValueError):
        audit_wheel(tmp_path, wheel.filename, expected=wheel)

    wheel = archive(tmp_path)
    with zipfile.ZipFile(tmp_path / wheel.filename, "a") as z:
        z.writestr("other-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
    wheel = wheel.model_copy(
        update={
            "sha256": sha((tmp_path / wheel.filename).read_bytes()),
            "size_bytes": (tmp_path / wheel.filename).stat().st_size,
        }
    )
    with pytest.raises(ValueError, match="TAG_METADATA_REQUIRED"):
        audit_wheel(tmp_path, wheel.filename, expected=wheel)


def test_metadata_audit_reports_content_rejection_without_disclosing_or_allowing_it(tmp_path):
    body = ('API_KEY="' + "".join(["a"] * 32) + '"').encode()
    wheel = archive(tmp_path, payload={"demo/config.py": body})
    result = audit_wheel(tmp_path, wheel.filename, expected=wheel)
    assert result.policy_findings == ("CONTENT_POLICY_REJECTED:demo/config.py",)
    assert not result.installation_authorized
    assert body.decode() not in repr(result.policy_findings)
    with pytest.raises(ValueError, match="credential"):
        inspect_wheel(tmp_path, wheel.filename, expected=wheel)
