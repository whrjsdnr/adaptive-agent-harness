"""R1 context for the existing Vision host dispatcher; no Docker calls here."""

import json
import os
import platform
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.vision_standalone_review import (
    IMAGE,
    LOCK_SHA256,
    digest,
    execution_command,
    verify_tree,
)
from adaptive_agent_harness.runtime.edge_validation import (
    COUNTERS,
    EdgeValidationAuthority,
    EdgeValidationSessionPolicy,
)
from adaptive_agent_harness.runtime.managed import implementation_hash


def edge_command(scope, phase, ram_bytes):
    if ram_bytes not in (2 * 1024**3, 3 * 1024**3):
        raise ValueError("EDGE_RAM_OUT_OF_SCOPE")
    argv = execution_command(scope, phase)
    argv[1:1] = ["--cgroupns", "private"]
    argv[1:1] = ["--pull", "never"]
    for flag in ("--memory", "--memory-swap"):
        argv[argv.index(flag) + 1] = str(ram_bytes)
    argv[1:1] = ["--env", "LD_LIBRARY_PATH=" + scope["library_search_path"]]
    return argv


class EdgeDispatchContext:
    policy_type = EdgeValidationSessionPolicy
    protocol = "PHASE17_R1_VISION_VALIDATION_V1"
    counters = COUNTERS
    authority_class = EdgeValidationAuthority

    def __init__(self, path, review_sha256, operation, authorization):
        self.path = Path(path).absolute()
        no_symlink_ancestors(self.path)
        self.review_sha256 = review_sha256
        self.operation = operation
        self.authorization = Path(authorization).absolute()
        if operation not in self.counters:
            raise ValueError("EDGE_OPERATION_INVALID")
        self.review = json.loads(self.path.read_bytes())
        self.ram_bytes = 3 * 1024**3

    @classmethod
    def from_environment(cls):
        if os.environ.get("AAH_CWD_RECOVERY"):
            raise ValueError("EDGE_LEGACY_REVISION_ENV_FORBIDDEN")
        path = Path(os.environ["AAH_EDGE_REVIEW_PATH"])
        if json.loads(path.read_bytes())["scope"]["protocol"] == "PHASE17_R2_SCHEDULER_STOP_V1":
            from adaptive_agent_harness.porting.scheduler_lifecycle import LifecycleDispatchContext

            cls = LifecycleDispatchContext
        elif (
            json.loads(path.read_bytes())["scope"]["protocol"]
            == "PHASE17_R4_MID_PROCESSING_STOP_V1"
        ):
            from adaptive_agent_harness.porting.mid_processing import MidProcessingDispatchContext

            cls = MidProcessingDispatchContext
        return cls(
            os.environ["AAH_EDGE_REVIEW_PATH"],
            os.environ["AAH_EDGE_REVIEW_SHA256"],
            os.environ["AAH_EDGE_OPERATION"],
            os.environ["AAH_EDGE_AUTHORIZATION"],
        )

    def authority_type(self):
        context = self

        class BoundEdgeAuthority(context.authority_class):
            def __init__(self, path, policy, *, create=False):
                authorization = json.loads(context.authorization.read_bytes())
                super().__init__(
                    path,
                    policy,
                    create=create,
                    scope=context.review["scope"],
                    grants=authorization["grants"],
                )

            def reserve_phase(self, phase, *, rationale, revision_sha256):
                if phase != ("probe" if context.operation == "probe" else "agent"):
                    raise ValueError("EDGE_DISPATCH_PHASE_MISMATCH")
                return self.reserve_operation(
                    context.operation, rationale=rationale, revision_sha256=revision_sha256
                )

        return BoundEdgeAuthority

    def validate(self, path, expected, *, fresh=True):
        if Path(path).absolute() != self.path or expected != self.review_sha256:
            raise ValueError("EDGE_REVIEW_IDENTITY_CHANGED")
        if digest(self.path.read_bytes()) != expected:
            raise ValueError("EDGE_REVIEW_HASH_CHANGED")
        review = json.loads(self.path.read_bytes())
        s = review["scope"]
        if (
            sys.version_info[:2] != (3, 12)
            or sys.platform != "linux"
            or platform.machine().lower() not in {"x86_64", "amd64"}
        ):
            raise ValueError("EDGE_HOST_PYTHON_ABI_UNSUPPORTED")
        for tool in s["local_tools"].values():
            resolved = Path(tool["dispatch_path"]).resolve(strict=True)
            no_symlink_ancestors(resolved)
            if (
                str(resolved) != tool["resolved_path"]
                or digest(resolved.read_bytes()) != tool["sha256"]
            ):
                raise ValueError("EDGE_LOCAL_TOOL_CHANGED")
        dimensions = {
            "CORE_FIT",
            "DATA_FIT",
            "ABI_FIT",
            "RESOURCE_FIT",
            "RUNTIME_FIT",
            "PORTABILITY_FIT",
        }
        if set(s["compatibility"]) != dimensions or any(
            item["verdict"] == "INCOMPATIBLE" for item in s["compatibility"].values()
        ):
            raise ValueError("EDGE_INCOMPATIBLE_EXECUTION_FORBIDDEN")
        if review.get("execution_ready") is not True:
            raise ValueError("EDGE_EXECUTION_ADAPTER_NOT_READY")
        if (
            s["protocol"] != self.protocol
            or s["image_id"] != IMAGE
            or s["static_lock_sha256"] != LOCK_SHA256
            or s["session_seconds"] != 28800
            or s["operation_counters"] != self.counters
            or s["downloads"] != 0
            or s["installations"] != 0
            or s["image_operations"] != 0
            or s["resources"]
            != {"cpu_cores": 2, "ram_bytes": 3 * 1024**3, "pids": 128, "network": "none"}
            or s["implementation_sha256"] != implementation_hash()
        ):
            raise ValueError("EDGE_EXECUTION_SCOPE_CHANGED")
        if datetime.now(UTC) >= datetime.fromisoformat(s["expires_at"]):
            raise ValueError("EDGE_REVIEW_EXPIRED")
        if fresh and Path(s["execution_root"]).exists():
            raise ValueError("EDGE_SESSION_ROOT_ALREADY_EXISTS")
        for name, expected_hash in review["bound_files"].items():
            no_symlink_ancestors(Path(name))
            if digest(Path(name).read_bytes()) != expected_hash:
                raise ValueError("EDGE_BOUND_INPUT_CHANGED")
        verify_tree(Path(s["runtime_root"]), review["runtime_manifest"])
        verify_tree(Path(s["support_root"]), review["support_manifest"])
        if content_hash(s) != review["environment_sha256"]:
            raise ValueError("EDGE_ENVIRONMENT_CHANGED")
        commands = {
            "probe": edge_command(s, "probe", 3 * 1024**3),
            "agent": edge_command(s, "agent", 3 * 1024**3),
            "adapted": edge_command(s, "agent", 2 * 1024**3),
        }
        if self.protocol in {"PHASE17_R2_SCHEDULER_STOP_V1", "PHASE17_R4_MID_PROCESSING_STOP_V1"}:
            commands.pop("adapted")
        if self.protocol == "PHASE17_R4_MID_PROCESSING_STOP_V1":
            commands.pop("probe")
        if commands != review["commands"]:
            raise ValueError("EDGE_COMMAND_CHANGED")
        if self.operation == "benchmark":
            ledger = Path(s["ledger_path"])
            if not ledger.is_file():
                raise ValueError("EDGE_BASELINE_REQUIRED")
            # Authority checks the chain and pending/expiry again before reserve.
            with sqlite3.connect("file:" + str(ledger) + "?mode=ro", uri=True) as db:
                events = [
                    json.loads(r[0]) for r in db.execute("SELECT payload FROM events ORDER BY seq")
                ]
            index = sum(e["kind"] == "RESERVE" and e["phase"] == "benchmark" for e in events)
            from adaptive_agent_harness.benchmark.paired import schedule

            if index >= 22:
                raise ValueError("EDGE_BENCHMARK_EXHAUSTED")
            from adaptive_agent_harness.porting.edge_validation_results import require_candidate

            require_candidate(Path(s["execution_root"]), review)
            self.ram_bytes = 3 * 1024**3 if schedule(5)[index][0] == "A" else 2 * 1024**3
        view = dict(review)
        if self.protocol == "PHASE17_R4_MID_PROCESSING_STOP_V1":
            view["commands"] = {"agent": commands["agent"]}
            return view
        view["commands"] = {
            "probe": commands["probe"],
            "agent": commands["agent" if self.ram_bytes == 3 * 1024**3 else "adapted"],
        }
        return view
