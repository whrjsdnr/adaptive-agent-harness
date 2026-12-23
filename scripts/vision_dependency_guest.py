"""Approved-only tmpfs dependencies and synthetic decoder probe, never Agent or Camera."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def output_columns_match(columns, binding):
    """The original analyzer returns tuples; a sealed JSON binding stores arrays."""
    return {name: list(fields) for name, fields in columns.items()} == binding["output_columns"]


def verify_probe_versions(modules, distribution):
    """Dependency/decoder probe only; full Agent pins remain in vision_camera.

    Pandas and matplotlib are required by the real Agent, not by this approved
    import/schema/decoder probe. Do not import or relax their Agent contracts.
    """
    from packaging.version import Version

    expected = {
        "cv2": "4.10.0",
        "numpy": "1.26.4",
        "pydantic": "2.13.5",
        "pydantic_core": "2.46.5",
    }
    observed = {name: module.__version__ for name, module in modules.items()}
    if observed.keys() != expected.keys():
        raise ValueError("VISION_PROBE_MODULE_SET")
    for name, version in expected.items():
        if Version(observed[name]) != Version(version):
            raise ValueError("VISION_DEPENDENCY_VERSION:" + name)
    if distribution != "4.10.0.84":
        raise ValueError("VISION_OPENCV_DISTRIBUTION_PIN")
    return {**observed, "opencv_distribution": distribution, "Agent_runtime_verified": False}


def validate_probe_schema(policy_type, validation_error):
    """Retain the actual valid roundtrip and structured rejection evidence."""
    serialized = policy_type().model_dump_json()
    policy = policy_type.model_validate_json(serialized)
    try:
        policy_type(fps=0)
    except validation_error as exc:
        errors = exc.errors(include_url=False)
        message = str(exc)
    else:
        raise ValueError("VISION_INVALID_SCHEMA_ACCEPTED")
    return policy, {
        "policy_valid": True,
        "invalid_policy_rejected": True,
        "invalid_input": {"fps": 0},
        "validation_errors": errors,
        "error_message": message,
        "serialized_output": serialized,
        "serialized_output_sha256": hashlib.sha256(serialized.encode()).hexdigest(),
    }


def require_fresh_work(*paths):
    if any(path.exists() or path.is_symlink() for path in paths):
        raise ValueError("VISION_WORK_ALREADY_EXISTS")


def mount_record(mountinfo, target):
    """Read actual kernel flags before materializing any native extension.

    A configured tmpfs option string is not proof of the effective noexec flag.
    Never remount or bypass a noexec filesystem.
    """
    target = Path(target)
    if not target.is_absolute() or ".." in target.parts:
        raise ValueError("VISION_NATIVE_MOUNT_TARGET")
    candidates = []
    for line in mountinfo.splitlines():
        left, separator, right = line.partition(" - ")
        fields, super_fields = left.split(), right.split()
        if not separator or len(fields) < 6 or len(super_fields) < 3:
            raise ValueError("VISION_NATIVE_MOUNTINFO_INVALID")
        point = fields[4]
        for escape, character in (
            ("\\040", " "),
            ("\\011", "\t"),
            ("\\012", "\n"),
            ("\\134", "\\"),
        ):
            point = point.replace(escape, character)
        if target.is_relative_to(Path(point)):
            candidates.append((len(Path(point).parts), point, fields[5], super_fields))
    if not candidates:
        raise ValueError("VISION_NATIVE_MOUNT_NOT_FOUND")
    _, point, options, super_fields = max(candidates, key=lambda row: row[0])
    flags = set(options.split(",")) | set(super_fields[2].split(","))
    return {
        "target": str(target),
        "mount_point": point,
        "filesystem": super_fields[0],
        "mount_options": options,
        "super_options": super_fields[2],
        "flags": sorted(flags),
        "native_mapping_allowed_by_mount_flags": "noexec" not in flags,
    }


def native_tmpfs_mount(mountinfo, target):
    record = mount_record(mountinfo, target)
    flags = set(record["flags"])
    record["native_mapping_allowed_by_mount_flags"] &= (
        record["filesystem"] == "tmpfs" and "rw" in flags and "ro" not in flags
    )
    return record


def split_mount_contract(mountinfo, extension):
    work = mount_record(mountinfo, "/work/vision-deps")
    native = mount_record(mountinfo, extension)
    allowed = (
        work["filesystem"] == "tmpfs"
        and "noexec" in work["flags"]
        and "rw" in work["flags"]
        and "ro" not in work["flags"]
        and native["mount_point"] == str(extension)
        and "ro" in native["mount_options"].split(",")
        and native["native_mapping_allowed_by_mount_flags"]
    )
    return {"work": work, "native_extension": native, "verified": allowed}


@contextlib.contextmanager
def evidence_stage(journal, stage, command):
    started, details = time.monotonic(), {}
    try:
        yield details
    except Exception as error:
        journal.record(
            stage,
            command,
            1,
            json.dumps(details),
            type(error).__name__ + ":" + str(error),
            started,
            "FAILED",
        )
        raise
    else:
        journal.record(stage, command, 0, json.dumps(details), "", started, "PASS")


def execute_core_overlay(deps, overlay):
    """Execute unchanged package init with an explicit reviewed native-only RO path."""
    extension = Path(overlay["guest_path"])
    init = deps / "pydantic_core/__init__.py"
    if "pydantic_core" in sys.modules:
        raise ValueError("VISION_CORE_ALREADY_LOADED")
    for path, expected in ((extension, overlay["sha256"]), (init, overlay["init_sha256"])):
        if (
            path.resolve() != path.absolute()
            or path.is_symlink()
            or path.stat().st_nlink != 1
            or sha(path) != expected
        ):
            raise ValueError("VISION_CORE_OVERLAY_CHANGED")
    if (deps / overlay["member"]).exists():
        raise ValueError("VISION_CORE_NATIVE_PRESENT_IN_NOEXEC_WORK")
    spec = importlib.util.spec_from_file_location(
        "pydantic_core", init, submodule_search_locations=[str(extension.parent), str(init.parent)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["pydantic_core"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        for name in list(sys.modules):
            if name == "pydantic_core" or name.startswith("pydantic_core."):
                del sys.modules[name]
        raise
    return module


def import_stage(name, journal, *, loader=None):
    """Flush import/version/origin evidence before attempting the next module."""
    from importlib import import_module

    started = time.monotonic()
    try:
        module = (loader or import_module)(name)
    except Exception as error:
        journal.record(
            "Vision_Import_" + name,
            ["python-inline", "import", name],
            1,
            "",
            type(error).__name__ + ":" + str(error),
            started,
            "FAILED",
        )
        raise
    origin = getattr(module, "__file__", None)
    evidence = {
        "version": getattr(module, "__version__", None),
        "origin": origin,
        "sha256": sha(Path(origin)) if origin else None,
    }
    journal.record(
        "Vision_Import_" + name,
        ["python-inline", "import", name],
        0,
        json.dumps(evidence),
        "",
        started,
        "PASS",
    )
    return module


def native_evidence(name, path, journal):
    headers = journal.command(
        ["/usr/bin/readelf", "-h", "-d", "-V", str(path)],
        dict(os.environ),
        stage="Vision_ELF_" + name,
    )
    resolution = journal.command(
        ["/usr/bin/ldd", str(path)], dict(os.environ), stage="Vision_Loader_" + name
    )
    if "ELF64" not in headers or "X86-64" not in headers or "not found" in resolution:
        raise ValueError("VISION_NATIVE_LOADER_FAILED:" + name)
    return dict(name=name, path=str(path), sha256=sha(path), ELF_DT_NEEDED=headers, ldd=resolution)


def materialize(plan, root, *, wheel_root=Path("/opt/vision-wheels")):
    """No pip, downloads, hooks or metadata rewriting; approved member bytes only."""
    root.mkdir(mode=0o700)
    total = 0
    seen = set()
    for row in plan["wheels"]:
        wheel = wheel_root / Path(row["path"]).name
        if (
            wheel.is_symlink()
            or wheel.stat().st_size != row["size_bytes"]
            or sha(wheel) != row["sha256"]
        ):
            raise ValueError("VISION_WHEEL_CHANGED")
        with zipfile.ZipFile(wheel) as archive:
            infos = [info for info in archive.infolist() if not info.is_dir()]
            if len(infos) != len(row["members"]) or {i.filename for i in infos} != set(
                row["members"]
            ):
                raise ValueError("VISION_WHEEL_PLAN_MISMATCH")
            for info in infos:
                name = info.filename
                parts = PurePosixPath(name).parts
                if (
                    name.startswith("/")
                    or ".." in parts
                    or "\\" in name
                    or name in seen
                    or stat.S_ISLNK(info.external_attr >> 16)
                ):
                    raise ValueError("VISION_WHEEL_PATH")
                if ".data" in parts[0] or name.endswith(".pth") or info.file_size > 32 * 1024**2:
                    raise ValueError("VISION_WHEEL_EXECUTION_LAYOUT")
                seen.add(name)
                total += info.file_size
                if total > 64 * 1024**2:
                    raise ValueError("VISION_EXTRACT_LIMIT")
                overlay = plan.get("core_native_overlay")
                if (
                    overlay
                    and row["sha256"] == overlay["wheel_sha256"]
                    and name == overlay["member"]
                ):
                    if hashlib.sha256(archive.read(info)).hexdigest() != overlay["sha256"]:
                        raise ValueError("VISION_CORE_WHEEL_MEMBER_CHANGED")
                    continue  # Native bytes are provided only by the reviewed RO file mount.
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with archive.open(info) as source, target.open("xb") as dest:
                    h = hashlib.sha256()
                    count = 0
                    while chunk := source.read(1024**2):
                        count += len(chunk)
                        if count > info.file_size:
                            raise ValueError("VISION_EXTRACT_SIZE")
                        h.update(chunk)
                        dest.write(chunk)
                target.chmod(0o400)
                if count != info.file_size or h.hexdigest() != row["members"][name]:
                    raise ValueError("VISION_EXTRACT_SHA")
    return total


def probe(plan, journal):
    if (
        sys.version_info[:2] != (3, 12)
        or not sys.flags.safe_path
        or os.environ.get("PYTHONSAFEPATH") != "1"
    ):
        raise ValueError("VISION_PYTHON_CONTRACT")
    native = Path("/opt/vision-native")
    for name, expected in plan["native_members"].items():
        path = native / name
        if path.is_symlink() or path.stat().st_nlink != 1 or sha(path) != expected:
            raise ValueError("VISION_NATIVE_CHANGED")
    deps = Path("/work/vision-deps")
    capture = Path("/work/vision-fixture")
    require_fresh_work(deps, capture)
    adapter = None
    cap = None
    started = time.monotonic()
    try:
        overlay = plan["core_native_overlay"]
        with evidence_stage(
            journal, "Vision_Native_Mount", ["read", "/proc/self/mountinfo"]
        ) as details:
            mountinfo = Path("/proc/self/mountinfo").read_text()
            details.update(split_mount_contract(mountinfo, overlay["guest_path"]))
            details["raw_mountinfo"] = mountinfo
            if not details["verified"]:
                raise ValueError("VISION_SPLIT_NATIVE_MOUNT_REQUIRED")
        materialize(plan, deps)
        sys.path[:0] = [str(deps), str(native), "/opt/vision-package/support/aah-runtime.zip"]
        import importlib.metadata

        with evidence_stage(
            journal, "Vision_Core_Native_Bytes", ["read", overlay["guest_path"]]
        ) as details:
            extension = Path(overlay["guest_path"])
            info = extension.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or sha(extension) != overlay["sha256"]
            ):
                raise ValueError("VISION_CORE_OVERLAY_CHANGED")
            details.update(
                path=str(extension),
                sha256=sha(extension),
                mode=stat.S_IMODE(info.st_mode),
                uid=info.st_uid,
                gid=info.st_gid,
                inode=info.st_ino,
                size_bytes=info.st_size,
            )
        core_elf = native_evidence("pydantic_core", extension, journal)
        np = import_stage("numpy", journal)
        cv2 = import_stage("cv2", journal)
        numpy_native = import_stage("numpy.core._multiarray_umath", journal)
        pydantic_core = import_stage(
            "pydantic_core", journal, loader=lambda _: execute_core_overlay(deps, overlay)
        )
        core_native = import_stage("pydantic_core._pydantic_core", journal)
        if Path(core_native.__file__) != Path(overlay["guest_path"]):
            raise ValueError("VISION_CORE_NATIVE_ORIGIN_CHANGED")
        pydantic = import_stage("pydantic", journal)

        from adaptive_agent_harness.contracts.base import known
        from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
        from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
        from adaptive_agent_harness.porting.sensors import ImageFrame, SensorAdapter
        from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter
        from adaptive_agent_harness.porting.vision_results import vision_output_columns

        with evidence_stage(
            journal, "Vision_Probe_Versions", ["python-inline", "exact probe-only versions"]
        ) as details:
            details.update(
                verify_probe_versions(
                    {"cv2": cv2, "numpy": np, "pydantic": pydantic, "pydantic_core": pydantic_core},
                    importlib.metadata.version("opencv-contrib-python"),
                )
            )
        if pydantic.__version__ != "2.13.5" or pydantic_core.__version__ != "2.46.5":
            raise ValueError("VISION_PYDANTIC_VERSION")
        libraries = [core_elf]
        for name, path in (
            ("cv2", native / "cv2/cv2.abi3.so"),
            ("numpy", Path(numpy_native.__file__)),
        ):
            libraries.append(native_evidence(name, path, journal))
        with evidence_stage(
            journal,
            "Vision_Schema_Validation",
            ["python-inline", "validate policy and original output contract"],
        ) as details:
            policy, schema = validate_probe_schema(VisionFilePolicy, pydantic.ValidationError)
            details.update(schema)
            package = Path("/opt/vision-package")
            binding = json.loads((package / "support/vision-binding.json").read_bytes())
            columns = vision_output_columns(
                package / "agent", binding["agent_files"]["src/pipeline.py"]
            )
            if not output_columns_match(columns, binding):
                raise ValueError("VISION_OUTPUT_SCHEMA_CHANGED")
            details["output_columns"] = columns

        def fact(v):
            return known(v, "SYNTHETIC_DECODER_PROBE_NOT_CAMERA")

        common = dict(
            kind="IMAGE",
            transport=fact("ROS2_READ_ONLY"),
            message_type=fact("sensor_msgs/msg/Image"),
            topic=fact("/fixture/image"),
            width=fact(384),
            height=fact(288),
            rate_hz=fact(30.0),
            reliability=fact("BEST_EFFORT"),
            durability=fact("VOLATILE"),
            frame_id=fact("fixture_camera"),
            timestamp_source=fact("ROS_HEADER"),
            synchronized=fact(False),
        )
        req = SensorRequirement(name="fixture", encoding=fact("bgr8"), **common)
        src = SensorProvision(name="fixture", encoding=fact("rgb8"), available=fact(True), **common)
        adapter = VisionFileInputAdapter(capture, SensorAdapter(req, src), policy)
        rgb = bytes([19, 83, 227]) * (384 * 288)
        expected = np.array([227, 83, 19], dtype=np.uint8)
        for n in range(120):
            adapter.offer(
                ImageFrame(
                    "/fixture/image",
                    "fixture_camera",
                    round(n * 1e9 / 30),
                    384,
                    288,
                    "rgb8",
                    384 * 3,
                    rgb,
                )
            )
            adapter.drain_one()
        adapter.seal()
        video = capture / "input.avi"
        size = video.stat().st_size
        if size > 64 * 1024**2:
            raise ValueError("VISION_AVI_BUDGET")
        with evidence_stage(
            journal, "Vision_FFmpeg_Backend", ["cv2.VideoCapture", str(video)]
        ) as details:
            cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG)
            if not cap.isOpened() or cap.getBackendName() != "FFMPEG":
                raise ValueError("VISION_FFMPEG_OPEN")
            if (
                int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                cap.get(cv2.CAP_PROP_FPS),
            ) != (384, 288, 30.0):
                raise ValueError("VISION_AVI_DIMENSIONS_FPS")
            details.update(
                backend=cap.getBackendName(),
                width=384,
                height=288,
                fps=30,
                AVI_sha256=sha(video),
                AVI_bytes=size,
            )
        with evidence_stage(
            journal, "Vision_AVI_Decode", ["cv2.VideoCapture.read", "120frames RGB/BGR pixels"]
        ) as details:
            count = 0
            details.update(
                frames_decoded=0, expected_frames=120, AVI_sha256=sha(video), AVI_bytes=size
            )
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                count += 1
                details["frames_decoded"] = count
                if count > 120 or frame.shape != (288, 384, 3) or not np.all(frame == expected):
                    raise ValueError("VISION_DECODE_PIXELS")
            if count != 120:
                raise ValueError("VISION_DECODE_COUNT")
            details.update(
                frames=count, all_pixels_verified=True, AVI_sha256=sha(video), AVI_bytes=size
            )
        return dict(
            protocol="VISION_DEPENDENCY_PROBE_V1",
            python=[3, 12],
            safe_path=True,
            cv2_distribution=importlib.metadata.version("opencv-contrib-python"),
            numpy=np.__version__,
            pydantic=pydantic.__version__,
            pydantic_core=pydantic_core.__version__,
            frames=count,
            dimensions=[384, 288],
            fps=30,
            AVI_bytes=size,
            AVI_sha256=sha(video),
            decoder_backend=cap.getBackendName(),
            all_pixels_verified=True,
            schema_validation=True,
            output_columns=columns,
            build_information=cv2.getBuildInformation(),
            cv2_origin=cv2.__file__,
            numpy_origin=np.__file__,
            pydantic_origin=pydantic.__file__,
            pydantic_core_origin=pydantic_core.__file__,
            native_libraries=libraries,
            core_native_overlay={
                "path": core_native.__file__,
                "sha256": sha(Path(core_native.__file__)),
                "package_search_path": list(pydantic_core.__path__),
                "work_native_absent": True,
            },
            Agent_runs=0,
            camera_messages=0,
            cleanup=True,
            seconds=time.monotonic() - started,
        )
    finally:
        with evidence_stage(
            journal, "Vision_Cleanup", ["cleanup", "owned decoder and noexec work only"]
        ) as details:
            if cap is not None:
                cap.release()
            if adapter is not None:
                adapter.cleanup()
            if deps.exists():
                shutil.rmtree(deps)
            if capture.exists():
                raise ValueError("VISION_FIXTURE_CLEANUP_FAILED")
            details.update(
                decoder_closed=True, temporary_dependencies_removed=True, capture_removed=True
            )


def continued_journal(base, result):
    journal = base.ABIJournal()
    journal.records = list(result["stages"])
    return journal, len(journal.records)


def main():
    # The unchanged Bridge base first enforces UID, network, cgroups, RO mounts and ABI.
    path = Path("/opt/harness/bridge_base.py")
    plan = json.loads(Path("/opt/harness/vision-dependency-plan.json").read_bytes())
    if sha(path) != plan["bridge_base_sha256"]:
        raise ValueError("VISION_BASE_CHANGED")
    spec = importlib.util.spec_from_file_location("reviewed_bridge_base", path)
    base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        base.main()
    result = json.loads(out.getvalue())
    # One captured stderr stream requires a single monotonically numbered journal.
    # Retain the original Bridge result's stage list for its unchanged verifier.
    journal, vision_offset = continued_journal(base, result)
    started = time.monotonic()
    try:
        evidence = probe(plan, journal)
    except Exception as e:
        journal.record(
            "Vision_Dependencies",
            ["python-inline", "approved tmpfs dependencies and decoder"],
            1,
            "",
            type(e).__name__ + ":" + str(e),
            started,
            "FAILED",
        )
        raise
    journal.record(
        "Vision_Dependencies",
        ["python-inline", "approved tmpfs dependencies and decoder"],
        0,
        json.dumps(evidence),
        "",
        started,
        "PASS",
    )
    result["vision_dependency_probe"] = evidence
    result["vision_stages"] = journal.records[vision_offset:]
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
