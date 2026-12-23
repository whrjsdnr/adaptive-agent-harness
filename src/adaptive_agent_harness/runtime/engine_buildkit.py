"""Bounded local Engine BuildKit v2 upload; no Buildx install or legacy fallback."""

import hashlib
import http.client
import io
import json
import re
import socket
import tarfile
import time
from pathlib import Path
from threading import Timer
from urllib.parse import urlencode

from adaptive_agent_harness.runtime.docker import CommandResult, RuntimeFailure
from adaptive_agent_harness.runtime.managed import ManagedDockerCLI


def context_tar(root: Path) -> bytes:
    """Builder-verified fixed files only; never add .env or walk an arbitrary cwd."""
    manifest = json.loads((root / "manifest.json").read_bytes())
    allowed = {row["path"] for row in manifest["files"]} | {"manifest.json"}
    buffer = io.BytesIO()
    from adaptive_agent_harness.harness._utils import read_regular

    with tarfile.open(fileobj=buffer, mode="w") as archive:
        total = 0
        for name in sorted(allowed):
            path = Path(name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("BUILDKIT_CONTEXT_PATH_INVALID")
            raw, mode = read_regular(root, name, 16 * 1024**2)
            total += len(raw)
            if total > 64 * 1024**2:
                raise ValueError("BUILDKIT_CONTEXT_TOO_LARGE")
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(raw), mode & 0o777
            archive.addfile(member, io.BytesIO(raw))
    return buffer.getvalue()


def build_request(root: Path, tag: str, platform: str) -> tuple[str, bytes]:
    if not re.fullmatch(r"aah-phase12-[0-9a-f-]{36}:trial", tag):
        raise ValueError("BUILDKIT_TAG_SCOPE_INVALID")
    if platform not in ("linux/amd64", "linux/arm64"):
        raise ValueError("BUILDKIT_PLATFORM_UNVERIFIED")
    query = urlencode(
        {
            "version": "2",
            "t": tag,
            "platform": platform,
            "pull": "0",
            "networkmode": "none",
            "rm": "1",
            "forcerm": "1",
        }
    )
    return "/v1.52/build?" + query, context_tar(root)


class EngineBuildKitDockerCLI(ManagedDockerCLI):
    """Retain all Managed build/source/image gates; replace only CLI build transport."""

    def command(self, args, *, cwd, timeout=10, limit=1048576, allow_nonzero=False):
        deadline = getattr(self, "operation_deadline", None)
        if deadline is not None:
            # Attached output must survive the run deadline until bounded cleanup.
            grace = 5 if args[:2] == ["start", "--attach"] else 0
            timeout = min(timeout, deadline - time.monotonic() + grace)
            if timeout <= 0:
                raise RuntimeFailure("COMMAND_TIMEOUT", "operation deadline exhausted")
        if not args or args[0] != "build":
            return super().command(
                args, cwd=cwd, timeout=timeout, limit=limit, allow_nonzero=allow_nonzero
            )
        self.approval.require_current()
        if "--network" not in args or args[args.index("--network") + 1] != "none":
            raise ValueError("BUILDKIT_NETWORK_DENIED_REQUIRED")
        tag = args[args.index("--tag") + 1]
        platform = args[args.index("--platform") + 1]
        route, body = build_request(cwd, tag, platform)
        connection = http.client.HTTPConnection("localhost", timeout=timeout)
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stream.settimeout(timeout)

        def cancel():
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = Timer(timeout, cancel)
        timer.daemon = True
        timer.start()
        try:
            stream.connect(self.endpoint.removeprefix("unix://"))
            connection.sock = stream
            connection.request(
                "POST", route, body=body, headers={"Content-Type": "application/x-tar"}
            )
            response = connection.getresponse()
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise RuntimeFailure("BUILDKIT_RESPONSE_LIMIT", "bounded build output exceeded")
            if response.status != 200:
                raise RuntimeFailure("BUILDKIT_HTTP_ERROR", str(response.status))
            for line in raw.splitlines():
                item = json.loads(line)
                if item.get("error") or item.get("errorDetail"):
                    raise RuntimeFailure("BUILDKIT_BUILD_FAILED", "Engine reported build failure")
            self.last_build = {
                "transport": "ENGINE_BUILDKIT_V2",
                "http_status": response.status,
                "context_sha256": hashlib.sha256(body).hexdigest(),
                "response_sha256": hashlib.sha256(raw).hexdigest(),
            }
            return CommandResult(raw, b"")
        except (OSError, http.client.HTTPException) as exc:
            raise RuntimeFailure("BUILDKIT_TRANSPORT_FAILED", type(exc).__name__) from exc
        finally:
            timer.cancel()
            connection.close()
            stream.close()
