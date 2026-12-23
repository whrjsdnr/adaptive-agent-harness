"""Explicit one-shot user-process installer. This is not an OS security sandbox."""

import hashlib
import json
import os
import signal
import stat
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.personal_cli_installation import (
    PersonalInstallExecutionReceipt,
    PersonalInstallPlan,
    PersonalInstallReview,
)
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.porting.cli_installation_checks import validate_cli_observations
from adaptive_agent_harness.porting.personal_cli_installation import validate_personal_approval


class BoundedPersonalProcess:
    simulated = False

    def run(self, argv, *, cwd, env, timeout, limit):
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        buffers = [bytearray(), bytearray()]
        exceeded = threading.Event()

        def drain(stream, index):
            with stream:
                while block := stream.read(8192):
                    remaining = max(0, limit - len(buffers[index]))
                    buffers[index].extend(block[:remaining])
                    if len(block) > remaining:
                        exceeded.set()

        threads = [
            threading.Thread(target=drain, args=(stream, i), daemon=True)
            for i, stream in enumerate((process.stdout, process.stderr))
        ]
        for thread in threads:
            thread.start()
        timed_out = False
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if exceeded.is_set() or time.monotonic() >= deadline:
                    timed_out = not exceeded.is_set()
                    break
                time.sleep(0.01)
        finally:
            # Interrupts and failures also terminate the owned group before returning.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
            for thread in threads:
                thread.join(timeout=5)
            if any(t.is_alive() for t in threads):
                raise ValueError("PERSONAL_PROCESS_TERMINATION_UNKNOWN")
        return dict(
            exit_code=process.returncode,
            timeout=timed_out,
            truncated=exceeded.is_set(),
            stdout=bytes(buffers[0]),
            stderr=bytes(buffers[1]),
        )


class PersonalLinkError(ValueError):
    def __init__(self, relative):
        super().__init__("PERSONAL_UNEXPECTED_SYMLINK")
        self.evidence = {
            "relative_path": relative,
            "stage": "OUTPUT_SNAPSHOT",
            "target_type": "UNTRUSTED",
            "runtime_reference": "plan.request.interpreter",
            "result": "REJECTED",
        }


def _identity(st):
    return (
        st.st_dev,
        st.st_ino,
        st.st_mode,
        st.st_uid,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
        st.st_nlink,
    )


def _cache_link(path, root, plan):
    """Allow only a direct uv cache link to an exact approved Wheel extraction.

    Shape or presumed uv provenance alone is never sufficient.
    """
    import re

    from packaging.utils import parse_wheel_filename

    from adaptive_agent_harness.contracts.environment import WheelArtifact
    from adaptive_agent_harness.porting.build_backends import verified_members

    parts = path.relative_to(root).parts
    if len(parts) != 6 or parts[:3] != ("uv-cache", "wheels-v6", "url"):
        return False
    if not re.fullmatch(r"[0-9a-f]{16}", parts[3]):
        return False
    link = os.readlink(path)
    if not re.fullmatch(r"\.\./\.\./\.\./\.\./archive-v0/[A-Za-z0-9_-]+", link):
        return False
    archive = root / "uv-cache/archive-v0" / link.split("/")[-1]
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    no_symlink_ancestors(archive)
    info = archive.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        return False
    matches = [
        w
        for w in plan.request.wheels
        if str(parse_wheel_filename(Path(w.path).name)[0]) == parts[4]
        and Path(w.path).name.split("-", 1)[1][:-4] == parts[5]
    ]
    if len(matches) != 1:
        return False
    w = matches[0]
    name, version, _, _ = parse_wheel_filename(Path(w.path).name)
    members = verified_members(
        Path(w.path).parent,
        WheelArtifact(
            name=name,
            version=str(version),
            filename=Path(w.path).name,
            sha256=w.sha256,
            size_bytes=w.size_bytes,
        ),
        limit=64 * 1024**2,
    )
    inventory = snapshot(archive, plan.request.interpreter)
    expected = {
        n: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        for n, data in members.items()
    }
    return inventory == expected and _identity(archive.lstat()) == _identity(info)


def snapshot(root, interpreter, *, venv_root=None, plan=None):
    result = {}
    identities = {}
    for p in [root, *sorted(root.rglob("*"))]:
        st = p.lstat()
        identities[p] = _identity(st)
        rel = str(p.relative_to(root))
        link_root = venv_root or root
        link_rel = str(p.relative_to(link_root)) if p.is_relative_to(link_root) else ""
        if st.st_uid != os.getuid():
            raise ValueError("PERSONAL_OUTPUT_OWNER_MISMATCH")
        # Pinned uv creates empty coordination files with mode 0666. Their private
        # parent confines access; they are neither payload nor executable content.
        uv_lock = (
            rel in (".lock", "uv-cache/.lock", "venv/.lock")
            and stat.S_ISREG(st.st_mode)
            and st.st_size == 0
            and st.st_nlink == 1
            and stat.S_IMODE(st.st_mode) == 0o666
            and plan is not None
            and Path(plan.request.target).parent.stat().st_mode & 0o077 == 0
        )
        if not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022 and not uv_lock:
            raise ValueError("PERSONAL_OUTPUT_PERMISSIONS_UNSAFE")
        if stat.S_ISLNK(st.st_mode):
            try:
                literal = os.readlink(p)
                runtime = Path(interpreter)
                # Only the exact interpreter and the two conventional one-hop aliases.
                allowed = (link_rel == "bin/python" and literal == str(runtime)) or (
                    link_rel in ("bin/python3", "bin/python3.12")
                    and literal == "python"
                    and os.readlink(p.parent / "python") == str(runtime)
                )
                if allowed:
                    raw, _ = read_regular(
                        runtime.parent,
                        runtime.name,
                        256 * 1024**2,
                        reject_hardlinks=True,
                        expected_owner=os.getuid(),
                    )
                    allowed = p.resolve(strict=True) == runtime and (
                        plan is None
                        or hashlib.sha256(raw).hexdigest() == plan.request.interpreter_sha256
                    )
                elif link_rel == "lib64" and literal == "lib":
                    target = link_root / "lib"
                    allowed = not target.is_symlink() and target.is_dir()
                elif plan is not None and venv_root is not None:
                    allowed = _cache_link(p, root, plan)
                if not allowed:
                    raise PersonalLinkError(rel)
            except (OSError, RuntimeError, ValueError) as exc:
                raise PersonalLinkError(rel) from exc
            result[rel] = {"link": literal}
        elif stat.S_ISREG(st.st_mode):
            raw, _ = read_regular(
                root, rel, 64 * 1024**2, reject_hardlinks=True, expected_owner=os.getuid()
            )
            result[rel] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
        elif not stat.S_ISDIR(st.st_mode):
            raise ValueError("PERSONAL_UNEXPECTED_FILE_TYPE")
        if _identity(p.lstat()) != identities[p]:
            raise ValueError("PERSONAL_OUTPUT_CHANGED_DURING_CHECK")
        if len(result) > 100000:
            raise ValueError("PERSONAL_FILE_COUNT_LIMIT")
    if any(_identity(p.lstat()) != identity for p, identity in identities.items()):
        raise ValueError("PERSONAL_OUTPUT_CHANGED_DURING_CHECK")
    return result


def verify_payload(plan):
    from packaging.utils import parse_wheel_filename

    from adaptive_agent_harness.contracts.environment import WheelArtifact
    from adaptive_agent_harness.porting.build_backends import verified_members

    root = Path(plan.request.target)
    site = root / "lib/python3.12/site-packages"
    cfg = (root / "pyvenv.cfg").read_text()
    if "include-system-site-packages = false" not in cfg:
        raise ValueError("PERSONAL_SYSTEM_SITE_PACKAGES")
    for w in plan.request.wheels:
        path = Path(w.path)
        name, version, _, _ = parse_wheel_filename(path.name)
        members = verified_members(
            path.parent,
            WheelArtifact(
                name=name,
                version=str(version),
                filename=path.name,
                sha256=w.sha256,
                size_bytes=w.size_bytes,
            ),
            limit=64 * 1024**2,
        )
        for name, body in members.items():
            if name.endswith(".dist-info/RECORD"):
                continue  # uv rewrites installed RECORD.
            actual, _ = read_regular(site, name, 64 * 1024**2, reject_hardlinks=True)
            if actual != body:
                raise ValueError("PERSONAL_INSTALLED_PAYLOAD_MISMATCH")
    raw, _ = read_regular(root, "bin/aah", 65536, reject_hardlinks=True)
    if raw.splitlines()[0] != ("#!" + str(root / "bin/python")).encode():
        raise ValueError("PERSONAL_SHEBANG_MISMATCH")
    import base64
    import csv
    import io

    for record in site.glob("*.dist-info/RECORD"):
        for name, digest, size in csv.reader(io.StringIO(record.read_text())):
            path = site / name
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or path.is_symlink():
                raise ValueError("PERSONAL_RECORD_PATH_ESCAPE")
            if path == record and not digest and not size:
                continue
            body = path.read_bytes()
            actual = "sha256=" + base64.urlsafe_b64encode(
                hashlib.sha256(body).digest()
            ).decode().rstrip("=")
            if digest != actual or size != str(len(body)):
                raise ValueError("PERSONAL_INSTALLED_RECORD_MISMATCH")
    for path in site.rglob("*.pth"):
        if path.name != "_virtualenv.pth" or path.read_bytes().strip() != b"import _virtualenv":
            raise ValueError("PERSONAL_UNEXPECTED_STARTUP_FILE")
    if any(site.rglob("sitecustomize.py")) or any(site.rglob("usercustomize.py")):
        raise ValueError("PERSONAL_UNEXPECTED_STARTUP_FILE")
    return snapshot(root, plan.request.interpreter, plan=plan)


def execute_personal_install(
    plan_path: Path, approval_path: Path, approval_sha256: str, *, runner=None
):
    """Approval digest must come from the operator, never inferred from file contents."""
    started = time.monotonic()
    raw, _ = read_regular(
        approval_path.absolute().parent, approval_path.name, 1048576, reject_hardlinks=True
    )
    if hashlib.sha256(raw).hexdigest() != approval_sha256:
        raise ValueError("PERSONAL_APPROVAL_FILE_HASH_MISMATCH")
    review = PersonalInstallReview.model_validate_json(raw)
    raw, _ = read_regular(
        plan_path.absolute().parent, plan_path.name, 2097152, reject_hardlinks=True
    )
    plan = PersonalInstallPlan.model_validate_json(raw)
    validate_personal_approval(plan, review)
    r = plan.request
    target = Path(r.target)
    parent = target.parent
    lock, _ = read_regular(
        Path(r.requirements_path).parent,
        Path(r.requirements_path).name,
        65536,
        reject_hardlinks=True,
    )
    if lock != plan.requirements_lock.encode():
        raise ValueError("PERSONAL_LOCK_CHANGED")
    runner = runner or BoundedPersonalProcess()
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    identity = os.fstat(fd)
    receipt_fd = None
    report = dict(
        operation="PERSONAL_CLI_INSTALL",
        approval_sha256=approval_sha256,
        plan_sha256=review.plan_sha256,
        mode="SIMULATED" if runner.simulated else "USER_PROCESS",
        state="FAILED",
        executed=False,
        installed_cli_verified=False,
        agent_execution_authorized=False,
        managed_install_verified=False,
        sandbox=False,
        commands=[],
        audit=[],
        target=r.target,
        cleanup="OWNED_PARTIAL_TARGET_PRESERVED_NO_AUTOMATIC_DELETE",
    )
    try:
        marker = os.open(
            ".personal-install-once",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=fd,
        )
        with os.fdopen(marker, "w") as stream:
            stream.write(approval_sha256)
            stream.flush()
            os.fsync(stream.fileno())
        receipt_fd = os.open(
            "personal-install-receipt.json",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=fd,
        )

        def same_parent():
            current = parent.stat()
            if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                raise ValueError("PERSONAL_PARENT_REPLACED")

        same_parent()
        os.mkdir(target.name, 0o700, dir_fd=fd)
        target_identity = target.stat()
        env = plan.environment | {
            "HOME": str(parent),
            "TMPDIR": str(parent),
            "UV_CACHE_DIR": str(parent / "uv-cache"),
            "UV_LINK_MODE": "copy",
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
        }

        def run(argv, cli=False):
            same_parent()
            if review.expires_at <= datetime.now(UTC):
                raise ValueError("PERSONAL_APPROVAL_EXPIRED")
            for executable, expected in (
                (r.interpreter, r.interpreter_sha256),
                (r.installer, r.installer_sha256),
            ):
                data, _ = read_regular(
                    Path(executable).parent,
                    Path(executable).name,
                    256 * 1024**2,
                    reject_hardlinks=True,
                )
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError("PERSONAL_EXECUTABLE_CHANGED")
            current = target.lstat()
            if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (
                target_identity.st_dev,
                target_identity.st_ino,
            ):
                raise ValueError("PERSONAL_TARGET_REPLACED")
            remaining = plan.timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise ValueError("PERSONAL_TIMEOUT")
            report["executed"] = not runner.simulated
            result = runner.run(
                list(argv),
                cwd=str(parent),
                env=env,
                timeout=min(10, remaining) if cli else remaining,
                limit=65536,
            )
            report["commands"].append(
                dict(
                    argv=list(argv),
                    exit_code=result["exit_code"],
                    timeout=result["timeout"],
                    truncated=result["truncated"],
                    stdout_sha256=hashlib.sha256(result["stdout"]).hexdigest(),
                    stderr_sha256=hashlib.sha256(result["stderr"]).hexdigest(),
                )
            )
            if result["timeout"] or result["truncated"] or result["exit_code"] != 0:
                raise ValueError("PERSONAL_COMMAND_FAILED")
            return result

        for argv in plan.commands:
            run(argv)
        before = verify_payload(plan)
        before_output = snapshot(parent, r.interpreter, venv_root=target, plan=plan)
        rows = []
        for index, argv in enumerate(plan.cli_checks["commands"]):
            result = run(argv, cli=True)
            row = dict(
                argv=argv,
                exit_code=0,
                timeout=False,
                truncated=False,
                state_files_unchanged=snapshot(parent, r.interpreter, venv_root=target, plan=plan)
                == before_output,
            )
            if index == 0:
                row["metadata"] = json.loads(result["stdout"])
            rows.append(row)
        validate_cli_observations(plan.cli_checks, rows)
        data = rows[0]["metadata"]
        prefix = str(Path(r.interpreter).parent.parent)
        if (
            data.get("base_prefix") != prefix
            or not data.get("sys_path")
            or any(
                ".." in Path(p).parts
                or not (p.startswith(r.target + "/") or p.startswith(prefix + "/"))
                for p in data["sys_path"]
            )
        ):
            raise ValueError("PERSONAL_SYS_PATH_ESCAPE")
        # Inputs remain unchanged after user-process execution.
        for name, digest in [(w.path, w.sha256) for w in r.wheels] + [
            (r.interpreter, r.interpreter_sha256),
            (r.installer, r.installer_sha256),
            (r.requirements_path, hashlib.sha256(lock).hexdigest()),
        ]:
            raw, _ = read_regular(
                Path(name).parent, Path(name).name, 256 * 1024**2, reject_hardlinks=True
            )
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("PERSONAL_INPUT_CHANGED_AFTER_INSTALL")
        report.update(
            state="SIMULATED_SUCCESS" if runner.simulated else "VERIFIED",
            installed_cli_verified=not runner.simulated,
            cleanup="VERIFIED_ENVIRONMENT_RETAINED",
            inventory_sha256=hashlib.sha256(
                json.dumps(before, sort_keys=True).encode()
            ).hexdigest(),
        )
    except Exception as exc:
        if isinstance(exc, PersonalLinkError):
            report["failure_evidence"] = exc.evidence
        report["error_code"] = (
            str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else type(exc).__name__
        )
        if receipt_fd is None:
            raise
    finally:
        if receipt_fd is not None:
            report["audit"] = [
                "PERSONAL_APPROVAL_HASH_CHECKED",
                "ONE_ATTEMPT_RESERVED",
                report["state"],
            ]
            report = PersonalInstallExecutionReceipt.model_validate(report).model_dump(mode="json")
            with os.fdopen(receipt_fd, "w") as stream:
                json.dump(report, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
        os.close(fd)
    return report
