"""Offline enforcement/approval tests; runtime observations are injected fixtures."""

import base64
import io
import os
import stat
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.fixtures.secure_build_case import fixture_plan

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import relative_source_path
from adaptive_agent_harness.contracts.wheel_build import SourceBuildApproval
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.runtime.build_sandbox import create_staging_directory


def approval(plan):
    return SourceBuildApproval(
        approved_by="unit fixture only",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )


class FakeSandbox:
    def __init__(self, mode="success"):
        self.mode = mode
        self.calls = 0

    def run(self, root, spec, mode):
        self.calls += 1
        if self.mode == "cleanup":
            return {"cleanup_verified": False}
        if self.mode == "probe":
            return {"cleanup_verified": True, "probe_passed": False}
        if self.mode == "timeout":
            return {"cleanup_verified": True, "timeout": True}
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("demo/__init__.py", (root / "source/src/demo/__init__.py").read_bytes())
            z.writestr(
                "demo-1.0.dist-info/METADATA",
                "Metadata-Version: 2.1\nName: demo\nVersion: 1.0\nRequires-Python: >=3.12\n",
            )
            z.writestr("demo-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        return {
            "cleanup_verified": True,
            "container_exit_code": 0,
            "backend_exit_code": 0,
            "probe_passed": True,
            "probe": {"unit-fixture": True},
            "filename": "demo-1.0-py3-none-any.whl",
            "wheel_base64": base64.b64encode(b.getvalue()).decode(),
        }


def test_no_approval_expired_or_changed_envelope_cannot_execute(tmp_path):
    p = fixture_plan(tmp_path)
    r = FakeSandbox()
    e = SecureSourceBuildExecutor(runtime=r)
    with pytest.raises(ValueError):
        e.execute(p, None)
    with pytest.raises(ValueError):
        e.execute(
            p,
            approval(p).model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}),
        )
    with pytest.raises(ValueError):
        e.execute(p.model_copy(update={"backend_sha256": "f" * 64}), approval(p))
    assert r.calls == 0


def test_single_use_approval_and_source_preserved(tmp_path):
    p = fixture_plan(tmp_path)
    r = FakeSandbox()
    e = SecureSourceBuildExecutor(runtime=r)
    a = approval(p)
    result = e.execute(p, a)
    assert result.result.state == "VERIFIED_ARTIFACT"
    with pytest.raises(FileExistsError):
        e.execute(p, a)
    assert r.calls == 1 and not list(Path(p.build.request.output_root).rglob("uv-build"))


@pytest.mark.parametrize(
    "mode,state", [("probe", "FAILED"), ("timeout", "FAILED"), ("cleanup", "UNKNOWN")]
)
def test_failed_enforcement_timeout_or_cleanup_never_publishes(tmp_path, mode, state):
    p = fixture_plan(tmp_path)
    r = SecureSourceBuildExecutor(runtime=FakeSandbox(mode)).execute(p, approval(p))
    assert r.result.state == state and r.artifact_path is None
    assert list(Path(p.build.request.output_root).glob("attempt-*.json"))


def test_changed_source_or_backend_blocks_before_runtime(tmp_path):
    p = fixture_plan(tmp_path)
    runtime = FakeSandbox()
    (Path(p.build.request.source.root) / "src/demo/__init__.py").write_text("changed")
    r = SecureSourceBuildExecutor(runtime=runtime).execute(p, approval(p))
    assert runtime.calls == 0 and r.result.state == "UNKNOWN"


@pytest.mark.parametrize("filename", ["secrets.py", "tokens.py", "credentials.pyi", "tokenizer.h"])
def test_python_module_filename_allowed_but_literal_credentials_rejected(tmp_path, filename):
    relative_source_path("pkg/" + filename)
    p = tmp_path / "demo-1.0-py3-none-any.whl"

    def make(body):
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("pkg/" + filename, body)
            z.writestr("demo-1.0.dist-info/METADATA", "Name: demo\nVersion: 1.0\n")

    make(b"from os import getenv\n")
    inspect_wheel(tmp_path, p.name)
    make(('API_KEY="' + "".join(["a"] * 32) + '"').encode())
    with pytest.raises(ValueError):
        inspect_wheel(tmp_path, p.name)


@pytest.mark.parametrize(
    "path",
    ["secrets.json", ".env", "pkg/.env.production", "id_rsa", "credentials.pem", "token.txt"],
)
def test_actual_private_file_names_remain_denied(path):
    with pytest.raises(ValueError):
        relative_source_path(path)


def test_startup_trial_requires_own_explicit_approval(tmp_path):
    from tests.fixtures.secure_build_case import fixture_pth_plan

    from adaptive_agent_harness.porting.secure_build import PthStartupValidator

    wheels, output, plan = fixture_pth_plan(tmp_path)
    runtime = FakeSandbox()
    with pytest.raises(ValueError):
        PthStartupValidator(runtime=runtime).execute(
            plan, None, wheel_root=wheels, output_root=output
        )
    assert runtime.calls == 0 and not list(output.iterdir())


def test_completed_acquisition_is_cache_provenance_not_download_authority(tmp_path):
    import hashlib
    import json

    from adaptive_agent_harness.contracts.environment import WheelArtifact
    from adaptive_agent_harness.porting.wheel_policy import (
        bind_acquired_distribution,
        validate_distribution_request,
    )

    filename = "torch-1.0+cpu-py3-none-any.whl"
    meta = b"Name: torch\nVersion: 1.0+cpu\n"
    with zipfile.ZipFile(tmp_path / filename, "w") as z:
        z.writestr("torch-1.0+cpu.dist-info/METADATA", meta)
        z.writestr("torch-1.0+cpu.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")

    def h(b):
        return hashlib.sha256(b).hexdigest()

    w = WheelArtifact(
        name="torch",
        version="1.0+cpu",
        filename=filename,
        sha256=h((tmp_path / filename).read_bytes()),
        size_bytes=(tmp_path / filename).stat().st_size,
        metadata_sha256=h(meta),
        origin="LOCAL",
    )
    url = "https://download-r2.pytorch.org/whl/cpu/" + filename.replace("+", "%2B")
    review = tmp_path / "review.json"
    review.write_text(
        json.dumps(
            {
                "requests": [
                    {
                        "output_name": filename,
                        "url": url,
                        "expected_sha256": w.sha256,
                        "expected_body_bytes": w.size_bytes,
                        "expected_metadata_sha256": w.metadata_sha256,
                    }
                ]
            }
        )
    )
    receipt = tmp_path / "receipt.json"
    receipt.write_text(
        json.dumps(
            {
                "approval_sha256": h(review.read_bytes()),
                "approval_unchanged": True,
                "redirects_followed": 0,
                "records": [
                    {
                        "filename": filename,
                        "state": "VERIFIED",
                        "sha256": w.sha256,
                        "body_bytes": w.size_bytes,
                        "url": url,
                        "validation": {"metadata_sha256": w.metadata_sha256},
                    }
                ],
            }
        )
    )
    bound = bind_acquired_distribution(
        tmp_path,
        w,
        review_path=review,
        review_sha256=h(review.read_bytes()),
        receipt_path=receipt,
        receipt_sha256=h(receipt.read_bytes()),
    )
    assert bound.source_url == url and bound.source_evidence.scope == "COMPLETED_ACQUISITION_ONLY"
    with pytest.raises(ValueError):
        validate_distribution_request(bound, url)
    with pytest.raises(ValueError):
        bind_acquired_distribution(
            tmp_path,
            w.model_copy(update={"sha256": "f" * 64}),
            review_path=review,
            review_sha256=h(review.read_bytes()),
            receipt_path=receipt,
            receipt_sha256=h(receipt.read_bytes()),
        )


def test_receipt_io_failure_does_not_publish_or_allow_retry(tmp_path, monkeypatch):
    import adaptive_agent_harness.porting.secure_build as module

    p = fixture_plan(tmp_path)
    a = approval(p)
    original = module.exclusive_json

    def fail_final(path, value):
        if path.name.startswith("attempt-"):
            raise OSError("injected full disk")
        return original(path, value)

    monkeypatch.setattr(module, "exclusive_json", fail_final)
    executor = SecureSourceBuildExecutor(runtime=FakeSandbox())
    with pytest.raises(OSError):
        executor.execute(p, a)
    root = Path(p.build.request.output_root)
    assert not list(root.rglob("*.whl"))
    with pytest.raises(FileExistsError):
        executor.execute(p, a)


def test_concurrent_approval_has_one_execution(tmp_path):
    import threading

    p = fixture_plan(tmp_path)
    a = approval(p)
    entered = threading.Event()
    release = threading.Event()
    results = []

    class PausedSandbox(FakeSandbox):
        def run(self, *args):
            entered.set()
            assert release.wait(5)
            return super().run(*args)

    runtime = PausedSandbox()
    executor = SecureSourceBuildExecutor(runtime=runtime)
    worker = threading.Thread(target=lambda: results.append(executor.execute(p, a)))
    worker.start()
    assert entered.wait(5)
    try:
        with pytest.raises(FileExistsError):
            executor.execute(p, a)
    finally:
        release.set()
        worker.join(5)
    assert len(results) == 1 and results[0].result.state == "VERIFIED_ARTIFACT"
    assert runtime.calls == 1


def test_output_overlap_rejected_before_writing_original(tmp_path):
    from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder

    p = fixture_plan(tmp_path)
    source = Path(p.build.request.source.root)
    source.chmod(0o700)
    request = p.build.request.model_copy(update={"output_root": str(source)})
    build = SourceWheelBuilder()._assemble(request, p.build.plan_id)
    forged = p.model_copy(update={"build": build})
    before = set(source.rglob("*"))
    with pytest.raises(ValueError):
        SecureSourceBuildExecutor(runtime=FakeSandbox()).execute(forged, approval(forged))
    assert set(source.rglob("*")) == before


@pytest.mark.parametrize(
    "statement",
    [
        b"token = compute_some_graph_effect_token()\n",
        b"def f(token: SomeVeryLongTypeAnnotation): pass\n",
        b'api_key = os.environ.get("NAME")\n',
    ],
)
def test_python_expressions_not_misclassified_as_literal_secrets(statement):
    from adaptive_agent_harness.contracts.harness import reject_packaging_content

    reject_packaging_content("secrets.py", statement)


def test_real_secret_literal_and_private_key_still_denied():
    from adaptive_agent_harness.contracts.harness import reject_packaging_content

    for body in (
        ('token="' + "".join(["a"] * 32) + '"').encode(),
        b'key="-----BEGIN PRIVATE KEY-----"',
    ):
        with pytest.raises(ValueError):
            reject_packaging_content("secrets.py", body)


@pytest.mark.parametrize("mask", [0o022, 0o077])
def test_staging_readable_with_private_parents_and_unchanged_originals(tmp_path, mask):
    previous = os.umask(mask)
    try:
        plan = fixture_plan(tmp_path)
        inputs = [Path(plan.build.request.source.root), Path(plan.build.request.backend_root)]

        def snapshot():
            return {
                str(p): (stat.S_IMODE(p.stat().st_mode), p.read_bytes() if p.is_file() else None)
                for root in inputs
                for p in (root, *root.rglob("*"))
            }

        before = snapshot()

        class InspectSandbox(FakeSandbox):
            def run(self, root, spec, mode):
                assert stat.S_IMODE(root.stat().st_mode) == 0o700
                assert stat.S_IMODE(root.parent.stat().st_mode) == 0o700
                for p in (root / "source", root / "backend"):
                    for item in (p, *p.rglob("*")):
                        expected = (
                            0o755 if item.is_dir() else 0o555 if item.name == "uv-build" else 0o444
                        )
                        assert stat.S_IMODE(item.stat().st_mode) == expected
                create_staging_directory(root, Path("driver"))
                assert stat.S_IMODE((root / "driver").stat().st_mode) == 0o755
                return super().run(root, spec, mode)

        result = SecureSourceBuildExecutor(runtime=InspectSandbox()).execute(plan, approval(plan))
        assert result.result.state == "VERIFIED_ARTIFACT"
        assert snapshot() == before
        assert not list(Path(plan.build.request.output_root).rglob("uv-build"))
    finally:
        unchanged_mask = os.umask(previous)
    assert unchanged_mask == mask


@pytest.mark.parametrize("relative", ["../source", "/source", "verified", "source/../../escape"])
def test_staging_directory_scope_cannot_escape(tmp_path, relative):
    tmp_path.chmod(0o700)
    with pytest.raises(ValueError, match="UNSAFE_STAGING_DIRECTORY"):
        create_staging_directory(tmp_path, Path(relative))
    assert not list(tmp_path.iterdir())


def test_staging_symlink_never_changes_original_permissions(tmp_path):
    root = tmp_path / "attempt"
    root.mkdir(mode=0o700)
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    (root / "source").symlink_to(original, target_is_directory=True)
    with pytest.raises(OSError):
        create_staging_directory(root, Path("source/nested"))
    assert stat.S_IMODE(original.stat().st_mode) == 0o700
    assert not list(original.iterdir())


def test_staging_requires_private_attempt_and_fails_closed_on_chmod_error(tmp_path, monkeypatch):
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match="PRIVATE_STAGING_ROOT_REQUIRED"):
        create_staging_directory(tmp_path, Path("source"))
    assert not list(tmp_path.iterdir())
    tmp_path.chmod(0o700)

    def denied(*args):
        raise PermissionError("fixture chmod denied")

    monkeypatch.setattr(os, "fchmod", denied)
    with pytest.raises(PermissionError):
        create_staging_directory(tmp_path, Path("source"))
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
