"""Offline ARM64 publisher candidates and fail-closed deployment contracts.

Publisher JSON is acquisition evidence, never an acquired Wheel, RECORD, native
loader result or execution grant. Target GLIBC is deliberately independent of
the machine running this analyzer.
"""

import hashlib
import json
import re
import zipfile
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags, parse_tag
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts.arm64 import Arm64LockPreparation, Arm64PackageBinding
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DistributionMetadata,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.profiles import AgentProfile
from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver
from adaptive_agent_harness.porting.px4_runtime_bundle import resolve_image_file

ARM64_ROOTS = (
    ("contourpy", "1.3.3"),
    ("fonttools", "4.65.0"),
    ("kiwisolver", "1.5.1"),
    ("matplotlib", "3.8.4"),
    ("numpy", "1.26.4"),
    ("opencv-contrib-python", "4.10.0.84"),
    ("pandas", "2.2.2"),
    ("pillow", "12.3.0"),
    ("pydantic-core", "2.46.5"),
)


def native_base_inventory(reports: tuple[dict, ...], entries: dict) -> dict:
    """Join exact SONAME inventories without emulating dynamic-linker search.

    A vendored renamed SONAME is not a substitute for a system SONAME. Even an
    exact catalog hit still needs search-path, symbol-version and import proof.
    Image links are resolved in the virtual RootFS, never on the host.
    """
    providers: dict[str, list[dict]] = {}
    consumers = []
    rejected = []
    for path, item in sorted(entries.items()):
        elf = item.get("elf", {})
        if item.get("kind") != "regular" or not elf.get("soname"):
            continue
        if (
            elf.get("machine") != 183
            or elf.get("status") != "STATIC_PARSED"
            or not re.fullmatch(r"[a-f0-9]{64}", item.get("sha256") or "")
            or not item.get("mode", 0) & 0o004
            or item.get("mode", 0) & 0o7022
        ):
            rejected.append({"path": path, "reason": "ARCH_HASH_MODE_OR_ELF_UNVERIFIED"})
            continue
        # Check every actual directory, including resolved aliases such as /lib.
        parents = Path(path).parents
        if any(
            entries.get(str(parent), {}).get("kind") != "directory"
            or entries[str(parent)].get("mode", 0) & 0o7022
            or not entries[str(parent)].get("mode", 0) & 0o001
            for parent in parents
            if str(parent) != "."
        ):
            rejected.append({"path": path, "reason": "PARENT_ACCESS_OR_WRITABILITY_UNVERIFIED"})
            continue
        resolved = resolve_image_file(entries, "/" + path)
        provider = {
            "origin": "BASE",
            "path": resolved,
            "sha256": item["sha256"],
            "mode": item["mode"],
            "uid": item.get("uid"),
            "gid": item.get("gid"),
            "elf": elf,
        }
        providers.setdefault(elf["soname"], []).append(provider)
        consumers.append(provider)
    for report in reports:
        artifact = report["artifact"]
        for native in report["native_files"]:
            elf = native["elf"]
            if (
                elf.get("machine") != 183
                or elf.get("status") != "STATIC_PARSED"
                or not re.fullmatch(r"[a-f0-9]{64}", native.get("sha256") or "")
            ):
                raise ValueError("ARM64_NATIVE_STATIC_EVIDENCE_REQUIRED")
            member = native["path"]
            if Path(member).is_absolute() or ".." in Path(member).parts:
                raise ValueError("ARM64_NATIVE_MEMBER_ESCAPE")
            provider = {
                "origin": artifact["name"],
                "artifact_sha256": artifact["sha256"],
                "path": member,
                "sha256": native["sha256"],
                "elf": elf,
            }
            consumers.append(provider)
            if elf.get("soname"):
                providers.setdefault(elf["soname"], []).append(provider)
    dependencies = []
    for consumer in consumers:
        for needed in consumer["elf"].get("needed", []):
            candidates = providers.get(needed, [])
            dependencies.append(
                {
                    "consumer": {k: v for k, v in consumer.items() if k != "elf"},
                    "needed": needed,
                    "rpath": consumer["elf"].get("rpath", []),
                    "runpath": consumer["elf"].get("runpath", []),
                    "candidates": [{k: v for k, v in p.items() if k != "elf"} for p in candidates],
                    "status": "CATALOG_BOUND_NOT_LOADER_VERIFIED"
                    if candidates
                    else "PROVIDER_MISSING_FROM_BOUND_INPUTS",
                }
            )
    return {
        "scope": "HASH_BOUND_BASE_AND_WHEEL_SONAME_CATALOG_ONLY",
        "dependencies": dependencies,
        "missing_sonames": sorted({r["needed"] for r in dependencies if not r["candidates"]}),
        "rejected_base_providers": rejected,
        "ambiguous_sonames": sorted(k for k, rows in providers.items() if len(rows) > 1),
        "symbol_versions": "UNKNOWN",
        "runtime_search_order": "NOT_VERIFIED_RPATH_INHERITANCE_RUNPATH_DIRECT_DEPS_DIFFER",
        "runtime_mount_access": "NOT_RUN",
        "runtime_verified": False,
        "execution_authority": False,
    }


def native_search_requirements(reports: tuple[dict, ...]) -> dict:
    """Catalog SONAME candidates, never equate a catalog match with loader resolution."""
    providers: dict[str, list[str]] = {}
    for report in reports:
        for native in report["native_files"]:
            elf = native["elf"]
            if elf.get("machine") != 183 or elf.get("status") != "STATIC_PARSED":
                raise ValueError("ARM64_NATIVE_STATIC_EVIDENCE_REQUIRED")
            if elf.get("soname"):
                providers.setdefault(elf["soname"], []).append(
                    report["artifact"]["name"] + ":" + native["path"]
                )
    dependencies = []
    for report in reports:
        for native in report["native_files"]:
            elf = native["elf"]
            for needed in elf.get("needed", []):
                candidates = sorted(providers.get(needed, []))
                dependencies.append(
                    {
                        "consumer": report["artifact"]["name"] + ":" + native["path"],
                        "needed": needed,
                        "catalog_candidates": candidates,
                        "status": "CATALOG_CANDIDATE_NOT_LOADER_VERIFIED"
                        if candidates
                        else "BASE_OR_EXTERNAL_PROVIDER_REQUIRED",
                    }
                )
    floors = {}
    for report in reports:
        versions = []
        for tag in parse_wheel_filename(report["artifact"]["filename"])[3]:
            platform = tag.platform.replace("manylinux2014_", "manylinux_2_17_")
            match = re.fullmatch(r"manylinux_(\d+)_(\d+)_aarch64", platform)
            if match:
                versions.append(tuple(map(int, match.groups())))
        floors[report["artifact"]["name"]] = list(min(versions)) if versions else None
    return {
        "dependencies": dependencies,
        "external_sonames": sorted(
            {r["needed"] for r in dependencies if not r["catalog_candidates"]}
        ),
        "ambiguous_sonames": sorted(n for n, paths in providers.items() if len(paths) > 1),
        "GLIBC_GLIBCXX_symbol_versions": "UNKNOWN_NOT_DERIVED_FROM_WHEEL_TAGS",
        "NumPy_ABI": "UNKNOWN_IMPORT_REQUIRED",
        "actual_loading": "NOT_RUN",
        "declared_manylinux_minimum_per_wheel": floors,
        "manylinux_is_symbol_or_loader_verification": False,
    }


def native_root_requirements(inventory: dict, roots: tuple[tuple[str, str], ...]) -> dict:
    """Separate linked root requirements from optional-plugin catalog requirements.

    Following every catalog candidate is conservative; neither reachability nor
    absence from this graph predicts dlopen, runtime search or import success.
    """
    edges: dict[tuple[str, str], list[dict]] = {}
    nodes = set()
    for row in inventory["dependencies"]:
        consumer = row["consumer"]
        key = consumer["origin"], consumer["path"]
        edges.setdefault(key, []).append(row)
        nodes.add(key)
        nodes.update((p["origin"], p["path"]) for p in row["candidates"])
    if not roots or any(root not in nodes for root in roots):
        raise ValueError("ARM64_NATIVE_ROOT_NOT_BOUND")
    todo, visited, missing = list(roots), set(), set()
    while todo:
        key = todo.pop()
        if key in visited:
            continue
        visited.add(key)
        for row in edges.get(key, []):
            if not row["candidates"]:
                missing.add(row["needed"])
            todo.extend((p["origin"], p["path"]) for p in row["candidates"])
    return {
        "scope": "STATIC_DT_NEEDED_CATALOG_REACHABILITY_NOT_DLOPEN_OR_IMPORT",
        "roots": [list(root) for root in roots],
        "reachable_files": [list(key) for key in sorted(visited)],
        "missing_sonames": sorted(missing),
        "other_catalog_missing_sonames": sorted(set(inventory["missing_sonames"]) - missing),
        "runtime_verified": False,
    }


def dependency_lock_preparation(
    reports: tuple[dict, ...],
    pure_bindings: tuple[dict, ...],
    reconciliation: dict,
    observation: dict,
) -> Arm64LockPreparation:
    """Merge verified acquisition/source inventories while preserving runtime gates."""
    identities = [(r["artifact"]["name"], r["artifact"]["version"]) for r in reports]
    if sorted(identities) != sorted(ARM64_ROOTS) or not all(
        r["static_artifact_verified"] and r["record"]["record_valid"] for r in reports
    ):
        raise ValueError("ARM64_NINE_VERIFIED_ARTIFACTS_REQUIRED")
    packages = []
    for report in reports:
        a = WheelArtifact.model_validate(report["artifact"]).model_dump(mode="json")
        tags = parse_wheel_filename(a["filename"])[3]
        platforms = sorted({t.platform for t in tags if t.platform.endswith("_aarch64")})
        if not platforms or any(not tag.platform.endswith("_aarch64") for tag in tags):
            raise ValueError("ARM64_TARGET_WHEEL_REQUIRED")
        allowed = set(cpython_tags((3, 12), platforms=platforms)) | set(
            compatible_tags((3, 12), interpreter="cp312", platforms=platforms)
        )
        if not tags & allowed:
            raise ValueError("ARM64_CPYTHON312_WHEEL_REQUIRED")
        projected = report.get("artifact_form") == "PANDAS_RUNTIME_PROJECTION"
        packages.append(
            Arm64PackageBinding(
                name=a["name"],
                version=a["version"],
                architecture="aarch64",
                artifact_sha256=a["sha256"],
                digest_kind="WHEEL_SHA256",
                requires_python=report["requires_python"],
                requirements=tuple(report["requirements"]),
                supplier=a.get("source_url") or "UNKNOWN",
                source=report.get("artifact_source_path", a["filename"]),
                metadata_sha256=a["metadata_sha256"],
                native_files=tuple(report["native_files"]),
                projection_scope=report.get("projection_scope"),
                wheel_tags=tuple(sorted(map(str, parse_wheel_filename(a["filename"])[3]))),
                content_policy="PASS_STATIC",
                static_scope="PANDAS_396_FILE_PROJECTION_ONLY_ORIGINAL_CONTENT_BLOCKED"
                if projected
                else "VERIFIED_WHEEL_STATIC_ONLY",
            )
        )
    packages.extend(Arm64PackageBinding.model_validate(row) for row in pure_bindings)
    for package in packages:
        if package.name == "pandas" and (
            not package.projection_scope
            or package.projection_scope.get("files") != 396
            or package.projection_scope.get("source_wheel_sha256") != package.artifact_sha256
        ):
            raise ValueError("ARM64_PANDAS_PROJECTION_BINDING_REQUIRED")
    names = [canonicalize_name(p.name) for p in packages]
    if len(set(names)) != len(names):
        raise ValueError("ARM64_DUPLICATE_PACKAGE_BINDING")
    blockers = [
        "ARM64_BASE_IMAGE_DIGEST_UNBOUND",
        "ARM64_PYTHON_LOADER_GLIBC_GLIBCXX_UNVERIFIED",
        "NUMPY_AND_NATIVE_RUNTIME_ABI_UNVERIFIED",
        "ARM64_RUNTIME_REUSE_AND_MOUNT_APPROVAL_REQUIRED",
        "ROS2_JAZZY_AND_SENSOR_NATIVE_RUNTIME_UNBOUND",
    ]
    required = {
        "cycler",
        "packaging",
        "pyparsing",
        "python-dateutil",
        "pytz",
        "tzdata",
        "six",
        "pydantic",
        "annotated-types",
        "typing-extensions",
        "typing-inspection",
    }
    blockers.extend("REQUIRED_PACKAGE_MISSING:" + n for n in sorted(required - set(names)))
    if reconciliation.get("status") != "SATISFIABLE" or reconciliation.get("reasons"):
        blockers.append("TARGET_RESOLVER_CLOSURE_INCOMPLETE")
    for p in packages:
        if p.content_policy != "PASS_STATIC":
            blockers.append("CONTENT_POLICY_REVIEW_REQUIRED:" + p.name)
        if p.requires_python is None:
            blockers.append("REQUIRES_PYTHON_UNKNOWN:" + p.name)
        elif "3.12.3" not in SpecifierSet(p.requires_python):
            blockers.append("REQUIRES_PYTHON_INCOMPATIBLE:" + p.name)
        if p.digest_kind == "FILE_INVENTORY_MANIFEST_SHA256":
            blockers.append("RUNTIME_SUBSET_MATERIALIZATION_AND_SOURCE_REVIEW_REQUIRED:" + p.name)
        if p.supplier in {"LOCAL_PROVENANCE_UNCONFIRMED", "UNKNOWN"}:
            blockers.append("SUPPLIER_PROVENANCE_UNCONFIRMED:" + p.name)
    return Arm64LockPreparation(
        packages=tuple(packages),
        resolver=reconciliation,
        native_search=native_search_requirements(reports),
        runtime_observation=observation,
        blockers=tuple(blockers),
    )


def project_source_constraints(agent: AgentProfile, lock: dict) -> dict:
    """Reuse Resolver with ARM markers; source metadata cannot establish target closure."""
    metadata, entries = [], []
    for row in lock["packages"]:
        entries.append(
            f"[[package]]\nname = {json.dumps(row['name'])}\nversion = {json.dumps(row['version'])}\n"
        )
        if row.get("binding_path"):
            binding = json.loads(Path(row["binding_path"]).read_bytes())
            requirements = binding["requirements"]
            digest = binding["metadata_sha256"]
        else:
            with zipfile.ZipFile(row["artifact_path"]) as archive:
                names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
                if len(names) != 1 or archive.getinfo(names[0]).file_size > 1024**2:
                    raise ValueError("ARM64_SOURCE_METADATA_LIMIT")
                raw = archive.read(names[0])
            requirements = BytesParser().parsebytes(raw).get_all("Requires-Dist", [])
            digest = hashlib.sha256(raw).hexdigest()
        metadata.append(
            DistributionMetadata(
                name=row["name"],
                version=row["version"],
                requires_python=row.get("requires_python"),
                requirements=tuple(requirements),
                sha256=digest,
                reference="SOURCE_X86_METADATA_ONLY",
                origin="UNBOUND_CACHE",
            )
        )
    context = CompatibilityTarget(
        python_version="3.12.3", architecture="aarch64", compatible_tags=("py3-none-any",)
    )
    resolved = EnvironmentDependencyResolver().reconcile(
        agent,
        locks=("\n".join(entries).encode(),),
        python_version=context.python_version,
        compatible_tags=context.compatible_tags,
        metadata=tuple(metadata),
        static_target=context,
    )
    return {
        "scope": "SOURCE_X86_METADATA_PROJECTED_WITH_ARM64_MARKERS_NOT_TARGET_CLOSURE",
        "result": resolved.model_dump(mode="json"),
        "target_artifacts_verified": False,
        "dependency_lock_verified": False,
    }


def metadata_candidates(raw: bytes, name: str, version: str) -> dict:
    """Select compatible Python tags on aarch64; do not infer target GLIBC."""
    if (name, version) not in ARM64_ROOTS:
        raise ValueError("ARM64_UNREVIEWED_PACKAGE")
    if len(raw) > 4 * 1024**2:
        raise ValueError("ARM64_METADATA_SIZE")
    data = json.loads(raw)
    info = data["info"]
    if canonicalize_name(info["name"]) != name or info["version"] != version:
        raise ValueError("ARM64_METADATA_IDENTITY")
    requires = info.get("requires_dist")
    if requires is not None:
        if not isinstance(requires, list) or len(requires) > 256:
            raise ValueError("ARM64_METADATA_REQUIREMENTS")
        if any(Requirement(r).url for r in requires):
            raise ValueError("ARM64_DIRECT_REFERENCE")
    rows = data["urls"]
    if not isinstance(rows, list) or len(rows) > 4096:
        raise ValueError("ARM64_METADATA_FILES")
    candidates, filenames = [], set()
    for row in rows:
        if row.get("packagetype") != "bdist_wheel" or row.get("yanked") is not False:
            continue
        filename = row["filename"]
        if filename in filenames:
            raise ValueError("ARM64_DUPLICATE_FILENAME")
        filenames.add(filename)
        wn, wv, _, tags = parse_wheel_filename(filename)
        if wn != name or wv != Version(version):
            raise ValueError("ARM64_WHEEL_IDENTITY")
        platforms = {
            t.platform
            for t in tags
            if re.fullmatch(r"(?:manylinux_2_\d+|manylinux2014)_aarch64", t.platform)
            or t.platform == "any"
        }
        if not platforms:
            # Empty platform lists default to the analyzer host in packaging.
            # A rejected ARM tag must never fall back to x86 sys_tags().
            continue
        accepted = set(cpython_tags((3, 12), platforms=sorted(platforms))) | set(
            compatible_tags((3, 12), interpreter="cp312", platforms=sorted(platforms))
        )
        matched = tags & accepted
        if not matched:
            continue
        constraints = [info.get("requires_python"), row.get("requires_python")]
        if any(c and Version("3.12.3") not in SpecifierSet(c) for c in constraints):
            continue
        url = urlsplit(row["url"])
        if (
            url.scheme != "https"
            or url.hostname != "files.pythonhosted.org"
            or url.username
            or url.password
            or url.port
            or url.query
            or url.fragment
            or not url.path.startswith("/packages/")
            or "%" in url.path
            or ".." in url.path.split("/")
            or "\\" in url.path
            or url.path.rsplit("/", 1)[-1] != filename
        ):
            raise ValueError("ARM64_WHEEL_SOURCE")
        sha, size = row["digests"]["sha256"], row["size"]
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ValueError("ARM64_WHEEL_HASH")
        if type(size) is not int or not 0 < size <= 128 * 1024**2:
            raise ValueError("ARM64_WHEEL_SIZE")
        candidates.append(
            dict(
                filename=filename,
                url=row["url"],
                sha256=sha,
                size_bytes=size,
                tags=sorted(map(str, matched)),
                requires_python=row.get("requires_python"),
                python_constraint_known=all(constraints),
                status="ARM64_ARTIFACT_REQUIRED",
                GLIBC="UNKNOWN_TARGET_BASELINE",
                ELF_RECORD_content_ABI_verified=False,
            )
        )
    return {
        "name": name,
        "version": version,
        "metadata_sha256": hashlib.sha256(raw).hexdigest(),
        "requires_dist": requires,
        "target": "CPython3.12_Linux_aarch64",
        "candidates": sorted(candidates, key=lambda c: c["filename"]),
        "status": "CANDIDATES_IDENTIFIED" if candidates else "NO_COMPATIBLE_WHEEL_IN_METADATA",
        "dependency_lock_verified": False,
        "execution_authority": False,
    }


def classify_dependency(row: dict) -> dict:
    """Classify evidence separately from future replacement availability."""
    source = row["status"]
    if source.startswith("INCOMPATIBLE"):
        verdict = "ARM64_INCOMPATIBLE"
    elif source == "STATIC_PURE_PYTHON_CANDIDATE_REUSE_APPROVAL_REQUIRED":
        tags = {tag for value in row.get("wheel_tags", []) for tag in parse_tag(value)}
        accepted = set(compatible_tags((3, 12), interpreter="cp312", platforms=["any"]))
        verdict = "ARM64_STATIC_COMPATIBLE" if tags & accepted else "ARM64_ABI_UNKNOWN"
    else:
        verdict = "ARM64_ABI_UNKNOWN"
    return {
        **row,
        "source_classification": verdict,
        "replacement_requirement": "ARM64_ARTIFACT_REQUIRED"
        if verdict == "ARM64_INCOMPATIBLE"
        else "TARGET_CONTENT_AND_REUSE_REVIEW_REQUIRED",
        "runtime_verified": False,
        "reuse_approved": False,
    }


def runtime_contract(audit: dict, hardware_plan: dict) -> dict:
    """Compose the existing Generator plan; missing image/closure blocks materialization."""
    return {
        "status": "BLOCKED_NOT_EXECUTABLE",
        "hardware_profile_scope": "RESOURCE_SIMULATION_NOT_DEVICE",
        "profiles": {
            "generic_linux_arm64": "DECLARED",
            "cpu_only_vision": "PLANNED",
            "ros2_jazzy_arm64": "UNKNOWN_NO_TARGET_RUNTIME",
            "camera_adapter": "EXISTING_CONTRACT_TARGET_NATIVE_ABI_UNKNOWN",
            "device_identity": None,
            "power_frequency_storage_sensors": None,
        },
        "generator_hardware_plan": hardware_plan,
        "dependencies": [classify_dependency(r) for r in audit["packages"]],
        "resources": {"cpu_cores": 2, "ram_bytes": 3 * 1024**3, "pids": 128, "network": "none"},
        "platform": "linux/arm64",
        "python": "3.12",
        "image_digest": None,
        "dynamic_loader": "/lib/ld-linux-aarch64.so.1 (required, not observed)",
        "dependency_lock_verified": False,
        "harness_generated": False,
        "entrypoint": "Existing Generated Harness -> unchanged src/main.py; target paths unbound",
        "input": {
            "width": 384,
            "height": 288,
            "fps": 30,
            "frames": 120,
            "storage_bytes": 64 * 1024**2,
        },
        "required_gates": [
            "Official target metadata and verified Wheel RECORD/content/ELF183",
            "ARM64 marker resolution, strict versions and complete transitive artifacts",
            "Pin ARM64 image/Python/GLIBC/GLIBCXX; no x86 native reuse",
            "Generator revalidation and exact UID/Mount/noexec/native execution paths",
            "New exact SHA session for QEMU/import/AVI/Agent/SQLite/Audit/Cleanup",
        ],
        "emulation_is_real_device_performance": False,
        "deployment_manifest": audit["deployment_manifest"],
        "rollback_plan": audit["rollback_plan"],
        "execution_authority": False,
    }
