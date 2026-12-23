"""Source-bound diagnosis/configuration candidates; no installer or Runtime executor."""

import hashlib
import os
import posixpath
import re
import stat
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import canonical_json, no_symlink_ancestors, read_regular
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.porting.oci_rootfs import (
    FileInspection,
    elf_dynamic_fields,
    shared_object_filename,
)
from adaptive_agent_harness.porting.user_world import inspect_world_resources

MAX_MAP_BYTES = 256 * 1024**2


def _xml(raw):
    text = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper() or "\x00" in text:
        raise ValueError("DIAGNOSIS_UNSAFE_XML")
    root = ET.fromstring(text)
    if sum(1 for _ in root.iter()) > 10000:
        raise ValueError("DIAGNOSIS_XML_LIMIT")
    return root


def _local_model_asset(value: str) -> bool:
    value = unquote(value)
    uri = urlsplit(value)
    return (
        uri.scheme == "model"
        and uri.netloc not in {"", ".", ".."}
        and bool(uri.path.strip("/"))
        and ".." not in Path(uri.path).parts
        and not uri.query
        and not uri.fragment
        and "\\" not in value
        and "\x00" not in value
    )


class AgentDiagnosis:
    """The host chooses the source; tool/model arguments cannot supply paths."""

    def __init__(self, source: Path, agent, target):
        self.source, self.agent, self.target = source.absolute(), agent, target
        self.root = self.source
        if (
            self.source.parent.name == "01_SOURCE"
            and (self.source.parents[1] / "03_GAZEBO").is_dir()
        ):
            self.root = self.source.parents[1] / "03_GAZEBO"
        elif (self.source / "maps").is_dir():
            self.root = self.source / "maps"
        no_symlink_ancestors(self.root)
        self.inputs = {}
        self.metadata_inputs = {}
        self.pin_data = b""
        pin_path = self.source / "requirements-macos-tested.txt"
        if pin_path.exists():
            self.pin_data, _ = read_regular(
                self.source, pin_path.name, 1024**2, reject_hardlinks=True
            )
            self.metadata_inputs[str(pin_path)] = hashlib.sha256(self.pin_data).hexdigest()
        self.historical_images = []
        repository = Path(__file__).resolve().parents[3]
        for name in (
            "artifacts/phase16-k-integrated-standalone-20261028/standalone-live-final-report.json",
            "artifacts/phase17-r10-base-qemu-acquisition-20261029/review-final-r2/live-final-report.json",
        ):
            if (repository / name).is_file():
                import json

                raw, _ = read_regular(repository, name, 16 * 1024**2, reject_hardlinks=True)
                self.metadata_inputs[str(repository / name)] = hashlib.sha256(raw).hexdigest()
                doc = json.loads(raw)
                self.historical_images.append(
                    {
                        "reference": name,
                        "sha256": hashlib.sha256(raw).hexdigest(),
                        "image_id": doc.get("image_id"),
                        "historical_python": doc.get("ABI", {}).get("Python"),
                        "historical_versions": doc.get("ABI", {}).get("versions", {}),
                        "current_daemon_presence": "UNKNOWN",
                        "vision_ml_abi": "UNKNOWN",
                        "scope": "HISTORICAL_STATIC_EVIDENCE_ONLY",
                    }
                )
        self.paths = []
        for directory, dirs, files in os.walk(self.root, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs if d not in {".git", ".venv", "__pycache__", "artifacts"}
            )
            for name in (*dirs, *files):
                path = Path(directory) / name
                if path.is_symlink():
                    raise ValueError("DIAGNOSIS_SUPPORT_SYMLINK")
            self.paths.extend(Path(directory) / name for name in sorted(files))
            if len(self.paths) > 4096:
                raise ValueError("DIAGNOSIS_SUPPORT_LIMIT")
        self.path_names = tuple(str(p.relative_to(self.root)) for p in self.paths)
        self.native = []
        for path in self.paths:
            if (
                path.suffix in {".sdf", ".world"}
                or shared_object_filename(path.name)
                or path.name == "model.config"
            ):
                raw = self.read(path, retain=not shared_object_filename(path.name))
                if shared_object_filename(path.name):
                    self.native.append(raw)
        worlds = [p for p in self.paths if p.name == "world.sdf"]
        if not worlds:
            worlds = [p for p in self.paths if p.suffix == ".world" and "models" not in p.parts]
        self.world = worlds[0] if len(worlds) == 1 else None
        self.worlds = [str(p.relative_to(self.root)) for p in worlds]
        self.files = {}
        self.changes = []
        self.model_sources = {}
        self.required_plugins = set()
        self.map_error = None
        self.material_sources = []
        self.faithful_attempt = None
        self.variant = "SOURCE_FAITHFUL_PATH_RELOCATION"
        self.geometry_checks = []
        if self.world:
            self._prepare_map()
        self.plugin_builds = self.plugin_build_candidates()
        self.fingerprint = content_hash({"support": self.inputs, "metadata": self.metadata_inputs})

    def read(self, path: Path, *, retain=True):
        relative = path.relative_to(self.root).as_posix()
        if retain:
            data, mode = read_regular(self.root, relative, 64 * 1024**2, reject_hardlinks=True)
            self.inputs[relative] = {
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "mode": mode,
            }
            if sum(r["bytes"] for r in self.inputs.values()) > 1024**3:
                raise ValueError("DIAGNOSIS_SUPPORT_BYTE_LIMIT")
            return data
        no_symlink_ancestors(path)
        inspector = FileInspection(prefix_limit=64 * 1024**2)
        with path.open("rb") as file:
            before = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size > 256 * 1024**2
            ):
                raise ValueError("DIAGNOSIS_UNSAFE_NATIVE")
            for chunk in iter(lambda: file.read(1024**2), b""):
                inspector.consume(chunk)
        result = inspector.result()
        if inspector.prefix[:6] == b"\x7fELF\x02\x01":
            try:
                result["raw_dynamic_fields"] = elf_dynamic_fields(
                    bytes(inspector.prefix), bytes(inspector.dynamic)
                )
            except (ValueError, struct.error, UnicodeError) as error:
                result["raw_dynamic_fields"] = {"status": "UNKNOWN", "reason": str(error)}
        if inspector.prefix[:4] == b"\x7fELF" and len(inspector.prefix) >= 20:
            result["machine"] = struct.unpack_from(
                "<H" if inspector.prefix[5] == 1 else ">H", inspector.prefix, 18
            )[0]
        self.inputs[relative] = {
            "sha256": result["sha256"],
            "bytes": result["size"],
            "mode": stat.S_IMODE(before.st_mode),
        }
        if sum(r["bytes"] for r in self.inputs.values()) > 1024**3:
            raise ValueError("DIAGNOSIS_SUPPORT_BYTE_LIMIT")
        return {"path": relative, **result}

    def verify(self):
        for name, expected in self.metadata_inputs.items():
            path = Path(name)
            raw, _ = read_regular(path.parent, path.name, 16 * 1024**2, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError("DIAGNOSIS_METADATA_CHANGED")
        current = []
        for directory, dirs, files in os.walk(self.root, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs if d not in {".git", ".venv", "__pycache__", "artifacts"}
            )
            if any((Path(directory) / name).is_symlink() for name in (*dirs, *files)):
                raise ValueError("DIAGNOSIS_SUPPORT_CHANGED")
            current.extend(
                str((Path(directory) / name).relative_to(self.root)) for name in sorted(files)
            )
        if tuple(current) != self.path_names:
            raise ValueError("DIAGNOSIS_SUPPORT_CHANGED")
        for name, expected in self.inputs.items():
            path = self.root / name
            no_symlink_ancestors(path)
            digest = hashlib.sha256()
            with path.open("rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("DIAGNOSIS_UNSAFE_INPUT")
                for chunk in iter(lambda: file.read(1024**2), b""):
                    digest.update(chunk)
            if (digest.hexdigest(), info.st_size, stat.S_IMODE(info.st_mode)) != (
                expected["sha256"],
                expected["bytes"],
                expected["mode"],
            ):
                raise ValueError("DIAGNOSIS_SUPPORT_CHANGED")

    def _prepare_map(self):
        self.model_roots = [self.world.parent / "models"]
        # Select the most specific model search paths, preserving profile overrides.
        self.model_roots += sorted(
            {
                p.parent.parent
                for p in self.paths
                if p.name == "model.config" and "models" in p.parts
            }
        )
        self.model_roots += sorted(
            {
                ancestor
                for p in self.paths
                for ancestor in p.parents
                if ancestor.name == "models" and ancestor.is_relative_to(self.root)
            }
        )
        self.model_roots = list(dict.fromkeys(self.model_roots))
        self.visited = set()
        try:
            self._copy_xml(self.world, "maps/world.sdf")
        except (ValueError, OSError, ET.ParseError) as error:
            self.faithful_attempt = {
                "reason": str(error),
                "candidate_files": len(self.files),
                "candidate_bytes": sum(len(b) for b, _ in self.files.values()),
                "changes": list(self.changes),
                "model_providers": dict(self.model_sources),
                "mapping_complete": False,
                "scene_visual_equivalence": "NOT_CLAIMED",
            }
            self.map_error = str(error)
            self.files = {}
            if str(error) == "DIAGNOSIS_PACKAGE_LIMIT":
                # A separate diagnostic candidate, never substituted for the original scene.
                self.variant = "GEOMETRY_DIAGNOSTIC_PBR_FREE_NOT_SCENE_EQUIVALENT"
                self.visited = set()
                self.model_sources = {}
                self.changes = []
                self.geometry_checks = []
                self.material_sources = []
                try:
                    self._copy_xml(self.world, "maps/world.sdf")
                    self.map_error = None
                except (ValueError, OSError, ET.ParseError) as alternative_error:
                    self.map_error = str(alternative_error)
                    self.files = {}

    def _model(self, name):
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError("DIAGNOSIS_INVALID_MODEL")
        if name in self.visited:
            return
        self.visited.add(name)
        candidates = [
            root / name for root in self.model_roots if (root / name / "model.config").is_file()
        ]
        if not candidates:
            raise ValueError("DIAGNOSIS_MODEL_MISSING:" + name)
        chosen = candidates[0]
        # Only an explicit selected-profile override may disambiguate different models.
        signatures = {
            content_hash(
                {f.name: hashlib.sha256(self.read(f)).hexdigest() for f in sorted(p.glob("*.sdf"))}
                | {"model.config": hashlib.sha256(self.read(p / "model.config")).hexdigest()}
            )
            for p in candidates
        }
        if len(signatures) > 1 and chosen.parent != self.world.parent / "models":
            raise ValueError("DIAGNOSIS_MODEL_AMBIGUOUS:" + name)
        self.model_sources[name] = str(chosen.relative_to(self.root))
        config = self.read(chosen / "model.config")
        self.files["maps/models/" + name + "/model.config"] = (config, 0o644)
        entries = _xml(config).findall("sdf")
        if (
            len(entries) != 1
            or not entries[0].text
            or Path(entries[0].text).name != entries[0].text
        ):
            raise ValueError("DIAGNOSIS_MODEL_CONFIG_UNSUPPORTED")
        for license_file in ("LICENSE", "COPYING", "README.md"):
            if (chosen / license_file).is_file():
                self.files["maps/models/" + name + "/" + license_file] = (
                    self.read(chosen / license_file),
                    0o644,
                )
        self._copy_xml(chosen / entries[0].text, "maps/models/" + name + "/" + entries[0].text)

    def _model_uri(self, name, relative):
        if not relative or relative == "/":
            self._model(name)
            return
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError("DIAGNOSIS_INVALID_MODEL")
        choices = [
            base / name / relative.lstrip("/")
            for base in self.model_roots
            if (base / name / relative.lstrip("/")).is_file()
        ]
        if not choices:
            raise ValueError("DIAGNOSIS_RESOURCE_MISSING:" + name + relative)
        hashes = {hashlib.sha256(self.read(p)).hexdigest() for p in choices}
        if len(hashes) != 1 and not choices[0].is_relative_to(self.world.parent / "models"):
            raise ValueError("DIAGNOSIS_RESOURCE_AMBIGUOUS")
        selected = choices[0]
        if selected.suffix.lower() not in {
            ".glb",
            ".gltf",
            ".dae",
            ".stl",
            ".obj",
            ".mtl",
            ".png",
            ".jpg",
            ".jpeg",
            ".sdf",
        }:
            raise ValueError("DIAGNOSIS_RESOURCE_TYPE_UNSUPPORTED")
        destination = "maps/models/" + name + "/" + relative.lstrip("/")
        self.model_sources["resource:" + name + relative] = str(selected.relative_to(self.root))
        if selected.suffix == ".sdf":
            self._copy_xml(selected, destination)
        else:
            self.files[destination] = (self.read(selected), 0o644)
        if len(self.files) > 256 or sum(len(b) for b, _ in self.files.values()) > MAX_MAP_BYTES:
            raise ValueError("DIAGNOSIS_PACKAGE_LIMIT")

    def _copy_xml(self, path, output):
        raw = self.read(path)
        tree = _xml(raw)
        original_geometry = [
            ET.tostring(n)
            for n in tree.iter()
            if n.tag in {"geometry", "sensor", "pose", "inertial", "joint", "physics", "gravity"}
        ]
        if self.variant == "GEOMETRY_DIAGNOSTIC_PBR_FREE_NOT_SCENE_EQUIVALENT":
            for material in tree.iter("material"):
                for pbr in list(material.findall("pbr")):
                    bindings = [n.text for n in pbr.iter() if n.tag.endswith("_map") and n.text]
                    if bindings and all(_local_model_asset(v) for v in bindings):
                        material.remove(pbr)
                        self.changes.append(
                            {
                                "file": str(path.relative_to(self.root)),
                                "field": "material.pbr",
                                "before": ET.tostring(pbr).decode(),
                                "after": None,
                                "reason": "Explicit diagnostic visual alternative under unchanged 256MiB cap; not scene-equivalent",
                                "requires_runtime_scene_approval": True,
                            }
                        )
        for plugin in tree.iter("plugin"):
            filename = plugin.get("filename", "")
            if "/" in filename or "\\" in filename:
                matches = [n for n in self.native if Path(n["path"]).name == Path(filename).name]
                if not Path(filename).is_absolute() or len(matches) != 1:
                    raise ValueError("DIAGNOSIS_PLUGIN_NOT_EXACTLY_BOUND")
                plugin.set("filename", Path(filename).name)
                self.changes.append(
                    {
                        "file": str(path.relative_to(self.root)),
                        "field": "plugin.filename",
                        "before": filename,
                        "after": Path(filename).name,
                        "provider_sha256": matches[0]["sha256"],
                        "runtime_loading": "NOT_APPROVED",
                    }
                )
            self.required_plugins.add(plugin.get("filename", ""))
        includes = {id(n) for parent in tree.iter("include") for n in parent.findall("uri")}
        material_uris = {
            id(n)
            for material in tree.iter("material")
            for script in material.findall("script")
            for n in script.findall("uri")
        }
        for uri in (
            n
            for n in tree.iter()
            if n.tag
            in {"uri", "albedo_map", "normal_map", "roughness_map", "metalness_map", "emissive_map"}
        ):
            value = unquote((uri.text or "").strip())
            parsed = urlsplit(value)
            if parsed.query or parsed.fragment or "\\" in value or "\x00" in value:
                raise ValueError("DIAGNOSIS_UNSAFE_URI")
            if (
                value == "file://media/materials/scripts/gazebo.material"
                and id(uri) in material_uris
            ):
                source = self.root / "installed_resources/media/materials/scripts/gazebo.material"
                if not source.is_file():
                    raise ValueError("DIAGNOSIS_BUILTIN_MATERIAL_REQUIRED")
                data = self.read(source)
                destination = "maps/resources/media/materials/scripts/gazebo.material"
                self.files[destination] = (data, 0o644)
                origin = self.root / "installed_resources/ORIGIN.md"
                if origin.is_file():
                    self.files["maps/resources/ORIGIN.md"] = (self.read(origin), 0o644)
                uri.text = posixpath.relpath(destination, posixpath.dirname(output))
                self.changes.append(
                    {
                        "file": str(path.relative_to(self.root)),
                        "field": "material.script.uri",
                        "before": value,
                        "after": uri.text,
                        "provider_sha256": hashlib.sha256(data).hexdigest(),
                        "shader_dependencies": "UNKNOWN",
                    }
                )
                self.material_sources.append(str(source.relative_to(self.root)))
            elif parsed.scheme == "model":
                if ".." in Path(parsed.path).parts:
                    raise ValueError("DIAGNOSIS_URI_ESCAPE")
                self._model_uri(parsed.netloc, parsed.path)
            elif (
                not parsed.scheme
                and not Path(value).is_absolute()
                and id(uri) in includes
                and "/" not in value
            ):
                self._model(value)
                uri.text = "model://" + value
                self.changes.append(
                    {
                        "file": str(path.relative_to(self.root)),
                        "field": "include.uri",
                        "before": value,
                        "after": uri.text,
                    }
                )
            elif parsed.scheme or Path(value).is_absolute() or ".." in Path(value).parts:
                raise ValueError("DIAGNOSIS_UNSAFE_URI")
        current_geometry = [
            ET.tostring(n)
            for n in tree.iter()
            if n.tag in {"geometry", "sensor", "pose", "inertial", "joint", "physics", "gravity"}
        ]
        if original_geometry != current_geometry:
            raise ValueError("DIAGNOSIS_GEOMETRY_CHANGED")
        self.geometry_checks.append(
            {
                "file": str(path.relative_to(self.root)),
                "node_count": len(original_geometry),
                "source_sha256": hashlib.sha256(b"".join(original_geometry)).hexdigest(),
                "candidate_sha256": hashlib.sha256(b"".join(current_geometry)).hexdigest(),
            }
        )
        self.files[output] = (ET.tostring(tree, encoding="utf-8", xml_declaration=True), 0o644)

    def plugin_build_candidates(self):
        """Literal source inventory only. CMake, compiler and plugin are never executed."""
        candidates = []
        for cmake in (p for p in self.paths if p.name == "CMakeLists.txt"):
            text = self.read(cmake).decode("utf-8")
            libraries = re.findall(r"add_library\(\s*([A-Za-z0-9_]+)\s+SHARED\b", text)
            for target in libraries:
                filename = "lib" + target + ".so"
                if filename not in self.required_plugins:
                    continue
                files = [cmake] + [
                    p
                    for p in self.paths
                    if p.parent == cmake.parent
                    and p.suffix.lower() in {".cc", ".cpp", ".cxx", ".h", ".hpp"}
                ]
                sources = {}
                for path in files:
                    raw = self.read(path)
                    sources[str(path.relative_to(self.root))] = hashlib.sha256(raw).hexdigest()
                candidates.append(
                    {
                        "plugin_filename": filename,
                        "target": target,
                        "source_files": sources,
                        "declared_packages": re.findall(r"find_package\(\s*([^\n)]+)\)", text),
                        "declared_compile_features": re.findall(
                            r"target_compile_features\(\s*([^\n)]+)\)", text
                        ),
                        "cmake_configuration_evaluated": False,
                        "target_architecture": self.target.hardware.platform.architecture.value,
                        "toolchain_artifact_sha256": None,
                        "output_plugin_sha256": None,
                        "status": "SOURCE_BOUND_BUILD_CANDIDATE_NOT_COMPILED",
                        "execution_authority": False,
                    }
                )
        return candidates

    def world_report(self):
        original = None
        if self.world:
            try:
                original = inspect_world_resources(self.world.parent, self.world.name).model_dump(
                    mode="json"
                )
            except ValueError as error:
                original = {"status": "BLOCKED", "reason": str(error)}
        return {
            "status": "BLOCKED" if self.map_error or not self.world or self.native else "UNKNOWN",
            "evaluation_complete": True,
            "support_root": str(self.root),
            "support_sha256": self.fingerprint,
            "world_candidates": self.worlds,
            "original_inspection": original,
            "candidate_error": self.map_error,
            "candidate_variant": self.variant,
            "source_faithful_attempt": self.faithful_attempt,
            "geometry_sensor_checks": self.geometry_checks,
            "scene_visual_equivalence": "NOT_CLAIMED",
            "runtime_scene_approval_required": True,
            "candidate_files": len(self.files),
            "changes": self.changes,
            "model_providers": self.model_sources,
            "material_providers": list(dict.fromkeys(self.material_sources)),
            "shader_dependency_resolution": "UNKNOWN",
            "native_files": self.native,
            "required_plugins": sorted(self.required_plugins),
            "required_supplied_native": [
                n for n in self.native if Path(n["path"]).name in self.required_plugins
            ],
            "ros2_image_bridge": "UNKNOWN",
            "runtime_loader": "NOT_EXECUTED",
            "plugin_build_candidates": self.plugin_builds,
            "execution_authority": False,
        }

    def report(self):
        from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
        from adaptive_agent_harness.porting.manager import PortingManager

        manager = PortingManager()
        resolution = manager.resolve_environment(
            self.agent,
            locks=(),
            python_version="3.12.14",
            compatible_tags=("cp312-cp312-manylinux_2_17_x86_64", "py3-none-any"),
        )
        pins = {}
        if self.pin_data:
            for line in self.pin_data.decode().splitlines():
                if line.strip() and not line.startswith("#"):
                    req = Requirement(line)
                    pins[canonicalize_name(req.name)] = str(req.specifier)
        constraints = []
        for dep in self.agent.dependencies:
            pin = pins.get(canonicalize_name(dep.name))
            version = pin[2:] if pin and pin.startswith("==") else None
            constraints.append(
                {
                    "name": dep.name,
                    "constraint": dep.specifier,
                    "observed_mac_pin": pin,
                    "direct_constraint_satisfied": Requirement(
                        dep.name + dep.specifier
                    ).specifier.contains(version)
                    if version
                    else None,
                    "linux_artifact_sha256": None,
                    "transitive_metadata": "UNKNOWN",
                }
            )
        hardware = HarnessSpecificationGenerator().plan_hardware(self.agent, self.target)
        adaptation = CandidatePlanner().plan_static_adaptation(self.agent, self.target, hardware)
        connections = manager.plan_connection_contracts(self.agent, self.target, hardware)
        return {
            "status": "BLOCKED",
            "evaluation_complete": True,
            "execution_authority": False,
            "source_sha256": self.agent.source.content_sha256,
            "platform_constraints": AgentAnalyzer().inspect_platform_constraints(
                self.agent, target_os="linux"
            ),
            "support_sha256": self.fingerprint,
            "image_candidates": self.historical_images,
            "selected_linux_image": None,
            "diagnosis_evidence": {
                "source_sha256": self.agent.source.content_sha256,
                "support_sha256": self.fingerprint,
                "metadata": self.metadata_inputs,
            },
            "python_packages": {
                "direct_requirements": len(self.agent.dependencies),
                "artifact_lock_verified": False,
            },
            "ros2_packages": {
                "distribution": "UNKNOWN",
                "image_bridge": "NOT_ESTABLISHED_FROM_GCV1_SOURCE",
            },
            "native_system_packages": {
                "providers": "TARGET_IMAGE_REQUIRED",
                "required_plugin_abi": "NOT_VERIFIED",
            },
            "model_runtime": {"weights": "READ_ONLY_SOURCE_REQUIRED", "inference": "NOT_EXECUTED"},
            "dependency_graph": "OPEN_ROOTS_ONLY_TRANSITIVE_METADATA_MISSING",
            "dependency_resolution": resolution.model_dump(mode="json"),
            "dependency_constraints": constraints,
            "observed_pins_are_linux_lock": False,
            "conflicts": [d for d in constraints if d["direct_constraint_satisfied"] is False],
            "hardware_plan": hardware.model_dump(mode="json"),
            "candidate_planner": adaptation.model_dump(mode="json"),
            "connections": connections.model_dump(mode="json"),
            "gazebo": self.world_report(),
            "blockers": [
                {
                    "id": "map_asset_budget",
                    "classification": "CONFIGURATION_MISMATCH"
                    if self.faithful_attempt
                    else "UNKNOWN",
                    "reason": "Source-faithful candidate exceeds existing static resource limit"
                    if self.faithful_attempt
                    and self.faithful_attempt["reason"] == "DIAGNOSIS_PACKAGE_LIMIT"
                    else "See resource evidence",
                    "evidence": self.faithful_attempt,
                    "diagnostic_alternative": self.variant,
                },
                {
                    "id": "linux_image",
                    "classification": "EXTERNAL_ARTIFACT_MISSING",
                    "reason": "No source-bound reviewed Linux Vision image digest; historical MOG2 images do not establish Torch/PySide ABI",
                },
                {
                    "id": "dependency_lock",
                    "classification": "EXTERNAL_ARTIFACT_MISSING",
                    "reason": "Linux artifact/lock evidence is not bound to this source-only diagnosis; Mac pins are observations, local inventory is not inferred missing",
                },
                {
                    "id": "gazebo_path",
                    "classification": "CONFIGURATION_MISMATCH",
                    "reason": "Original absolute plugin/model search paths; see exact candidate diff",
                },
                {
                    "id": "gazebo_abi",
                    "classification": "NATIVE_ABI",
                    "reason": "Bundled native architecture must match target; path fixes do not fix ELF ABI",
                },
                {
                    "id": "runtime",
                    "classification": "APPROVAL_REQUIRED",
                    "reason": "No new DEV_TEST Runtime authority; all candidates are non-executable",
                },
            ],
            "candidates": [
                {
                    "id": "closed_map_paths",
                    "disposition": "OFFLINE_CANDIDATE_READY" if self.files else "BLOCKED",
                    "effect": "Relocate only source-bound map/model resources; retain original",
                    "requires": "PACKAGE for publication; separate Runtime approval",
                },
                {
                    "id": "cpu_offscreen",
                    "disposition": "CONDITIONAL",
                    "effect": "Use supported CPU/offscreen OFFLINE_DEMO entrypoint",
                    "requires": "Linux ML dependency lock and import probe; no performance claim",
                },
                {
                    "id": "plugin_rebuild_x86",
                    "disposition": "EXTERNAL_ARTIFACT_REQUIRED",
                    "effect": "Rebuild supplied source for qualified Harmonic x86 image",
                    "requires": "Exact build recipe, toolchain and separate approval",
                },
                {
                    "id": "arm64_reuse",
                    "disposition": "DEFERRED",
                    "effect": "Do not load AArch64 libraries in x86 Runtime",
                    "requires": "Separate ARM64 project and approval",
                },
            ],
        }

    def package(self, report):
        files = dict(self.files)
        files["diagnosis.json"] = (canonical_json(report), 0o600)
        files["source-bindings.json"] = (
            canonical_json(
                {
                    "root": str(self.root),
                    "inputs": self.inputs,
                    "changes": self.changes,
                    "model_providers": self.model_sources,
                    "material_providers": list(dict.fromkeys(self.material_sources)),
                    "shader_dependency_resolution": "UNKNOWN",
                }
            ),
            0o600,
        )
        files["runtime-readiness.json"] = (
            canonical_json(
                {
                    "kind": "CONFIGURATION_CANDIDATE_NOT_EXECUTABLE",
                    "status": "BLOCKED_NOT_REQUESTED",
                    "image_digest": None,
                    "dependency_lock": None,
                    "argv_candidate": [
                        "python",
                        "-m",
                        "tools.integration",
                        "--mode",
                        "OFFLINE_DEMO",
                        "--device",
                        "cpu",
                        "--offscreen",
                        "--no-legacy-import",
                    ],
                    "live_runs": 0,
                    "network": "none",
                    "remaining": [
                        "ABI",
                        "model mounts",
                        "diagnostics/SQLite writable paths",
                        "input source",
                        "media retention",
                        "exact SHA Runtime approval",
                    ],
                }
            ),
            0o600,
        )
        return files


def assess_agent_adaptation(
    manager,
    agent,
    target,
    *,
    context,
    metadata=(),
    locks=(),
    artifact_reports=(),
    runtime_evidence=None,
    host=None,
    request=None,
):
    """Compose existing backends for any Agent; reports cannot authorize a Runtime.

    Typed source/target/context snapshots are revalidated. Supplied reports are
    diagnostic declarations, never substitute for verified artifacts or grants.
    """
    from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
    from adaptive_agent_harness.contracts.environment import CompatibilityTarget
    from adaptive_agent_harness.contracts.hardware_planning import (
        AdaptationBlocker,
        AgentAdaptationAssessment,
    )
    from adaptive_agent_harness.contracts.profiles import AgentProfile, TargetProfile

    agent = AgentProfile.model_validate_json(agent.model_dump_json())
    target = TargetProfile.model_validate_json(target.model_dump_json())
    context = CompatibilityTarget.model_validate_json(context.model_dump_json())
    if len(metadata) > 4096 or len(artifact_reports) > 4096 or len(locks) > 32:
        raise ValueError("ADAPTATION_INPUT_LIMIT")
    source_sha, target_sha = (
        agent.source.content_sha256,
        content_hash(target.model_dump(mode="json")),
    )
    evidence = runtime_evidence or {}
    if runtime_evidence is not None and (
        evidence.get("agent_source_sha256") != source_sha
        or evidence.get("target_sha256") != target_sha
    ):
        raise ValueError("ADAPTATION_INPUT_BINDING_MISMATCH")
    architecture_aliases = {"amd64": "x86_64", "arm64": "aarch64"}
    expected_arch = target.hardware.platform.architecture.value
    if expected_arch and architecture_aliases.get(
        expected_arch.lower(), expected_arch.lower()
    ) != architecture_aliases.get(context.architecture.lower(), context.architecture.lower()):
        raise ValueError("ADAPTATION_TARGET_CONTEXT_MISMATCH")
    expected_os = target.hardware.platform.os.value
    if (
        expected_os
        and expected_os.casefold()
        != {"linux": "linux", "win32": "windows", "darwin": "darwin"}[context.sys_platform]
    ):
        raise ValueError("ADAPTATION_TARGET_CONTEXT_MISMATCH")
    environment_sha = evidence.get("environment_sha256")
    if environment_sha and content_hash(evidence.get("environment")) != environment_sha:
        raise ValueError("ADAPTATION_ENVIRONMENT_HASH_MISMATCH")
    blockers = []

    def block(code, categories, recovery, *, packages=(), refs=(), approval=False):
        blockers.append(
            AdaptationBlocker(
                code=code,
                categories=tuple(categories),
                packages=tuple(packages),
                evidence=tuple(refs),
                recovery=tuple(recovery),
                approval_required=approval,
                reusability="EXACT_ARTIFACT_ENVIRONMENT_ONLY" if approval else "GENERIC_RULE",
            )
        )

    compatibility = CompatibilityEngine().assess_evidence(agent, target)
    hardware = HarnessSpecificationGenerator().plan_hardware(agent, target)
    try:
        dependency = manager.reconcile_environment(
            agent,
            locks=locks,
            metadata=metadata,
            python_version=context.python_version,
            compatible_tags=context.compatible_tags,
            static_target=context,
        )
    except ValueError as error:
        if str(error) != "DIRECT_DEPENDENCY_REQUIRES_REVIEW":
            raise
        from adaptive_agent_harness.contracts.environment import DependencyReconciliation

        dependency = DependencyReconciliation(
            status="UNKNOWN", search_steps=0, reasons=(str(error),)
        )
        block(
            "DIRECT_DEPENDENCY_REQUIRES_REVIEW",
            ("APPROVAL_REQUIRED", "CONFIGURATION_MISMATCH"),
            (
                "Review the exact source/provenance separately; no URL fetch or implicit installation",
            ),
            approval=True,
        )
    if dependency.status != "SATISFIABLE":
        block(
            "DEPENDENCY_" + dependency.status,
            ("CONFIGURATION_MISMATCH",)
            if dependency.status == "CONFLICT"
            else ("EXTERNAL_ARTIFACT_MISSING", "UNKNOWN"),
            ("Reconcile exact target metadata and artifact provenance; never auto-download",),
            refs=dependency.reasons,
        )
    for row in metadata:
        if row.requires_python is None:
            block(
                "REQUIRES_PYTHON_UNDECLARED",
                ("UNKNOWN", "RUNTIME_BINDING"),
                (
                    "Keep upstream declaration UNKNOWN; review exact target acceptance and bounded import probe",
                ),
                packages=(row.name,),
                refs=(row.sha256,),
            )
    if compatibility.report.verdict.value == "UNSUPPORTED":
        block(
            "HARDWARE_OR_PLATFORM_UNSUPPORTED",
            ("HARDWARE_LIMITATION", "CONFIGURATION_MISMATCH"),
            (
                "Choose an evidence-supported target or constrained candidate; do not erase required mismatches",
            ),
        )
    elif compatibility.report.verdict.value == "UNKNOWN":
        block(
            "HARDWARE_COMPATIBILITY_UNKNOWN",
            ("UNKNOWN",),
            (
                "Supply missing measured/declarative facts; resource simulation is not drone suitability",
            ),
        )
    if not artifact_reports:
        block(
            "ARTIFACT_EVIDENCE_MISSING",
            ("EXTERNAL_ARTIFACT_MISSING", "UNKNOWN"),
            (
                "Bind exact SHA/RECORD/tag/provenance reports; metadata SAT is not artifact verification",
            ),
        )
    for row in artifact_reports:
        artifact = row.get("artifact", {})
        package = artifact.get("name", "UNKNOWN")
        from packaging.utils import parse_wheel_filename
        from packaging.version import Version

        from adaptive_agent_harness.contracts.environment import WheelArtifact

        artifact_model = WheelArtifact.model_validate(artifact)
        tags = parse_wheel_filename(artifact_model.filename)[3]
        if not {str(t) for t in tags}.intersection(context.compatible_tags):
            block(
                "WHEEL_TARGET_TAG_INCOMPATIBLE",
                ("NATIVE_ABI", "CONFIGURATION_MISMATCH"),
                (
                    "Choose an exact ABI/architecture-compatible Artifact; never infer compatibility from package name",
                ),
                packages=(package,),
            )
        observed_machines = {n.get("elf", {}).get("machine") for n in row.get("native_files", ())}
        if any(
            machine is not None
            and machine != (62 if context.architecture in {"x86_64", "AMD64"} else 183)
            for machine in observed_machines
        ):
            block(
                "ELF_TARGET_ARCHITECTURE_MISMATCH",
                ("NATIVE_ABI", "CONFIGURATION_MISMATCH"),
                (
                    "Keep the Artifact blocked; Wheel tag alone cannot override actual ELF architecture",
                ),
                packages=(package,),
            )
        chosen = dependency.selected_versions.get(canonicalize_name(package))
        if chosen and Version(chosen) != Version(artifact_model.version):
            block(
                "ARTIFACT_SELECTED_VERSION_MISMATCH",
                ("CONFIGURATION_MISMATCH",),
                (
                    "Reconcile the exact selected version and immutable Artifact; no silent replacement",
                ),
                packages=(package,),
            )
        if row.get("record", {}).get("record_valid") is not True:
            block(
                "ARTIFACT_INTEGRITY_UNVERIFIED",
                ("UNKNOWN",),
                ("Stop and verify immutable bytes/RECORD before any policy review",),
                packages=(package,),
            )
        for finding in row.get("policy_findings", ()):
            native = finding.startswith("NATIVE_")
            categories = (
                ("NATIVE_ABI", "RUNTIME_BINDING")
                if native
                else ("CONTENT_POLICY", "APPROVAL_REQUIRED")
            )
            if finding.startswith("PYTHON_REQUIREMENT_"):
                categories = ("UNKNOWN", "RUNTIME_BINDING")
            block(
                finding,
                categories,
                (
                    "Preserve original and failed status; generate exact-file/environment review or separate payload exclusion candidate",
                ),
                packages=(package,),
                refs=(artifact.get("sha256", "UNKNOWN"),),
                approval=not native,
            )
    native_dependency = None
    if "native_consumers" in evidence:
        from .oci_rootfs import assess_native_dependency_graph

        native_dependency = assess_native_dependency_graph(
            tuple(evidence["native_consumers"]),
            tuple(evidence.get("native_providers", ())),
            machine=62 if context.architecture in {"x86_64", "AMD64"} else 183,
            roots=evidence.get("native_roots"),
        )
        if native_dependency["missing_sonames"] or native_dependency["architecture_mismatches"]:
            block(
                "NATIVE_CATALOG_INCOMPLETE",
                ("EXTERNAL_ARTIFACT_MISSING", "NATIVE_ABI"),
                (
                    "Bind exact suppliers or evaluate an explicit feature-preserving candidate; catalog is not Loader proof",
                ),
                refs=tuple(native_dependency["missing_sonames"]),
            )
        if (
            native_dependency["consumer_dependencies_unknown"]
            or native_dependency["consumer_version_information_unknown"]
        ):
            block(
                "NATIVE_DEPENDENCY_METADATA_MISSING",
                ("NATIVE_ABI", "UNKNOWN"),
                (
                    "Read actual DT_NEEDED and version declarations; missing fields do not imply no dependencies",
                ),
            )
        if native_dependency["unresolved_versions"]:
            block(
                "NATIVE_VERSION_REQUIREMENT_UNRESOLVED",
                ("NATIVE_ABI", "CONFIGURATION_MISMATCH"),
                (
                    "Match each requested version to its exact SONAME provider, not an unrelated global symbol union",
                ),
            )
    if evidence.get("native_missing_sonames"):
        block(
            "NATIVE_PROVIDER_MISSING",
            ("EXTERNAL_ARTIFACT_MISSING", "NATIVE_ABI"),
            (
                "Evaluate exact suppliers or an explicitly limited feature-preserving subset; no implicit package substitution",
            ),
            refs=tuple(evidence["native_missing_sonames"]),
        )
    if evidence.get("rpath_pending"):
        block(
            "RPATH_SCOPE_REVIEW_REQUIRED",
            ("NATIVE_ABI", "APPROVAL_REQUIRED"),
            (
                "Bind exact ELF SHA, normalized path, providers, permissions and immutable environment; keep default policy",
            ),
            approval=True,
        )
    if evidence.get("configuration_origin") == "MANUAL_CONFIGURATION":
        block(
            "MANUAL_CANDIDATE_FEATURES_UNVERIFIED",
            ("CONFIGURATION_MISMATCH", "UNKNOWN"),
            (
                "Validate feature preservation on independent fixtures and bounded Runtime; do not claim automatic adaptation",
            ),
        )
    specification = None
    if (host is None) != (request is None):
        raise ValueError("ADAPTATION_HARNESS_INPUT_PAIR_REQUIRED")
    if request is not None and compatibility.report.verdict.value != "UNSUPPORTED":
        from adaptive_agent_harness.harness._utils import HarnessError

        try:
            specification = (
                HarnessSpecificationGenerator()
                .generate(
                    agent,
                    target,
                    host,
                    CompatibilityEngine().assess(agent, target),
                    request,
                )
                .model_dump(mode="json")
            )
        except HarnessError as error:
            block(
                "HARNESS_" + error.code,
                ("CONFIGURATION_MISMATCH",),
                (
                    "Fix the explicit image, command, resources or source contract; do not override Generator gates",
                ),
                refs=(str(error),),
            )
    if specification is None or specification.get("static_readiness") != "STATIC_READY":
        block(
            "HARNESS_REVIEW_REQUIRED",
            ("RUNTIME_BINDING", "UNKNOWN"),
            ("Complete image, entrypoint, payload, mount, UID/GID and resource preflight",),
        )
    if not environment_sha:
        block(
            "ENVIRONMENT_BINDING_MISSING",
            ("RUNTIME_BINDING", "UNKNOWN"),
            (
                "Bind the exact base, payload, policy and mount proposal; never substitute another project environment",
            ),
        )
    block(
        "EXACT_RUNTIME_APPROVAL_REQUIRED",
        ("APPROVAL_REQUIRED", "RUNTIME_BINDING"),
        (
            "Create a new exact SHA review and fresh session only when the executor contract is complete",
        ),
        approval=True,
    )
    calls = [
        "CompatibilityEngine.assess_evidence",
        "HarnessSpecificationGenerator.plan_hardware",
        "PortingManager.reconcile_environment",
    ]
    if native_dependency is not None:
        calls.append("oci_rootfs.assess_native_dependency_graph")
    if request is not None and compatibility.report.verdict.value != "UNSUPPORTED":
        calls.append("HarnessSpecificationGenerator.generate")
    return AgentAdaptationAssessment(
        agent_source_sha256=source_sha,
        target_sha256=target_sha,
        environment_sha256=environment_sha,
        backend_calls=tuple(calls),
        compatibility=compatibility.model_dump(mode="json"),
        dependency_result=dependency.model_dump(mode="json"),
        hardware_plan=hardware.model_dump(mode="json"),
        native_dependency_result=native_dependency,
        harness_specification=specification,
        blockers=tuple(blockers),
        execution_readiness="BLOCKED",
    )
