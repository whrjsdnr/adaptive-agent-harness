"""Trusted offline provisioning commands; never execute Agent or ML entrypoints."""

import json
import os
import signal
import subprocess
import threading
from pathlib import Path

from adaptive_agent_harness.contracts.harness import reject_credentials
from adaptive_agent_harness.runtime.docker import CommandResult, RuntimeFailure

# Fixed stdlib-only attestation, not a caller-supplied command or Agent evaluator.
ATTEST_ENVIRONMENT = (
    "import json,sys; print(json.dumps({'prefix':sys.prefix,"
    "'base_prefix':sys.base_prefix,'python':sys.version.split()[0],'paths':sys.path}))"
)


class NativeProvisioningRuntime:
    def command(self, argv: list[str], *, cwd: Path, timeout: float) -> CommandResult:
        if os.geteuid() == 0:
            raise RuntimeFailure("ROOT_PROVISIONING_FORBIDDEN", "Use an unprivileged operator")
        (cwd / "tmp").mkdir(mode=0o700, exist_ok=True)
        buffers = [bytearray(), bytearray()]
        truncated = [False, False]

        def drain(pipe, index):
            with pipe:
                while chunk := pipe.read(8192):
                    left = max(0, 65536 - len(buffers[index]))
                    buffers[index].extend(chunk[:left])
                    truncated[index] |= len(chunk) > left

        environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(cwd),
            "UV_CACHE_DIR": str(cwd / "uv-cache"),
            "TMPDIR": str(cwd / "tmp"),
            "XDG_CACHE_HOME": str(cwd / "cache"),
            "UV_OFFLINE": "1",
            "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        workers = [
            threading.Thread(target=drain, args=(process.stdout, 0), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, 1), daemon=True),
        ]
        for worker in workers:
            worker.start()
        try:
            process.wait(timeout=timeout)
        except BaseException as error:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                raise RuntimeFailure(
                    "PROVISION_TERMINATION_UNKNOWN", "Process termination was not confirmed"
                ) from None
            if isinstance(error, subprocess.TimeoutExpired):
                raise RuntimeFailure(
                    "PROVISION_TIMEOUT", "Offline provisioning command timed out"
                ) from None
            raise
        finally:
            for worker in workers:
                worker.join(timeout=1)
            if any(worker.is_alive() for worker in workers):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raise RuntimeFailure(
                    "PROVISION_TERMINATION_UNKNOWN", "A descendant may still hold output open"
                )
        result = CommandResult(bytes(buffers[0]), bytes(buffers[1]), any(truncated))
        if process.returncode:
            raise RuntimeFailure(
                "PROVISION_COMMAND_FAILED", "Offline command exited " + str(process.returncode)
            )
        if result.truncated:
            raise RuntimeFailure(
                "PROVISION_OUTPUT_LIMIT", "Command output exceeded the bounded log limit"
            )
        for stream in (result.stdout, result.stderr):
            try:
                reject_credentials(stream.decode(errors="replace"))
            except ValueError:
                raise RuntimeFailure("SENSITIVE_PROVISION_OUTPUT", "Output was withheld") from None
        return result

    def create(
        self, uv: str, interpreter: str, environment: Path, *, cwd: Path, timeout: float
    ) -> None:
        self.command(
            [
                uv,
                "venv",
                "--offline",
                "--no-config",
                "--no-project",
                "--no-python-downloads",
                "--python",
                interpreter,
                str(environment),
            ],
            cwd=cwd,
            timeout=timeout,
        )

    def install(
        self,
        uv: str,
        environment: Path,
        requirements: Path,
        wheelhouse: Path,
        *,
        cwd: Path,
        timeout: float,
    ) -> None:
        self.command(
            [
                uv,
                "pip",
                "install",
                "--offline",
                "--no-config",
                "--no-index",
                "--no-build",
                "--no-deps",
                "--require-hashes",
                "--python",
                str(environment / "bin/python"),
                "--find-links",
                str(wheelhouse),
                "--requirement",
                str(requirements),
            ],
            cwd=cwd,
            timeout=timeout,
        )

    def attest(self, environment: Path, *, cwd: Path, timeout: float) -> dict:
        result = self.command(
            [str(environment / "bin/python"), "-I", "-B", "-c", ATTEST_ENVIRONMENT],
            cwd=cwd,
            timeout=timeout,
        )
        return json.loads(result.stdout)
