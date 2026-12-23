"""Approved-only integrated ABI/real-Agent entrypoint; import has no execution effects."""

import base64
import hashlib
import importlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(stage, command, operation):
    begin = time.monotonic()
    try:
        result = operation()
    except Exception as exc:
        print(
            json.dumps(
                {
                    "stage": stage,
                    "command": command,
                    "exit_code": 1,
                    "seconds": time.monotonic() - begin,
                    "error": str(exc),
                    "status": "FAILED",
                }
            ),
            flush=True,
        )
        raise
    raw = json.dumps(result, sort_keys=True, allow_nan=False)
    print(
        json.dumps(
            {
                "stage": stage,
                "command": command,
                "exit_code": 0,
                "seconds": time.monotonic() - begin,
                "result": result,
                "output_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                "status": "PASS",
            }
        ),
        flush=True,
    )
    return result


def check_files(root, files):
    for name, row in files.items():
        path = root / name
        info = path.lstat()
        if (
            path.is_symlink()
            or not path.is_file()
            or info.st_nlink != 1
            or info.st_size != row["bytes"]
            or sha(path) != row["sha256"]
        ):
            raise ValueError("VISION_GUEST_FILE_CHANGED:" + name)
    return {"files": len(files)}


def load_helper(path, expected_sha):
    import importlib.util

    if path.is_symlink() or not path.is_file() or sha(path) != expected_sha:
        raise ValueError("VISION_SUPPORT_HELPER_CHANGED")
    spec = importlib.util.spec_from_file_location("vision_probe_helpers", path)
    if spec is None or spec.loader is None:
        raise ValueError("VISION_SUPPORT_HELPER_LOADER")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mounts(plan):
    from adaptive_agent_harness.contracts.vision_input import camera_guest_ids

    # Reuse the tested kernel mountinfo parser; never infer flags from Docker argv.
    mount_record = load_helper(
        Path(plan.get("mount_helper_path", "/opt/vision-support/vision_dependency_guest.py")),
        plan["mount_helper_sha256"],
    ).mount_record

    raw = Path("/proc/self/mountinfo").read_text()
    work = mount_record(raw, "/work")
    runtime = mount_record(raw, "/opt/vision-runtime")
    if "noexec" not in work["flags"] or "ro" not in runtime["mount_options"].split(","):
        raise ValueError("VISION_MOUNT_POLICY")
    if "noexec" in runtime["mount_options"].split(",") or (
        os.getuid(),
        os.getgid(),
    ) != camera_guest_ids(plan):
        raise ValueError("VISION_NATIVE_EXECUTION_BOUNDARY")
    if os.environ.get("PYTHONSAFEPATH") != "1" or sys.version_info[:2] != (3, 12):
        raise ValueError("VISION_PYTHON_BOUNDARY")
    if "file_agent" in plan:
        from adaptive_agent_harness.contracts.vision_input import camera_file_agent

        targets = ["/opt/agent-runtime", "/opt/agent"]
        if camera_file_agent(plan).binding.model_files:
            targets.append("/opt/agent/models")
        for target in targets:
            extra = mount_record(raw, target)
            if "ro" not in extra["flags"] or (
                target == "/opt/agent-runtime" and "noexec" in extra["flags"]
            ):
                raise ValueError("VISION_FILE_AGENT_READONLY_MOUNT")
        for target in plan.get("native_absent_search_paths", []):
            path = Path(target)
            resolved = path.resolve(strict=False)
            if (
                path.exists()
                or path.is_symlink()
                or "ro" not in mount_record(raw, str(resolved))["flags"]
            ):
                raise ValueError("VISION_NATIVE_SEARCH_ABSENCE_OR_RO_FAILED")
    if plan.get("qemu_runtime") is not None:
        import platform

        from adaptive_agent_harness.runtime.child_measurement import (
            agent_execution_argv,
            verify_qemu_child_files,
        )

        agent_execution_argv(plan)
        verify_qemu_child_files(plan)
        emulator = mount_record(raw, plan["qemu_runtime"]["emulator"])
        libraries = mount_record(raw, plan["qemu_runtime"]["system_library_path"])
        if (
            platform.machine() != "aarch64"
            or sys.version_info[:3] != (3, 12, 15)
            or "ro" not in emulator["flags"]
            or "noexec" in emulator["flags"]
            or "ro" not in mount_record(raw, "/")["flags"]
            or "ro" not in libraries["flags"]
            or "noexec" in libraries["flags"]
            or not {"rw", "noexec", "nosuid", "nodev"}.issubset(work["flags"])
            or "ro" not in runtime["flags"]
            or "noexec" in runtime["flags"]
        ):
            raise ValueError("VISION_QEMU_MOUNT_OR_PYTHON_BOUNDARY")
    return {"work": work, "runtime": runtime, "python": list(sys.version_info[:3])}


def versions(plan):
    if "file_agent" in plan:
        from adaptive_agent_harness.runtime.vision_camera import verify_runtime_versions

        return verify_runtime_versions(plan["file_agent"])
    result = {}
    for name, expected in plan["versions"].items():
        actual = importlib.metadata.version(name)
        if actual != expected:
            raise ValueError("VISION_EXACT_VERSION:" + name + ":" + actual)
        result[name] = actual
    for name in (
        "numpy",
        "cv2",
        "pandas",
        "matplotlib",
        "pydantic",
        "pydantic_core",
        "contourpy",
        "cycler",
        "fontTools",
        "kiwisolver",
        "PIL.Image",
        "pyparsing",
        "dateutil",
        "pytz",
        "tzdata",
        "packaging",
    ):

        def import_module(name=name):
            module = importlib.import_module(name)
            return {"module": name, "path": module.__file__}

        record("import-" + name, ["python3.12-import", name], import_module)
    from adaptive_agent_harness.runtime.vision_camera import verify_runtime_versions

    record("strict-agent-pins", ["verify_runtime_versions"], verify_runtime_versions)
    return result


def native_loader(paths):
    import platform
    import struct

    results = []
    for name in paths:
        path = Path(name)
        commands = []
        arm64 = platform.machine() == "aarch64"
        if arm64:

            def header(path=path):
                with path.open("rb") as stream:
                    raw = stream.read(64)
                if (
                    len(raw) != 64
                    or raw[:6] != b"\x7fELF\x02\x01"
                    or struct.unpack_from("<H", raw, 18)[0] != 183
                ):
                    raise ValueError("VISION_ARM64_ELF_ARCHITECTURE")
                return {
                    "machine": 183,
                    "sha256": sha(path),
                    "scope": "HEADER_NOT_SYMBOL_VERIFICATION",
                }

            commands.append(record("native-header", ["read-ELF-header", str(path)], header))
        # ARM readelf/ldd would be foreign child execs; ctypes below loads in-process.
        for argv in (
            ()
            if arm64
            else (["/usr/bin/readelf", "-h", "-d", str(path)], ["/usr/bin/ldd", str(path)])
        ):
            started = time.monotonic()
            process = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
            evidence = {
                "argv": argv,
                "exit_code": process.returncode,
                "stdout": process.stdout,
                "stderr": process.stderr,
                "file_sha256": sha(path),
                "seconds": time.monotonic() - started,
                "stdout_sha256": hashlib.sha256(process.stdout.encode()).hexdigest(),
                "stderr_sha256": hashlib.sha256(process.stderr.encode()).hexdigest(),
            }
            commands.append(evidence)
            # Preserve every successful command even if a later library is missing.
            print(json.dumps({"stage": "native-command", **evidence}), flush=True)
            if process.returncode or "not found" in process.stdout:
                raise ValueError("VISION_NATIVE_LOADER:" + str(path))
        if not arm64 and (
            "ELF64" not in commands[0]["stdout"] or "X86-64" not in commands[0]["stdout"]
        ):
            raise ValueError("VISION_ELF_ARCHITECTURE")

        def dlopen(path=path):
            import ctypes

            handle = ctypes.CDLL(str(path), mode=os.RTLD_NOW | os.RTLD_LOCAL)
            return {"path": str(path), "sha256": sha(path), "mapped": bool(handle._handle)}

        mapped = record("native-dlopen", ["ctypes.CDLL", str(path)], dlopen)
        results.append({"path": str(path), "commands": commands, "dlopen": mapped})
    return results


def decode(plan):
    import cv2

    capture = cv2.VideoCapture(plan["input_path"], cv2.CAP_FFMPEG)
    try:
        if not capture.isOpened() or capture.getBackendName() != "FFMPEG":
            raise ValueError("VISION_FFMPEG_UNAVAILABLE")
        fps = capture.get(cv2.CAP_PROP_FPS)
        frames, pixels = 0, hashlib.sha256()
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if frame.shape != (288, 384, 3) or frames >= 120:
                raise ValueError("VISION_DECODE_SHAPE_OR_COUNT")
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            if not (cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR) == frame).all():
                raise ValueError("VISION_RGB_BGR")
            pixels.update(frame.tobytes())
            frames += 1
        if frames != 120 or abs(fps - 30) > 0.001:
            raise ValueError("VISION_DECODE_RATE_OR_FRAMES")
        if pixels.hexdigest() != plan["decoded_bgr_sha256"]:
            raise ValueError("VISION_DECODE_PIXELS_CHANGED")
        return {
            "frames": frames,
            "fps": fps,
            "width": 384,
            "height": 288,
            "BGR_sha256": pixels.hexdigest(),
            "backend": "FFMPEG",
        }
    finally:
        capture.release()


def schema():
    from pydantic import ValidationError

    from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy

    policy = VisionFilePolicy()
    serialized = policy.model_dump_json()
    VisionFilePolicy.model_validate_json(serialized)
    try:
        VisionFilePolicy(fps=0)
    except ValidationError as exc:
        return {
            "serialized": serialized,
            "invalid_rejected": True,
            "errors": exc.errors(include_url=False),
        }
    raise ValueError("VISION_SCHEMA_INVALID_ACCEPTED")


def agent(plan):
    from adaptive_agent_harness.porting.vision_results import (
        collect_integration_snapshot,
        collect_vision_result,
    )
    from adaptive_agent_harness.runtime.child_measurement import MeasuredChild, agent_execution_argv

    argv = agent_execution_argv(plan)
    output_contract = plan.get("output_contract", "MOG2_CSV_V1")
    if output_contract not in {"MOG2_CSV_V1", "INTEGRATION_JSON_V1"}:
        raise ValueError("VISION_UNKNOWN_OUTPUT_CONTRACT")
    integration = output_contract == "INTEGRATION_JSON_V1"
    if integration and (
        plan.get("agent_cwd") != "/opt/drone/project"
        or plan.get("integration_results_root") != "/opt/drone/project/diagnostics/integration_ui"
    ):
        raise ValueError("VISION_INTEGRATION_OUTPUT_BINDING_REQUIRED")
    log = Path("/work/agent.log")
    started = time.monotonic()
    with log.open("xb") as stream:
        if integration:
            process = MeasuredChild.from_agent_plan(
                plan,
                cwd=plan["agent_cwd"],
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        else:
            # Exact anchor used by the legacy sealed CWD-recovery adapter.
            # fmt: off
            process = MeasuredChild.from_agent_plan(
                plan, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
            )
            # fmt: on
        import signal

        previous_sigterm = signal.getsignal(signal.SIGTERM)

        def forward_sigterm(signum, _frame):
            delivered = process.signal_group(signum)
            record(
                "agent-sigterm",
                ["killpg", str(process.pid), "SIGTERM"],
                lambda: {"pid": process.pid, "delivered": delivered},
            )

        signal.signal(signal.SIGTERM, forward_sigterm)
        try:
            while process.poll() is None:
                total = sum(p.stat().st_size for p in Path("/work").rglob("*") if p.is_file())
                if integration:
                    for owned in (
                        plan["integration_results_root"],
                        "/opt/drone/project/data/offline_demo",
                    ):
                        total += sum(
                            p.lstat().st_size
                            for p in Path(owned).rglob("*")
                            if p.is_file() and not p.is_symlink()
                        )
                if time.monotonic() - started > 120 or total > 16 * 1024**2:
                    raise ValueError("VISION_AGENT_TIME_OR_STORAGE_LIMIT")
                time.sleep(0.05)
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)
            # Reap descendants even if the direct process already exited.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)
    record(
        "agent-process",
        argv,
        lambda: {
            "exit_code": process.returncode,
            "log_sha256": sha(log),
            "stdout_stderr": log.read_text(errors="replace")[:65536],
        },
    )
    if integration:
        runs = list(Path(plan["integration_results_root"]).iterdir())
        if len(runs) != 1 or not runs[0].is_dir() or runs[0].is_symlink():
            raise ValueError("VISION_REAL_RUN_COUNT")
        collected = collect_integration_snapshot(
            runs[0], exit_code=process.returncode, interrupted=process.returncode == -15
        )
        record("collector", ["collect_integration_snapshot", str(runs[0])], lambda: collected)
        return {
            "process_exit": process.returncode,
            "collector": collected,
            "child_measurement": process.measurement,
            "real_agent_executed": True,
            "real_model_inference_verified": False,
            "final_host_acceptance": "PENDING_EXECUTION_BINDING_DURABLE_RESTORE_AND_CLEANUP",
        }
    if process.returncode != 0:
        raise ValueError("VISION_REAL_AGENT_EXIT:" + str(process.returncode))
    runs = list(Path("/work/results/runs").iterdir())
    if len(runs) != 1 or not runs[0].is_dir():
        raise ValueError("VISION_REAL_RUN_COUNT")
    collected = collect_vision_result(
        runs[0],
        expected_video_sha256=plan["input_sha256"],
        expected_frames=120,
        columns={k: tuple(v) for k, v in plan["output_columns"].items()},
    )
    record("collector", ["collect_vision_result", str(runs[0])], lambda: collected)
    # Export bounded raw files via stdout, without host write mounts or docker cp.
    total = 0
    for path in sorted(Path("/work/results").rglob("*")):
        if path.is_dir():
            continue
        if path.is_symlink() or path.stat().st_nlink != 1:
            raise ValueError("VISION_OUTPUT_LINK")
        raw = path.read_bytes()
        total += len(raw)
        if total > 8 * 1024**2:
            raise ValueError("VISION_OUTPUT_BUDGET")
        print(
            json.dumps(
                {
                    "stage": "output-file",
                    "path": str(path.relative_to("/work/results")),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                    "base64": base64.b64encode(raw).decode(),
                }
            ),
            flush=True,
        )
    return {
        "process_exit": process.returncode,
        "collector": collected,
        "output_bytes": total,
        "real_agent_executed": True,
        "final_host_acceptance": "PENDING_DURABLE_RESTORE_AND_CLEANUP",
    }


def main():
    phase, source = sys.argv[1:]
    if phase not in {"probe", "agent"}:
        raise ValueError("VISION_PHASE_INVALID")
    plan = json.loads(Path(source).read_bytes())
    try:
        record(
            "runtime-bytes",
            ["verify-files"],
            lambda: check_files(Path("/opt/vision-runtime"), plan["runtime_files"]),
        )
        record(
            "agent-bytes",
            ["verify-files"],
            lambda: check_files(Path("/opt/agent"), plan["agent_files"]),
        )
        if sha(Path(plan["input_path"])) != plan["input_sha256"]:
            raise ValueError("VISION_INPUT_CHANGED")
        record("imports-mounts", ["python3.12", "import-and-mountinfo"], lambda: mounts(plan))
        record("versions", ["strict-14-and-support-versions"], lambda: versions(plan))
        record("dynamic-loader", ["native-loader"], lambda: native_loader(plan["native_paths"]))
        record("schema", ["pydantic-schema"], schema)
        record("decoder", ["cv2-FFMPEG-decode"], lambda: decode(plan))
        if phase == "agent":
            record("real-agent", plan["agent_argv"], lambda: agent(plan))
    finally:
        for path in Path("/work").iterdir():
            if path.name == "input":  # Nested read-only existing sealed AVI mount.
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        print(json.dumps({"stage": "guest-cleanup", "status": "PASS"}), flush=True)


if __name__ == "__main__":
    main()
