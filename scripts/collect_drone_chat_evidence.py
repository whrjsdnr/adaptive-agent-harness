"""Offline provenance and SVG assets from recorded source/PTY evidence only."""

import hashlib
import html
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REF = json.loads((ROOT / "artifacts/phase20-real-drone-integration/run-reference.json").read_text())
RUN = Path(REF["run_root"])
CHAT = ROOT / "artifacts/phase20a-chat-first-20261102"
NOW = datetime.now(UTC).isoformat()


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest()


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("x") as out:
        json.dump(value, out, ensure_ascii=False, indent=2)


def svg(path, title, lines):
    height = 130 + 50 * len(lines)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="{height}">',
        f'<rect width="1400" height="{height}" fill="#0B1220"/>',
        f'<text x="35" y="40" fill="#52E0BD" font-family="sans-serif" font-size="24">{html.escape(title)}</text>',
    ]
    for i, line in enumerate(lines):
        y = 70 + 50 * i
        parts += [
            f'<rect x="30" y="{y}" width="1340" height="40" rx="5" fill="#172438"/>',
            f'<text x="45" y="{y + 27}" fill="#F1F5F9" font-family="sans-serif" font-size="18">{html.escape(line)}</text>',
        ]
    parts += [
        f'<text x="35" y="{height - 15}" fill="#9FB1C8" font-family="sans-serif" font-size="12">{html.escape(REF["run_id"] + " | " + NOW + " | STATIC EVIDENCE; NO AGENT LIVE")}</text>',
        "</svg>",
    ]
    with path.open("x") as out:
        out.write("\n".join(parts))


def main():
    before = json.loads((RUN / "manifests/source-before.json").read_text())
    original = Path(before["root"])
    actual = {}
    for folder, directories, files in os.walk(original, followlinks=False):
        for name in sorted(directories + files):
            path = Path(folder) / name
            info = path.lstat()
            row = dict(
                mode=stat.S_IMODE(info.st_mode),
                uid=info.st_uid,
                gid=info.st_gid,
                nlink=info.st_nlink,
            )
            if stat.S_ISREG(info.st_mode):
                row.update(kind="regular", bytes=info.st_size, sha256=sha(path))
            elif stat.S_ISDIR(info.st_mode):
                row.update(kind="directory")
            elif stat.S_ISLNK(info.st_mode):
                row.update(kind="symlink", target=os.readlink(path))
            else:
                row.update(kind="special")
            actual[path.relative_to(original).as_posix()] = row
    changed = sorted(
        k for k in set(actual) | set(before["entries"]) if actual.get(k) != before["entries"].get(k)
    )
    save(
        RUN / "manifests/source-preservation-final.json",
        {
            "at": NOW,
            "run_id": REF["run_id"],
            "changed": changed,
            "regular_files": sum(v["kind"] == "regular" for v in actual.values()),
            "all_metadata_and_sha_match": not changed,
        },
    )
    assert not changed, changed[:5]
    diagrams = {
        "aah-architecture": [
            "Terminal Chat / 9 project menus [OFFLINE TESTED]",
            "Local rule router -> existing 14-tool registry [ALLOWLIST]",
            "AgentAnalyzer -> Requirements -> Compatibility [STATIC; target fit UNKNOWN]",
            "Harness Generator / Resolver / Porting Manager [REUSED; preparation BLOCKED]",
            "Scheduler -> Runtime -> Collector [NO NEW LIVE; historical x86 evidence separate]",
            "TaskHistory -> private SQLite / hash-bound evidence [RESTORE TESTED]",
        ],
        "harness-generation": [
            "Original drone source [READ ONLY; 471 Python files analyzed]",
            "Requirements and 9 direct dependency declarations [STATIC]",
            "Local resource simulation [NOT A REAL DRONE PROFILE]",
            "Compatibility evidence [UNKNOWN preserved]",
            "Image digest / argv / dependency lock / writable paths [MISSING CONFIRMATION]",
            "Generated runnable Harness [BLOCKED; no fabricated Runtime image]",
        ],
        "drone-vision-source": [
            "Gazebo Harmonic ARM64 snapshot [SOURCE PRESENT; NOT RUN HERE]",
            "Gazebo Transport camera -> GCV1 SSH stream [IMPLEMENTED SOURCE]",
            "camera_bridge: JPEG decode -> BGR latest-frame queue [IMPLEMENTED SOURCE]",
            "legacy Analyzer: YOLO person / pose / PPE / fire-smoke [IMPLEMENTED; inference UNTESTED]",
            "Incident Agent -> SQLite / JSONL [OFFLINE SOURCE; flight commands denied]",
            "ROS 2 Image / CameraInfo / DDS path [UNVERIFIED; NOT THE IMPLEMENTED CAMERA PATH]",
        ],
        "hardware-compatibility": [
            "Original development hardware: Mac M4 Pro / 24 GB [DOCUMENTED]",
            "Original Gazebo VM: Ubuntu ARM64 / 4 vCPU [DOCUMENTED]",
            "Future target: Starling 2 Max / VOXL2 [DECLARED; actual device UNKNOWN]",
            "Current AAH host: local RESOURCE_SIMULATION [OBSERVED; no device equivalence]",
            "OS / architecture / available RAM / SDK / camera contract [TARGET CONFIRMATION REQUIRED]",
            "Hardware suitability / six-dimensional deployment acceptance [UNKNOWN]",
        ],
        "scheduler-runtime-collector": [
            "Chat creates a static, source-bound workflow [OFFLINE TESTED]",
            "Exact review -> local terminal confirmation -> existing permission API [TESTED]",
            "Task parent / child / dependency -> recorded BLOCKED or completion [TESTED]",
            "Future DEV_TEST authority -> Scheduler -> Runtime [NOT EXECUTED]",
            "Future actual outputs -> Collector schema -> Receipt / Audit [NOT EXECUTED]",
            "Recorded checkpoint is not evidence of process liveness or resource release",
        ],
        "audit-recovery": [
            "Operator selects one project / source; prompt cannot replace tool paths",
            "Frozen review binds source / project / policy / tool list / expiry",
            "Backend tool intent and exact result evidence persisted in TaskHistory",
            "Project-local conversation and approval references stored in SQLite",
            "Independent Python restore verifies evidence SHA [TESTED]",
            "Failed / BLOCKED tasks do not auto-resume or become Runtime success",
        ],
    }
    for name, lines in diagrams.items():
        svg(RUN / f"diagrams/{name}.svg", name.replace("-", " ").title(), lines)
    for size in ("80x24", "120x35"):
        source = CHAT / f"pty-final/{size}/chat-first.txt"
        svg(
            RUN / f"screenshots/chat-{size}-transcript.svg",
            f"Actual PTY cells {size} — transcript rendering, not pixel screenshot",
            source.read_text().splitlines(),
        )
    save(
        RUN / "metrics/drone-live-metrics.json",
        {
            "scope": "NO_NEW_LIVE",
            "run_id": REF["run_id"],
            **{
                k: None
                for k in (
                    "simulation_fps",
                    "ros_header_fps",
                    "host_receive_fps",
                    "agent_inference_fps",
                    "e2e_latency_ms",
                    "frame_drop",
                    "cpu_usage",
                    "ram_peak",
                    "gpu_usage",
                    "startup_time",
                    "stop_latency",
                    "resource_release_time",
                    "oom",
                    "timeout",
                )
            },
            "unknown_reason": "Drone Agent/Gazebo Runtime not authorized or executed",
        },
    )
    save(
        RUN / "manifests/presentation-assets.json",
        {
            "run_id": REF["run_id"],
            "at": NOW,
            "assets": [
                {
                    "path": str(p.relative_to(RUN)),
                    "sha256": sha(p),
                    "scope": "STATIC_SOURCE_OR_ACTUAL_PTY_CELLS",
                    "source": str(CHAT.relative_to(ROOT)),
                    "pixel_capture": False,
                }
                for p in sorted(RUN.rglob("*.svg"))
            ],
            "camera_frames": "NOT_CAPTURED",
            "inference_outputs": "NOT_EXECUTED",
            "performance_charts": "NOT_GENERATED_WITHOUT_MEASUREMENTS",
        },
    )
    print("Original source preserved; 6 diagrams and 2 actual PTY transcript visualizations saved")


if __name__ == "__main__":
    main()
