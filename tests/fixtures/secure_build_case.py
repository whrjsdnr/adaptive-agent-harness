"""Shared fixture construction; all archives are handcrafted, never installed."""

import hashlib
import json
import shutil
import sys
import zipfile
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import CompatibilityTarget
from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.contracts.wheel_build import SourceBuildRequest, SourceSnapshot
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder

IMAGE = "sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1"


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def fixture_plan(tmp_path, mode="success", timeout=15, cpu_seconds=5):
    source = tmp_path / "source"
    source.mkdir()
    (source / "src/demo").mkdir(parents=True)
    (source / "src/demo/__init__.py").write_text(
        'raise RuntimeError("TEST AGENT MUST NEVER RUN")\n'
    )
    (source / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="1.0"\nrequires-python=">=3.12"\n[build-system]\nrequires=["uv_build==0.12.8"]\nbuild-backend="uv_build"\n'
    )
    (source / "scenario.json").write_text(json.dumps({"mode": mode}))
    backend = tmp_path / "backend"
    backend.mkdir()
    filename = "uv_build-0.12.8-py3-none-any.whl"
    with zipfile.ZipFile(backend / filename, "w") as z:
        z.writestr(
            "uv_build-0.12.8.dist-info/METADATA",
            "Metadata-Version: 2.1\nName: uv-build\nVersion: 0.12.8\nRequires-Python: >=3.12\n",
        )
        z.writestr("uv_build-0.12.8.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        z.writestr(
            "uv_build-0.12.8.data/scripts/uv-build",
            Path(__file__).with_name("secure_build_backend.txt").read_bytes(),
        )
    python = Path(sys.executable).resolve()
    uv = tmp_path / "not-executed-uv"
    uv.write_text("NEVER EXECUTE THIS FILE")
    managed = tmp_path / "managed"
    managed.mkdir(mode=0o700)
    files = {p.relative_to(source).as_posix(): sha(p) for p in source.rglob("*") if p.is_file()}
    req = SourceBuildRequest(
        source=SourceSnapshot(
            name="demo",
            version="1.0",
            root=str(source),
            files=files,
            inventory_sha256=content_hash(files),
        ),
        backend=inspect_wheel(backend, filename).artifact,
        backend_root=str(backend),
        interpreter=str(python),
        interpreter_sha256=sha(python),
        installer=str(uv),
        installer_sha256=sha(uv),
        output_root=str(managed),
        target=CompatibilityTarget(python_version="3.12.14", compatible_tags=("py3-none-any",)),
    )
    docker = Path(shutil.which("docker") or "/nonexistent/docker").resolve()
    sandbox = BuildSandbox(
        image_id=IMAGE,
        docker_binary=str(docker),
        docker_sha256=sha(docker) if docker.is_file() else "a" * 64,
        ram_bytes=128 * 1024**2,
        pids=16,
        timeout_seconds=timeout,
        cpu_seconds=cpu_seconds,
        output_bytes=8 * 1024**2,
    )
    return SecureSourceBuildExecutor().prepare(SourceWheelBuilder().plan(req), sandbox)


def fixture_pth_plan(tmp_path):
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.contracts.environment import WheelArtifact
    from adaptive_agent_harness.contracts.wheel_policy import PthExceptionApproval
    from adaptive_agent_harness.porting.secure_build import (
        PthStartupValidator,
        pth_trial_runtime_hash,
    )
    from adaptive_agent_harness.porting.wheel_policy import analyze_wheel_pth

    build = fixture_plan(tmp_path)
    wheels = tmp_path / "trial-wheels"
    wheels.mkdir()
    filename = "demo-1.0-py3-none-any.whl"
    meta = b"Name: demo\nVersion: 1.0\n"
    with zipfile.ZipFile(wheels / filename, "w") as z:
        z.writestr("demo-1.0.dist-info/METADATA", meta)
        z.writestr("demo-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        z.writestr("demo.pth", "import fixture_hook; fixture_hook.enable()\n")
        z.writestr(
            "fixture_hook.py",
            "import sys\nclass Finder:\n def find_spec(self,*args,**kwargs): return None\ndef enable():sys.meta_path.insert(0,Finder())\n",
        )
    wheel = WheelArtifact(
        name="demo",
        version="1.0",
        filename=filename,
        size_bytes=(wheels / filename).stat().st_size,
        sha256=sha(wheels / filename),
        metadata_sha256=hashlib.sha256(meta).hexdigest(),
        origin="LOCAL",
    )
    analysis = analyze_wheel_pth(wheels, wheel)[0]
    exception = PthExceptionApproval(
        approved_by="explicit minimal fixture startup validation",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        decision="APPROVE",
        distribution="demo",
        version="1.0",
        wheel_sha256=wheel.sha256,
        path="demo.pth",
        pth_sha256=analysis.sha256,
        analysis_sha256=content_hash(analysis.model_dump(mode="json")),
        runtime_sha256=pth_trial_runtime_hash(wheel.sha256, build.sandbox),
        allowed_effects=("fixture_hook.Finder registered in sys.meta_path",),
        risks=("explicit startup code inside isolated fixture only",),
    )
    trial = PthStartupValidator().prepare(
        wheels, wheel, exception, build.sandbox, expected_meta_path_added=("fixture_hook.Finder",)
    )
    output = tmp_path / "trial-results"
    output.mkdir(mode=0o700)
    return wheels, output, trial
