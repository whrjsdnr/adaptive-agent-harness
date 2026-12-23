"""Statically derive exact installation transforms from pinned local Wheels."""

import configparser
import hashlib
import re
import stat
import zipfile
from email.parser import BytesParser
from pathlib import Path

from packaging.utils import canonicalize_name

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import EnvironmentSpecification
from adaptive_agent_harness.contracts.installation_layout import (
    ConsoleScript,
    InstalledWheelFile,
    WheelInstallationLayout,
)
from adaptive_agent_harness.contracts.installation_review import InstallationBatch
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.porting.dependencies import LocalWheel, validate_wheel_closure
from adaptive_agent_harness.runtime.installation_files import (
    SITE,
    console_target,
    destination,
    relative,
)


def derive_layouts(
    spec: EnvironmentSpecification, roots: dict[str, Path]
) -> tuple[WheelInstallationLayout, ...]:
    layouts = []
    occupied = set()
    for w in spec.dependencies.wheels:
        with regular_file(roots[w.filename], w.filename) as stream:
            if (
                hashlib.file_digest(stream, "sha256").hexdigest() != w.sha256
                or stream.seek(0, 2) != w.size_bytes
            ):
                raise ValueError("LAYOUT_WHEEL_HASH_CHANGED")
            stream.seek(0)
            with zipfile.ZipFile(stream) as z:
                entries = z.infolist()
                if (
                    len(entries) > 200000
                    or len({e.filename for e in entries}) != len(entries)
                    or sum(e.file_size for e in entries) > 8 * 1024**3
                ):
                    raise ValueError("INSTALL_ARCHIVE_LIMIT")
                names = [e.filename for e in entries if not e.is_dir()]
                metadata = [
                    n
                    for n in names
                    if len(Path(n).parts) == 2 and n.endswith(".dist-info/METADATA")
                ]
                if len(metadata) != 1:
                    raise ValueError("LAYOUT_METADATA_IDENTITY")
                raw = z.read(metadata[0])
                msg = BytesParser().parsebytes(raw)
                if (
                    hashlib.sha256(raw).hexdigest() != w.metadata_sha256
                    or canonicalize_name(msg["Name"]) != canonicalize_name(w.name)
                    or msg["Version"] != w.version
                ):
                    raise ValueError("LAYOUT_METADATA_CHANGED")
                info = str(Path(metadata[0]).parent)
                stem = info.removesuffix(".dist-info")
                files = []
                scripts = []
                record = None
                for e in entries:
                    relative(e.filename.rstrip("/"))
                    if stat.S_ISLNK(e.external_attr >> 16):
                        raise ValueError("INSTALL_ARCHIVE_SYMLINK")
                    if e.is_dir():
                        continue
                    target = destination(e.filename, stem, w.name)
                    if target in occupied:
                        raise ValueError("INSTALL_LAYOUT_COLLISION")
                    occupied.add(target)
                    if e.filename == info + "/RECORD":
                        record = target
                        continue
                    with z.open(e) as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    mode = "EXACT"
                    tail = None
                    if target.startswith("bin/"):
                        if e.file_size > 16 * 1024**2:
                            raise ValueError("SCRIPT_INSPECTION_SIZE_LIMIT")
                        with z.open(e) as src:
                            line = src.readline(4096)
                            if line.rstrip() in (b"#!python", b"#!pythonw"):
                                mode = "PYTHON_SHEBANG"
                                tail = hashlib.file_digest(src, "sha256").hexdigest()
                    files.append(
                        InstalledWheelFile(
                            member=e.filename,
                            destination=target,
                            sha256=digest,
                            size_bytes=e.file_size,
                            mode=mode,
                            tail_sha256=tail,
                        )
                    )
                entry = info + "/entry_points.txt"
                if entry in names:
                    if z.getinfo(entry).file_size > 1024**2:
                        raise ValueError("ENTRYPOINT_METADATA_SIZE_LIMIT")
                    parser = configparser.ConfigParser(interpolation=None, strict=True)
                    parser.optionxform = str
                    parser.read_string(z.read(entry).decode())
                    if parser.has_section("gui_scripts") and list(parser.items("gui_scripts")):
                        raise ValueError("GUI_ENTRYPOINT_UNSUPPORTED")
                    if parser.has_section("console_scripts"):
                        for name, value in parser.items("console_scripts"):
                            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
                                raise ValueError("INVALID_CONSOLE_SCRIPT_NAME")
                            module, attribute = console_target(value)
                            target = destination(stem + ".data/scripts/" + name, stem, w.name)
                            if target in occupied:
                                raise ValueError("INSTALL_LAYOUT_COLLISION")
                            occupied.add(target)
                            scripts.append(
                                ConsoleScript(
                                    name=name,
                                    module=module,
                                    attribute=attribute,
                                    destination=target,
                                )
                            )
                if record is None:
                    raise ValueError("COMPLETE_WHEEL_RECORD_REQUIRED")
                layouts.append(
                    WheelInstallationLayout(
                        filename=w.filename,
                        wheel_sha256=w.sha256,
                        name=canonicalize_name(w.name),
                        dependencies=tuple(msg.get_all("Requires-Dist", [])),
                        dist_info=SITE + "/" + info,
                        files=tuple(files),
                        console_scripts=tuple(scripts),
                        record_destination=record,
                    )
                )
    return tuple(layouts)


def validate_batches(plan, layouts, batches: tuple[InstallationBatch, ...]) -> None:
    pins = {canonicalize_name(w.name): w for w in plan.specification.dependencies.wheels}
    by_name = {layout.name: layout for layout in layouts}
    if set(by_name) != set(pins) or len(by_name) != len(layouts):
        raise ValueError("INSTALL_LAYOUT_SET_MISMATCH")
    if any(
        layout.filename != pins[layout.name].filename
        or layout.wheel_sha256 != pins[layout.name].sha256
        for layout in layouts
    ):
        raise ValueError("INSTALL_LAYOUT_PIN_MISMATCH")
    distributions = tuple(LocalWheel(pins[layout.name], layout.dependencies) for layout in layouts)
    status, _, graph = validate_wheel_closure(
        plan.specification.dependencies,
        distributions,
        python_version=plan.specification.python_version,
    )
    if status != "SATISFIABLE":
        raise ValueError("BATCH_DEPENDENCY_GRAPH_NOT_CLOSED")
    seen = set()
    for index, b in enumerate(batches, 1):
        group = set(b.names)
        if b.index != index or len(group) != len(b.names) or group & seen or group - set(pins):
            raise ValueError("BATCH_DUPLICATE_OR_UNKNOWN_WHEEL")
        if any(set(graph[n]) - (seen | group) for n in group):
            raise ValueError("BATCH_DEPENDENCY_PREFIX_NOT_CLOSED")
        lock = "".join(f"{n}=={pins[n].version} --hash=sha256:{pins[n].sha256}\n" for n in b.names)
        argv = list(plan.commands[1].argv)
        argv[-1] = str(Path(plan.candidate_root) / "readonly" / f"batch-{index}.lock")
        if b.requirements_lock != lock or tuple(argv) != b.argv:
            raise ValueError("BATCH_COMMAND_OR_LOCK_CHANGED")
        seen.update(group)
    if seen != set(pins):
        raise ValueError("INSTALL_BATCH_OMISSION")


def layout_hash(layouts):
    return content_hash([layout.model_dump(mode="json") for layout in layouts])
