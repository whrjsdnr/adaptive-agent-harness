import csv
import hashlib
import json
import struct
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.llm.session import policy_hash

r = Path.cwd()
a = r / "artifacts/phase20a-chat-first-20261102"
ref = json.loads((r / "artifacts/phase20-real-drone-integration/run-reference.json").read_text())
run = Path(ref["run_root"])
now = datetime.now(UTC).isoformat()


def digest(p):
    return hashlib.file_digest(p.open("rb"), "sha256").hexdigest()


def save(p, x):
    with p.open("x") as f:
        json.dump(x, f, ensure_ascii=False, indent=2)


paths = [
    "src/adaptive_agent_harness/" + p
    for p in [
        "llm/project_chat.py",
        "llm/tools.py",
        "llm/orchestrator.py",
        "llm/session.py",
        "contracts/tui.py",
        "orchestration/tui_tasks.py",
        "storage/harness_state.py",
        "premium_console.py",
        "terminal_dashboard.py",
        "project_console.py",
        "terminal_io.py",
        "cli.py",
        "__main__.py",
    ]
]
code = {p: digest(r / p) for p in paths}
save(
    a / "implementation-manifest.json",
    {
        "files": code,
        "implementation_sha256": content_hash(code),
        "policy_sha256": policy_hash(),
        "git_head": "ee2af0376fea257efcde3e99c5fb2c854d737424",
        "git_worktree": "DIRTY_PRESERVED_NO_STAGE_COMMIT_PUSH",
        "at": now,
    },
)
original = Path(ref["agent_root"])
before = json.loads((run / "manifests/source-before.json").read_text())["entries"]
models = {p: v for p, v in before.items() if p.startswith("02_MODELS/") and p.endswith(".pt")}
save(
    run / "manifests/model-weights.json",
    {"scope": "STATIC_SHA_ONLY_NO_UNPICKLE_OR_INFERENCE", "files": models},
)
native = []
for p in sorted(original.rglob("*.so")):
    with p.open("rb") as f:
        h = f.read(20)
    native.append(
        {
            "file": str(p.relative_to(original)),
            "sha256": before[str(p.relative_to(original))]["sha256"],
            "elf_machine": struct.unpack("<H" if h[5] == 1 else ">H", h[18:20])[0]
            if h[:4] == b"\x7fELF"
            else None,
        }
    )
save(
    run / "manifests/gazebo-native-files.json",
    {"scope": "STATIC_ELF_HEADER_ONLY_NO_LOAD", "files": native},
)
save(
    run / "manifests/drone-hardware-declarations.json",
    {
        "status": "FUTURE_VENDOR_DECLARATION_NOT_DEVICE_BINDING",
        "source": "05_ENVIRONMENT/ENVIRONMENT_AND_HARDWARE.md",
        "candidate": "ModalAI Starling 2 Max / VOXL2 / QRB5165",
        "cpu_cores_declared": 8,
        "ram_nominal_declared": "8GB LPDDR5",
        "npu_nominal_declared": "15 TOPS",
        "camera_declared": ["dual IMX412", "dual AR0144"],
        "actual_device_verified": False,
        "actual_architecture": None,
        "actual_os": None,
        "actual_available_ram_bytes": None,
        "actual_storage_bytes": None,
        "power_thermal_budget": None,
    },
)
result = json.loads((a / "drone-chat-result-final.json").read_text())
steps = result["tools"]
with (run / "metrics/static-chat-workflow.csv").open("x") as f:
    w = csv.writer(f)
    w.writerow(["tool", "status", "reason", "scope"])
    w.writerows((t["tool"], t["status"], t.get("reason", ""), "STATIC_NOT_RUNTIME") for t in steps)
complete = sum(t["status"] == "STATIC_VERIFIED" for t in steps)
blocked = sum(t["status"] == "BLOCKED" for t in steps)
(run / "charts/static-workflow-outcomes.svg").write_text(
    f'''<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="370"><rect width="1200" height="370" fill="#0B1220"/><g font-family="sans-serif"><text x="35" y="45" fill="#F1F5F9" font-size="25">Drone Chat static workflow outcomes — n={len(steps)} planned tool steps</text><text x="35" y="100" fill="#9FB1C8" font-size="19">Static tool results: {complete}</text><rect x="270" y="75" width="{complete * 100}" height="40" fill="#52E0BD"/><text x="35" y="170" fill="#9FB1C8" font-size="19">Blocked / not run: {blocked}</text><rect x="270" y="145" width="{blocked * 100}" height="40" fill="#F0B45A"/><text x="35" y="245" fill="#F1F5F9" font-size="18">Counts are workflow records. No FPS, latency or inference performance was measured.</text><text x="35" y="290" fill="#9FB1C8" font-size="16">{ref["run_id"]} | Local x86 RESOURCE_SIMULATION, actual drone fit UNKNOWN</text><text x="35" y="325" fill="#9FB1C8" font-size="15">Source: drone-chat-result-final.json | Generated {now}</text></g></svg>'''
)
blockers = [
    "LINUX_RUNTIME_IMAGE_DIGEST_MISSING",
    "LINUX_DEPENDENCY_ARTIFACT_LOCK_MISSING",
    "ACTUAL_DRONE_HARDWARE_UNCONFIRMED",
    "WORLD_PLUGIN_PATH_UNSUPPORTED",
    "BUNDLED_GAZEBO_PLUGINS_AARCH64_NOT_CURRENT_X86",
    "REMOTE_GCV1_SSH_NOT_ALLOWED_BY_NETWORK_NONE",
    "AGENT_OUTPUT_AND_SIGTERM_REQUIRE_RUNTIME_VALIDATION",
    "CONDITIONAL_30_MINUTE_MEDIA_RETENTION_NOT_BOUND",
]
review = {
    "status": "BLOCKED_NOT_REQUESTED",
    "execution_authority": False,
    "phase": "20-A",
    "purpose": "Real drone Vision runtime preparation only",
    "implementation_sha256": content_hash(code),
    "policy_sha256": policy_hash(),
    "source_manifest_sha256": digest(run / "manifests/source-before.json"),
    "source_preservation_sha256": digest(run / "manifests/source-preservation-final.json"),
    "models_manifest_sha256": digest(run / "manifests/model-weights.json"),
    "image_digest": None,
    "dependency_lock": None,
    "live_argv": None,
    "live_mounts": None,
    "expires_at": None,
    "blockers": blockers,
    "live_runs": 0,
    "network_requests": 0,
    "installations": 0,
    "downloads": 0,
    "note": "Incomplete preparation bundle. This digest is not an executable approval request. No old Session or SHA grants authority.",
}
save(a / "execution-approval-request.json", review)
save(
    a / "review-digest.json",
    {
        "status": "BLOCKED_NOT_REQUESTED",
        "sha256": digest(a / "execution-approval-request.json"),
        "approval_expiry": None,
        "activation_allowed": False,
    },
)
print(
    json.dumps(
        {
            "implementation_sha256": content_hash(code),
            "blocked_review_sha256": digest(a / "execution-approval-request.json"),
            "native_plugins": len(native),
            "aarch64_plugins": sum(x["elf_machine"] == 183 for x in native),
        }
    )
)
