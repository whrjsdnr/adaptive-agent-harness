"""Injected inert Wheel copies only; never spawn uv, Python, CLI or Docker."""

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from tests.unit.test_personal_cli_installation import approve
from tests.unit.test_personal_cli_installation import case as case

from adaptive_agent_harness.porting.personal_cli_installation import prepare_personal_install
from adaptive_agent_harness.porting.personal_install_executor import execute_personal_install


class FakeProcess:
    simulated = True

    def __init__(self, plan, failure=None):
        self.plan = plan
        self.calls = []
        self.failure = failure

    def run(self, argv, **kwargs):
        self.calls.append(argv)
        n = len(self.calls)
        r = self.plan.request
        target = Path(r.target)
        if n == 1:
            (target / "bin").mkdir()
            (target / "lib/python3.12/site-packages").mkdir(parents=True)
            (target / "bin/python").symlink_to(r.interpreter)
            (target / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
        if n == 2:
            site = target / "lib/python3.12/site-packages"
            for wheel in r.wheels:
                with zipfile.ZipFile(wheel.path) as archive:
                    for name in archive.namelist():
                        path = site / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(archive.read(name))
            (target / "bin/aah").write_text("#!" + str(target / "bin/python") + "\n")
        metadata = dict(
            name="adaptive-agent-harness",
            version="0.1.0.dev0",
            prefix=r.target,
            base_prefix=str(Path(r.interpreter).parent.parent),
            sys_path=[str(target / "lib/python3.12/site-packages")],
            module=str(target / "lib/python3.12/site-packages/adaptive_agent_harness.py"),
            entrypoints=[
                dict(name="aah", value="adaptive_agent_harness.cli:main", group="console_scripts")
            ],
        )
        if self.failure == "entrypoint":
            metadata["entrypoints"] = []
        if self.failure == "state" and n == 4:
            (target.parent / "unexpected.sqlite").write_text("mutation")
        fail = (
            (self.failure == "partial" and n == 2)
            or (self.failure == "import" and n == 3)
            or (self.failure == "help" and n == 4)
        )
        return dict(
            exit_code=1 if fail else 0,
            timeout=self.failure == "timeout",
            truncated=self.failure == "output",
            stdout=json.dumps(metadata).encode() if n == 3 else b"fixture",
            stderr=b"",
        )


def setup(case):
    plan = prepare_personal_install(case)
    review = approve(plan)
    root = Path(case.target).parent
    p = root / "plan.json"
    p.write_text(plan.model_dump_json())
    a = root / "approval.json"
    a.write_text(review.model_dump_json())
    Path(case.requirements_path).write_text(plan.requirements_lock)
    return plan, p, a, hashlib.sha256(a.read_bytes()).hexdigest()


def test_real_executor_mock_e2e(case):
    plan, p, a, digest = setup(case)
    fake = FakeProcess(plan)
    result = execute_personal_install(p, a, digest, runner=fake)
    assert result["state"] == "SIMULATED_SUCCESS" and not result["installed_cli_verified"]
    assert len(fake.calls) == 6 and not result["executed"]
    assert Path(case.target).parent.joinpath("personal-install-receipt.json").is_file()
    with pytest.raises((ValueError, FileExistsError)):
        execute_personal_install(p, a, digest, runner=fake)
    assert len(fake.calls) == 6


@pytest.mark.parametrize(
    "failure", ["partial", "import", "help", "timeout", "output", "entrypoint", "state"]
)
def test_failure_receipt_no_retry(case, failure):
    plan, p, a, digest = setup(case)
    fake = FakeProcess(plan, failure)
    result = execute_personal_install(p, a, digest, runner=fake)
    assert result["state"] == "FAILED" and not result["installed_cli_verified"]
    assert Path(case.target).exists() and result["cleanup"].startswith("OWNED_PARTIAL")
    saved = json.loads(
        Path(case.target).parent.joinpath("personal-install-receipt.json").read_text()
    )
    assert saved["error_code"] and len(fake.calls) <= 6


@pytest.mark.parametrize(
    "change", ["approval", "wheel", "runtime", "uv", "collision", "symlink", "hardlink"]
)
def test_preflight_never_runs(case, change):
    plan, p, a, digest = setup(case)
    fake = FakeProcess(plan)
    if change == "approval":
        digest = "0" * 64
    if change == "wheel":
        Path(case.wheels[0].path).write_bytes(b"changed")
    if change == "runtime":
        Path(case.interpreter).write_bytes(b"changed")
    if change == "uv":
        Path(case.installer).write_bytes(b"changed")
    if change == "collision":
        Path(case.target).mkdir()
    if change == "symlink":
        Path(case.target).symlink_to(Path(case.target).parent)
    if change == "hardlink":
        import os

        os.link(case.wheels[0].path, Path(case.target).parent / "alias")
    with pytest.raises((ValueError, OSError)):
        execute_personal_install(p, a, digest, runner=fake)
    assert not fake.calls


def test_process_interrupt_reaps_owned_group(monkeypatch):
    import io

    from adaptive_agent_harness.porting import personal_install_executor as executor

    class Interrupted:
        pid = 12345
        stdout = io.BytesIO(b"fixture")
        stderr = io.BytesIO(b"")
        returncode = -9
        waited = False

        def poll(self):
            raise KeyboardInterrupt

        def wait(self, timeout):
            self.waited = True

    process = Interrupted()
    killed = []
    monkeypatch.setattr(executor.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(executor.os, "killpg", lambda pid, sig: killed.append(pid))
    with pytest.raises(KeyboardInterrupt):
        executor.BoundedPersonalProcess().run(["inert"], cwd="/", env={}, timeout=1, limit=64)
    assert killed == [12345] and process.waited


class CacheProcess(FakeProcess):
    def run(self, argv, **kwargs):
        result = super().run(argv, **kwargs)
        if len(self.calls) == 2:
            from packaging.utils import parse_wheel_filename

            root = Path(self.plan.request.target).parent / "uv-cache"
            for index, wheel in enumerate(self.plan.request.wheels):
                archive = root / "archive-v0" / f"fixture{index}"
                archive.mkdir(parents=True)
                with zipfile.ZipFile(wheel.path) as z:
                    for name in z.namelist():
                        p = archive / name
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_bytes(z.read(name))
                name = str(parse_wheel_filename(Path(wheel.path).name)[0])
                tag = Path(wheel.path).name.split("-", 1)[1][:-4]
                link = root / "wheels-v6/url" / f"{index:016x}" / name / tag
                link.parent.mkdir(parents=True)
                link.symlink_to(f"../../../../archive-v0/fixture{index}")
        return result


def test_exact_wheel_cache_mock_e2e(case):
    plan, p, a, digest = setup(case)
    result = execute_personal_install(p, a, digest, runner=CacheProcess(plan))
    assert result["state"] == "SIMULATED_SUCCESS"


@pytest.mark.parametrize(
    "attack",
    ["escape", "credential", "broken", "cycle", "chain", "extra", "payload", "owner", "replace"],
)
def test_personal_cache_default_deny(case, monkeypatch, attack):
    import os

    from adaptive_agent_harness.porting import personal_install_executor as mod

    plan = prepare_personal_install(case)
    target = Path(case.target)
    target.mkdir()
    fake = CacheProcess(plan)
    fake.run([])
    fake.run([])
    root = target.parent
    link = next(p for p in (root / "uv-cache/wheels-v6").rglob("*") if p.is_symlink())
    archive = link.resolve()
    if attack in ("escape", "credential", "broken", "cycle", "chain"):
        link.unlink()
        destination = {
            "escape": str(root.parent),
            "credential": "/home/user/.ssh/id_rsa",
            "broken": "absent",
            "cycle": link.name,
            "chain": str(target / "bin/python"),
        }[attack]
        link.symlink_to(destination)
    elif attack == "extra":
        (archive / "extra.py").write_text("extra")
    elif attack == "payload":
        next(p for p in archive.rglob("*") if p.is_file()).write_text("tampered")
    elif attack == "owner":
        monkeypatch.setattr(mod.os, "getuid", lambda: os.stat(root).st_uid + 1)
    elif attack == "replace":
        original = mod.read_regular

        def swap(*args, **kwargs):
            value = original(*args, **kwargs)
            if link.is_symlink():
                link.unlink()
                link.symlink_to("absent")
            return value

        monkeypatch.setattr(mod, "read_regular", swap)
    with pytest.raises((ValueError, OSError)):
        mod.snapshot(root, case.interpreter, venv_root=target, plan=plan)


def test_python_aliases_and_lib64(case):
    from adaptive_agent_harness.porting.personal_install_executor import snapshot

    root = Path(case.target)
    (root / "bin").mkdir(parents=True)
    (root / "lib").mkdir()
    (root / "lib64").symlink_to("lib")
    (root / "bin/python").symlink_to(case.interpreter)
    (root / "bin/python3").symlink_to("python")
    (root / "bin/python3.12").symlink_to("python")
    assert len(snapshot(root, case.interpreter)) == 4
    (root / "bin/python3").unlink()
    (root / "bin/python3").symlink_to("python3.12")
    with pytest.raises(ValueError):
        snapshot(root, case.interpreter)


def test_uv_empty_lock_requires_private_boundary(case):
    from adaptive_agent_harness.porting.personal_install_executor import snapshot

    plan = prepare_personal_install(case)
    root = Path(case.target)
    root.mkdir()
    root.parent.chmod(0o700)
    lock = root / ".lock"
    lock.touch(mode=0o666)
    lock.chmod(0o666)
    assert ".lock" in snapshot(root, case.interpreter, plan=plan)
    lock.write_text("unexpected")
    with pytest.raises(ValueError, match="PERMISSIONS"):
        snapshot(root, case.interpreter, plan=plan)


def test_symlink_failure_evidence(case):
    plan, p, a, digest = setup(case)

    class BadLink(FakeProcess):
        def run(self, argv, **kwargs):
            result = super().run(argv, **kwargs)
            if len(self.calls) == 2:
                Path(case.target).joinpath("bad").symlink_to("missing")
            return result

    result = execute_personal_install(p, a, digest, runner=BadLink(plan))
    assert result["state"] == "FAILED"
    assert result["failure_evidence"]["relative_path"] == "bad"
    assert result["failure_evidence"]["stage"] == "OUTPUT_SNAPSHOT"
