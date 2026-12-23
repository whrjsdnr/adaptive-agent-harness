"""Approval-bound, model-free kernel probe. Never runs on import.

Run only inside the reviewed transient delegated service. The separate 64MiB
OOM case is a test fixture, never a lower limit or fallback for the Laya Worker.
"""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).absolute().parents[2] / "src"))

from adaptive_agent_harness.advisor.personal_memory import PersonalMemoryCgroup
from adaptive_agent_harness.advisor.worker_files import implementation_hash
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors

ROOT = Path("/sys/fs/cgroup")
SMALL_LIMIT = 64 * 1024**2
SERVICE_LIMIT = 256 * 1024**2
CHILD = """
import os, resource, sys
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
if sys.stdin.buffer.read(1) != b'1':
    sys.exit(2)
if sys.argv[1] == 'benign':
    payload = bytearray(8 * 1024**2)
    for i in range(0, len(payload), 4096):
        payload[i] = 1
    sys.stdout.buffer.write(b'R')
    sys.stdout.buffer.flush()
    sys.stdin.buffer.read(1)
else:
    chunks = []
    for i in range(96):
        block = bytearray(1024**2)
        for offset in range(0, len(block), 4096):
            block[offset] = 1
        chunks.append(block)
"""


class FixtureMemoryCgroup(PersonalMemoryCgroup):
    def __init__(self, parent, request_id, *, oom):
        super().__init__(parent, request_id)
        self.oom = oom

    def create(self):
        super().create()
        if self.oom:
            self._write("memory.max", SMALL_LIMIT)
            if self._read("memory.max") != str(SMALL_LIMIT):
                raise ValueError("FIXTURE_LIMIT_NOT_APPLIED")

    def attach(self, pid):
        if not self.oom:
            return super().attach(pid)
        if not self.verified or pid <= 0:
            raise ValueError("FIXTURE_NOT_READY")
        self._write("cgroup.procs", pid)
        if str(pid) not in self._read("cgroup.procs").split() or self._read("memory.max") != str(
            SMALL_LIMIT
        ):
            raise ValueError("FIXTURE_ATTACH_FAILED")


def run_case(parent, request_id, *, oom):
    group = FixtureMemoryCgroup(parent, request_id, oom=oom)
    process = None
    result = {"kind": "OOM_64MIB" if oom else "BENIGN_2GIB_READBACK", "status": "FAILED"}
    try:
        group.create()
        result["before"] = group.before
        result["memory_max_bytes"] = int(group._read("memory.max"))
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", "-c", CHILD, "oom" if oom else "benign"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            cwd="/",
            start_new_session=True,
        )
        group.attach(process.pid)
        actual = Path(f"/proc/{process.pid}/cgroup").read_text().strip()
        expected = "0::/" + str((parent / group.name).relative_to(ROOT))
        if actual != expected:
            raise ValueError("FIXTURE_MEMBERSHIP_MISMATCH")
        result["membership_verified"] = True
        process.stdin.write(b"1")
        process.stdin.flush()
        if not oom:
            if process.stdout.read(1) != b"R":
                raise ValueError("FIXTURE_CHILD_NOT_READY")
            result["during"] = group.snapshot()
            if result["during"]["current_bytes"] <= 0:
                raise ValueError("FIXTURE_MEMORY_NOT_ACCOUNTED")
            process.stdin.write(b"1")
            process.stdin.flush()
        process.stdin.close()
        result["exit_code"] = process.wait(timeout=5)
        result["after"] = group.snapshot()
        killed = result["after"]["events"]["oom_kill"] > group.before["events"]["oom_kill"]
        if (oom and (not killed or process.returncode != -signal.SIGKILL)) or (
            not oom and (killed or process.returncode != 0)
        ):
            raise ValueError("FIXTURE_UNEXPECTED_EXIT_OR_OOM")
        result["oom_observed"] = killed
        result["status"] = "PASS"
    except Exception:
        # No arbitrary exception text, credentials or full child output retained.
        result["error"] = "KERNEL_FIXTURE_FAILED"
    finally:
        deadline = time.monotonic() + 5
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                result["status"] = "FAILED"
            for stream in (process.stdin, process.stdout):
                stream.close()
        result["cleanup_verified"] = group.cleanup(deadline=deadline)
        if not result["cleanup_verified"]:
            result["status"] = "FAILED"
    return result


def main(review_path, approval_path, oom_approval_path):
    raw = Path(review_path).read_bytes()
    review = json.loads(raw)
    scope = review["fixture_scope"]
    approval = IntegrationApproval.model_validate_json(Path(approval_path).read_bytes())
    approval.require(
        IntegrationAction.TOOL,
        content_hash({"fixture_scope": scope, "operation": "BENIGN_2GIB_READBACK_ONCE"}),
    )
    oom_approval = IntegrationApproval.model_validate_json(Path(oom_approval_path).read_bytes())
    oom_approval.require(
        IntegrationAction.TOOL,
        content_hash({"fixture_scope": scope, "operation": "OOM_64MIB_ONCE"}),
    )
    review_sha = hashlib.sha256(raw).hexdigest()
    if (
        approval.review_sha256 != review_sha
        or oom_approval.review_sha256 != review_sha
        or approval.approval_id == oom_approval.approval_id
    ):
        raise ValueError("FIXTURE_REVIEW_SHA_MISMATCH")
    expires = datetime.fromisoformat(review["expires_at"])
    if (
        datetime.now(UTC) >= expires
        or approval.expires_at > expires
        or oom_approval.expires_at > expires
    ):
        raise ValueError("FIXTURE_REVIEW_EXPIRED_OR_APPROVAL_TOO_LONG")
    identifiers = {
        item["operation"]: item["approval_id_proposal"]
        for item in review["required_tool_approvals"]
    }
    if (
        str(approval.approval_id) != identifiers["BENIGN_2GIB_READBACK_ONCE"]
        or str(oom_approval.approval_id) != identifiers["OOM_64MIB_ONCE"]
    ):
        raise ValueError("FIXTURE_APPROVAL_ID_MISMATCH")
    if scope["source_sha256"] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        raise ValueError("FIXTURE_IMPLEMENTATION_CHANGED")
    if scope["worker_implementation_sha256"] != implementation_hash():
        raise ValueError("FIXTURE_WORKER_IMPLEMENTATION_CHANGED")
    if scope["python_sha256"] != hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest():
        raise ValueError("FIXTURE_PYTHON_CHANGED")
    if scope["limits_bytes"] != [2147483648, SMALL_LIMIT] or scope["max_runs"] != 1:
        raise ValueError("FIXTURE_SCOPE_CHANGED")
    parent, output = Path(scope["cgroup_parent"]), Path(scope["output_root"])
    for p in (parent, output):
        no_symlink_ancestors(p)
    info = output.parent.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("FIXTURE_PRIVATE_OUTPUT_REQUIRED")
    expected = "0::/" + str((parent / "supervisor").relative_to(ROOT))
    if os.getuid() != 1000 or Path("/proc/self/cgroup").read_text().strip() != expected:
        raise ValueError("FIXTURE_DELEGATED_SERVICE_REQUIRED")
    if (
        int((parent / "memory.max").read_text()) != SERVICE_LIMIT
        or (parent / "memory.swap.max").read_text().strip() != "0"
        or (parent / "memory.oom.group").read_text().strip() != "0"
    ):
        raise ValueError("FIXTURE_SERVICE_LIMIT_MISMATCH")
    quota, period = (parent / "cpu.max").read_text().split()
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    if (
        quota == "max"
        or int(quota) != int(period)
        or (parent / "pids.max").read_text().strip() != "16"
        or status["NoNewPrivs"].strip() != "1"
        or int(status["CapEff"].strip(), 16) != 0
        or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}
    ):
        raise ValueError("FIXTURE_SERVICE_ISOLATION_MISMATCH")
    if output.exists():
        raise ValueError("FIXTURE_ALREADY_ATTEMPTED")
    output.mkdir(mode=0o700)
    (output / "execution.once").write_text(
        json.dumps(
            {
                "review_sha256": review_sha,
                "benign_approval_id": str(approval.approval_id),
                "oom_approval_id": str(oom_approval.approval_id),
            }
        )
    )
    results = []
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError()))
    signal.alarm(20)
    try:
        for index, oom in enumerate((False, True)):
            identifier = UUID(scope["case_ids"][index])
            result = run_case(parent, identifier, oom=oom)
            results.append(result)
            (output / "receipt.json").write_text(json.dumps({"cases": results}, indent=2) + "\n")
            if result["status"] != "PASS":
                return 1
        return 0
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
