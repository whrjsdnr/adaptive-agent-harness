"""Handcrafted PEP 517 archives only: no Docker, backend import, installation or build."""

import base64
import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from tests.fixtures.secure_build_case import fixture_plan
from tests.unit.test_secure_build import approval

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.wheel_build import SourceBuildRequest, SourceSnapshot
from adaptive_agent_harness.porting.build_backends import (
    HATCHLING_VERSIONS,
    verified_members,
)
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder
from adaptive_agent_harness.runtime.build_sandbox import DRIVER, PEP517_ARGV


def archive(root, name, version, payload, requires=(), scripts=None, broken_record=False):
    prefix = name.replace("-", "_") + "-" + version + ".dist-info/"
    body = dict(payload)
    body[prefix + "METADATA"] = (
        "Metadata-Version: 2.1\nName: "
        + name
        + "\nVersion: "
        + version
        + "\nRequires-Python: >=3.12\n"
        + "".join("Requires-Dist: " + x + "\n" for x in requires)
    ).encode()
    body[prefix + "WHEEL"] = b"Wheel-Version: 1.0\nTag: py3-none-any\n"
    if scripts:
        body[prefix + "entry_points.txt"] = scripts.encode()
    stream = io.StringIO()
    writer = csv.writer(stream)
    for n, raw in body.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
        writer.writerow((n, "sha256=" + digest, len(raw)))
    writer.writerow((prefix + "RECORD", "", ""))
    body[prefix + "RECORD"] = stream.getvalue().encode()
    if broken_record:
        body[prefix + "RECORD"] = b""
    filename = name.replace("-", "_") + "-" + version + "-py3-none-any.whl"
    with zipfile.ZipFile(root / filename, "w") as z:
        for n, raw in body.items():
            z.writestr(n, raw)
    return inspect_wheel(root, filename).artifact


@pytest.fixture
def hatch(tmp_path):
    old = fixture_plan(tmp_path)
    req = old.build.request
    root = Path(req.source.root)
    deps = []
    for n, v in HATCHLING_VERSIONS.items():
        deps.append(
            archive(
                Path(req.backend_root),
                n,
                v,
                {
                    n.replace("-", "_")
                    + "/__init__.py": b'raise RuntimeError("never import fixture")\n'
                },
                requires=tuple(
                    k + "==" + val for k, val in HATCHLING_VERSIONS.items() if k != "hatchling"
                )
                if n == "hatchling"
                else (),
            )
        )
    (root / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="1.0"\nrequires-python=">=3.12"\n[project.scripts]\naah="demo:main"\n[build-system]\nbuild-backend="hatchling.build"\nrequires='
        + json.dumps([k + "==" + v for k, v in HATCHLING_VERSIONS.items()])
        + "\n"
    )
    files = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }
    source = SourceSnapshot(
        name="demo",
        version="1.0",
        root=str(root),
        files=files,
        inventory_sha256=content_hash(files),
    )
    request = req.model_copy(
        update={
            "source": source,
            "backend_identifier": "hatchling.build",
            "backend": deps[0],
            "backend_dependencies": tuple(deps[1:]),
        }
    )
    build = SourceWheelBuilder().plan(request)
    return SecureSourceBuildExecutor().prepare(
        build, old.sandbox.model_copy(update={"python_version": "3.12.14"})
    )


def test_pep517_plan_and_readonly_staging(hatch, tmp_path):
    assert hatch.argv == PEP517_ARGV and hatch.mode == "HATCHLING_PEP517_NO_INSTALL"
    root = tmp_path / "stage"
    root.mkdir(mode=0o700)
    SecureSourceBuildExecutor()._stage(hatch, root)
    assert (root / "backend/hatchling/__init__.py").stat().st_mode & 0o222 == 0
    assert not (root / "backend/uv-build").exists()
    compile(DRIVER, "sandbox-driver", "exec")  # Syntax only; never execute.
    assert "checks['separate_user_namespace']" in DRIVER


@pytest.mark.parametrize(
    "change", ["unknown", "missing", "hash", "version", "source", "hardlink", "runtime"]
)
def test_pinned_inputs_rejected(hatch, tmp_path, change):
    req = hatch.build.request
    if change == "unknown":
        with pytest.raises(ValueError):
            SourceBuildRequest.model_validate(req.model_dump() | {"backend_identifier": "unknown"})
        return
    if change == "missing":
        req = req.model_copy(update={"backend_dependencies": req.backend_dependencies[:-1]})
    if change == "hash":
        req = req.model_copy(
            update={"backend": req.backend.model_copy(update={"sha256": "f" * 64})}
        )
    if change == "version":
        req = req.model_copy(
            update={"backend": req.backend.model_copy(update={"version": "1.28.0"})}
        )
    if change == "source":
        (Path(req.source.root) / "src/demo/__init__.py").write_text("changed")
    if change == "hardlink":
        (tmp_path / "alias").hardlink_to(Path(req.source.root) / "src/demo/__init__.py")
    with pytest.raises(ValueError):
        if change == "runtime":
            SecureSourceBuildExecutor().prepare(
                hatch.build, hatch.sandbox.model_copy(update={"python_version": "3.12.15"})
            )
        else:
            SourceWheelBuilder().plan(req)


def product(hatch, root, *, extra=False, broken_record=False, wrong_entry=False):
    payload = {
        "demo/__init__.py": (
            Path(hatch.build.request.source.root) / "src/demo/__init__.py"
        ).read_bytes()
    }
    if extra:
        payload["fixture.py"] = b"pass\n"
    return archive(
        root,
        "demo",
        "1.0",
        payload,
        scripts="[console_scripts]\naah=" + ("evil:main" if wrong_entry else "demo:main") + "\n",
        broken_record=broken_record,
    )


@pytest.mark.parametrize("case", ["success", "extra", "record", "entry"])
def test_product_structure(hatch, case):
    root = Path(hatch.build.request.output_root)
    w = product(
        hatch,
        root,
        extra=case == "extra",
        broken_record=case == "record",
        wrong_entry=case == "entry",
    )
    if case == "success":
        assert (
            SourceWheelBuilder().verify_artifact(hatch.build, root, w.filename).state
            == "VERIFIED_ARTIFACT"
        )
    else:
        with pytest.raises(ValueError):
            SourceWheelBuilder().verify_artifact(hatch.build, root, w.filename)


def test_record_tampering(hatch):
    req = hatch.build.request
    p = Path(req.backend_root) / req.backend.filename
    with zipfile.ZipFile(p, "a") as z:
        z.writestr("unrecorded.py", b"pass")
    changed = inspect_wheel(p.parent, p.name).artifact
    with pytest.raises(ValueError, match="RECORD"):
        verified_members(p.parent, changed)


def test_explicit_new_patch_target_preserves_exact_runtime_check(hatch):
    request = hatch.build.request.model_copy(
        update={
            "target": hatch.build.request.target.model_copy(update={"python_version": "3.12.15"})
        }
    )
    build = SourceWheelBuilder().plan(request)
    executor = SecureSourceBuildExecutor()
    with pytest.raises(ValueError, match="RUNTIME_VERSION_MISMATCH"):
        executor.prepare(build, hatch.sandbox)
    matched = executor.prepare(
        build, hatch.sandbox.model_copy(update={"python_version": "3.12.15"})
    )
    assert matched.build.request_sha256 != hatch.build.request_sha256
    assert matched.runtime_implementation_sha256 == hatch.runtime_implementation_sha256
    assert matched.argv == hatch.argv


def test_product_wrong_abi_tag_rejected(hatch):
    root = Path(hatch.build.request.output_root)
    wheel = product(hatch, root)
    renamed = wheel.filename.replace("py3-none-any", "cp311-cp311-linux_x86_64")
    (root / wheel.filename).rename(root / renamed)
    with pytest.raises(ValueError):
        SourceWheelBuilder().verify_artifact(hatch.build, root, renamed)


@pytest.mark.parametrize("case", ["success", "namespace", "timeout", "oom", "missing"])
def test_execution_receipt_and_cleanup(hatch, case):
    class Sandbox:
        calls = 0

        def run(self, root, spec, mode):
            self.calls += 1
            assert mode == "hatchling"
            if case == "timeout":
                return {"cleanup_verified": True, "timeout": True}
            if case == "oom":
                return {"cleanup_verified": True, "oom_killed": True}
            if case == "namespace":
                return {
                    "cleanup_verified": True,
                    "probe_passed": False,
                    "probe": {"separate_user_namespace": False},
                }
            if case == "missing":
                return {
                    "cleanup_verified": True,
                    "probe_passed": True,
                    "probe": {"separate_user_namespace": True},
                    "container_exit_code": 0,
                    "backend_exit_code": 0,
                }
            w = product(hatch, Path(hatch.build.request.output_root))
            return {
                "cleanup_verified": True,
                "probe_passed": True,
                "probe": {"separate_user_namespace": True},
                "container_exit_code": 0,
                "backend_exit_code": 0,
                "filename": w.filename,
                "wheel_base64": base64.b64encode(
                    (Path(hatch.build.request.output_root) / w.filename).read_bytes()
                ).decode(),
            }

    runtime = Sandbox()
    executor = SecureSourceBuildExecutor(runtime=runtime)
    result = executor.execute(hatch, approval(hatch))
    assert result.result.state == ("VERIFIED_ARTIFACT" if case == "success" else "FAILED")
    assert runtime.calls == 1
    assert not list(Path(hatch.build.request.output_root).glob("secure-*/backend"))
