"""Inert, source-bound Camera support package using the existing exclusive writer."""

import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path, PurePosixPath

from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.harness._utils import read_regular, write_package
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.camera_runtime import camera_supervisor_overlay
from adaptive_agent_harness.porting.vision_results import vision_output_columns
from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content


def _pure_member(name: str, body: bytes) -> None:
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or str(path) != name
        or "\\" in name
        or "\x00" in name
    ):
        raise ValueError("PURE_PAYLOAD_PATH")
    if body.startswith(b"\x7fELF") or path.suffix in {".so", ".dll", ".dylib", ".pyc"}:
        raise ValueError("PURE_PAYLOAD_NATIVE_OR_BYTECODE")
    authorize_packaging_content(
        name,
        body,
        name="pure-runtime",
        version="source-bound",
        wheel_sha256=hashlib.sha256(body).hexdigest(),
        runtime_sha256=None,
    )
    if path.suffix == ".py":
        compile(body, name, "exec")  # Syntax only; never run or import the source.


def prepare_pure_runtime_payload(
    root: Path,
    binding: dict,
    source_members: dict[str, bytes],
    *,
    strip_prefix: str = "",
    extra_members: dict[str, bytes] | None = None,
) -> Path:
    """Materialize only previously bound pure bytes into a new inert ZIP, not a Wheel."""
    if (
        set(source_members) != set(binding["files"])
        or not source_members
        or binding.get("content_findings")
    ):
        raise ValueError("PURE_PAYLOAD_SOURCE_SET_OR_POLICY")
    if strip_prefix and not strip_prefix.endswith("/"):
        raise ValueError("PURE_PAYLOAD_PREFIX")
    sources, bodies = {}, {}
    for source, body in source_members.items():
        expected = binding["files"][source]
        if (
            expected.get("elf")
            or hashlib.sha256(body).hexdigest() != expected["sha256"]
            or len(body) != expected["bytes"]
        ):
            raise ValueError("PURE_PAYLOAD_SOURCE_HASH")
        if not source.startswith(strip_prefix):
            raise ValueError("PURE_PAYLOAD_SOURCE_PREFIX")
        name = source[len(strip_prefix) :]
        _pure_member(name, body)
        bodies[name] = body
        sources[name] = {
            "source": source,
            "sha256": expected["sha256"],
            "bytes": len(body),
            "kind": "SOURCE_BINDING",
        }
    if not any(
        n.endswith(("/METADATA", "/PKG-INFO"))
        and hashlib.sha256(b).hexdigest() == binding["metadata_sha256"]
        for n, b in bodies.items()
    ):
        raise ValueError("PURE_PAYLOAD_METADATA_BINDING")
    for name, body in (extra_members or {}).items():
        if not name.startswith("__aah_provenance__/") or name in bodies:
            raise ValueError("PURE_PAYLOAD_EXTRA_SCOPE")
        _pure_member(name, body)
        bodies[name] = body
        sources[name] = {
            "sha256": hashlib.sha256(body).hexdigest(),
            "bytes": len(body),
            "kind": "PROVENANCE_ONLY",
        }
    if len(bodies) > 5000 or sum(map(len, bodies.values())) > 64 * 1024**2:
        raise ValueError("PURE_PAYLOAD_SIZE")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in sorted(bodies.items()):
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = (stat.S_IFREG | 0o444) << 16
            member.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(member, body)
    raw_binding = (json.dumps(binding, sort_keys=True, indent=2) + "\n").encode()
    payload = output.getvalue()
    manifest = {
        "protocol": "PURE_RUNTIME_SOURCE_ZIP_V1",
        "name": binding["name"],
        "version": binding["version"],
        "members": sources,
        "source_binding_sha256": hashlib.sha256(raw_binding).hexdigest(),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "strip_prefix": strip_prefix,
        "runtime_reuse_approved": False,
        "runtime_import_verified": False,
        "execution_authority": False,
        "RECORD": "ORIGINAL_ONLY_IF_PRESENT_PROVENANCE_NOT_A_NEW_WHEEL_RECORD",
    }
    return write_package(
        root,
        binding["name"] + "-runtime",
        {
            "runtime.zip": (payload, 0o444),
            "source-binding.json": (raw_binding, 0o444),
            "manifest.json": (
                (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode(),
                0o444,
            ),
        },
    )


def verify_pure_runtime_payload(root: Path, expected_manifest_sha256: str | None = None) -> dict:
    """Independent byte/path/content verification; never grants target runtime reuse."""
    raw, mode = read_regular(root, "manifest.json", 4 * 1024**2, reject_hardlinks=True)
    if (
        expected_manifest_sha256 is not None
        and hashlib.sha256(raw).hexdigest() != expected_manifest_sha256
    ):
        raise ValueError("PURE_PAYLOAD_MANIFEST_HASH")
    manifest = json.loads(raw)
    binding_raw, binding_mode = read_regular(
        root, "source-binding.json", 4 * 1024**2, reject_hardlinks=True
    )
    binding = json.loads(binding_raw)
    payload, payload_mode = read_regular(root, "runtime.zip", 64 * 1024**2, reject_hardlinks=True)
    if (
        mode != 0o444
        or binding_mode != 0o444
        or payload_mode != 0o444
        or manifest["protocol"] != "PURE_RUNTIME_SOURCE_ZIP_V1"
        or hashlib.sha256(binding_raw).hexdigest() != manifest["source_binding_sha256"]
        or hashlib.sha256(payload).hexdigest() != manifest["payload_sha256"]
        or len(payload) != manifest["payload_bytes"]
    ):
        raise ValueError("PURE_PAYLOAD_IDENTITY")
    if (
        manifest["name"] != binding["name"]
        or manifest["version"] != binding["version"]
        or any(
            manifest[k] is not False
            for k in ("runtime_reuse_approved", "runtime_import_verified", "execution_authority")
        )
    ):
        raise ValueError("PURE_PAYLOAD_AUTHORITY_OR_PACKAGE")
    original = {}
    metadata_found = False
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        infos = archive.infolist()
        if (
            len(infos) > 5000
            or len({i.filename for i in infos}) != len(infos)
            or set(archive.namelist()) != set(manifest["members"])
            or sum(i.file_size for i in infos) > 64 * 1024**2
        ):
            raise ValueError("PURE_PAYLOAD_MEMBER_SET")
        for item in infos:
            if item.external_attr >> 16 != stat.S_IFREG | 0o444:
                raise ValueError("PURE_PAYLOAD_MEMBER_MODE")
            body, row = archive.read(item), manifest["members"][item.filename]
            _pure_member(item.filename, body)
            if hashlib.sha256(body).hexdigest() != row["sha256"] or len(body) != row["bytes"]:
                raise ValueError("PURE_PAYLOAD_MEMBER_HASH")
            if row["kind"] == "SOURCE_BINDING":
                expected = binding["files"].get(row["source"], {})
                prefix = manifest["strip_prefix"]
                if (
                    (prefix and not prefix.endswith("/"))
                    or not row["source"].startswith(prefix)
                    or row["source"][len(prefix) :] != item.filename
                    or row["source"] in original
                    or expected.get("sha256") != row["sha256"]
                    or expected.get("bytes") != row["bytes"]
                    or expected.get("elf")
                ):
                    raise ValueError("PURE_PAYLOAD_ORIGINAL_BINDING")
                original[row["source"]] = row
                metadata_found |= (
                    item.filename.endswith(("/METADATA", "/PKG-INFO"))
                    and row["sha256"] == binding["metadata_sha256"]
                )
            elif row["kind"] != "PROVENANCE_ONLY" or not item.filename.startswith(
                "__aah_provenance__/"
            ):
                raise ValueError("PURE_PAYLOAD_EXTRA_SCOPE")
    if (
        set(original) != set(binding["files"])
        or not metadata_found
        or binding.get("content_findings")
    ):
        raise ValueError("PURE_PAYLOAD_INCOMPLETE_OR_POLICY")
    return {
        "verified": True,
        "files": len(original),
        "provenance_files": len(manifest["members"]) - len(original),
        "payload_sha256": manifest["payload_sha256"],
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "runtime_import_verified": False,
        "execution_authority": False,
    }


def verify_camera_package(root: Path) -> dict:
    raw, _ = read_regular(root, "manifest.json", 1024**2, reject_hardlinks=True)
    manifest = json.loads(raw)
    required = {
        "support/aah-runtime.zip",
        "support/simulation_supervisor_base.py",
        "support/vision_supervisor.py",
        "support/vision_reader.py",
        "support/vision-binding.json",
        "support/zones.json",
        "agent/src/main.py",
        "agent/src/pipeline.py",
        "agent/config.json",
    }
    if (
        manifest.get("protocol") != "VISION_CAMERA_PACKAGE_V1"
        or not required <= set(manifest["files"])
        or stat.S_IMODE(root.stat().st_mode) != 0o555
    ):
        raise ValueError("VISION_PACKAGE_INCOMPLETE")
    observed = set()
    for p in root.rglob("*"):
        if p.is_symlink():
            raise ValueError("VISION_PACKAGE_LINK")
        if p.is_dir():
            if stat.S_IMODE(p.stat().st_mode) != 0o555:
                raise ValueError("VISION_PACKAGE_DIRECTORY_MODE")
            continue
        observed.add(p.relative_to(root).as_posix())
    if observed != set(manifest["files"]) | {"manifest.json"}:
        raise ValueError("VISION_PACKAGE_FILE_SET")
    for name, item in manifest["files"].items():
        raw, mode = read_regular(root, name, 16 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != item["sha256"] or mode != item["mode"]:
            raise ValueError("VISION_PACKAGE_FILE_CHANGED")
    return {
        "verified": True,
        "files": len(manifest["files"]),
        "manifest_sha256": hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest(),
        "scope": "OFFLINE_PACKAGE_BYTES_ONLY",
        "execution_authority": False,
    }


def runtime_source_archive(project: Path) -> bytes:
    archive = io.BytesIO()
    package_source = project / "src/adaptive_agent_harness"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        # zipimport requires explicit directory entries for namespace packages.
        directories = {"adaptive_agent_harness/"}
        for path in package_source.rglob("*.py"):
            parent = Path("adaptive_agent_harness") / path.relative_to(package_source).parent
            while parent.as_posix() != ".":
                directories.add(parent.as_posix() + "/")
                parent = parent.parent
        for directory in sorted(directories):
            z.writestr(directory, b"")
        for p in sorted(package_source.rglob("*.py")):
            rel = p.relative_to(package_source).as_posix()
            raw, _ = read_regular(package_source, rel, 4 * 1024**2, reject_hardlinks=True)
            compile(raw, rel, "exec")  # Syntax only; never import packaged code or Agent.
            z.writestr("adaptive_agent_harness/" + rel, raw)
    return archive.getvalue()


def prepare_camera_package(
    project: Path, output: Path, agent: AgentRegistration, *, zones_sha256: str
) -> Path:
    verify_agent(agent)
    source = Path(agent.source_root)
    files = {}
    for name, expected in (
        agent.analysis.source.file_hashes.items() | agent.supplemental_files.items()
    ):
        raw, _ = read_regular(source, name, 8 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("VISION_AGENT_SOURCE_CHANGED")
        files["agent/" + name] = (raw, 0o444)
    config = json.loads(files["agent/config.json"][0])
    raw, _ = read_regular(source, config["zones_path"], 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != zones_sha256:
        raise ValueError("VISION_ZONES_CHANGED")
    files["support/zones.json"] = (raw, 0o444)
    files["support/aah-runtime.zip"] = (runtime_source_archive(project), 0o444)
    base, _ = read_regular(
        project, "tests/fixtures/px4_simulation/supervisor.py", 1024**2, reject_hardlinks=True
    )
    files["support/simulation_supervisor_base.py"] = (camera_supervisor_overlay(base), 0o444)
    for role in ("supervisor", "reader"):
        files[f"support/vision_{role}.py"] = (
            f"from adaptive_agent_harness.runtime.vision_camera import {role}_main\n"
            f'if __name__ == "__main__":\n    raise SystemExit({role}_main())\n'.encode(),
            0o444,
        )
    binding = {
        "execution_enabled": False,
        "session_id": None,
        "review_sha256": None,
        "image_id": "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc",
        "capture_policy": VisionFilePolicy().model_dump(mode="json"),
        "image_requirement": None,
        "observed_image_provision": None,
        "bridge_argv": None,
        "agent_files": agent.analysis.source.file_hashes | agent.supplemental_files,
        "agent_timeout_seconds": 60,
        "zones_sha256": zones_sha256,
        "output_columns": vision_output_columns(
            source, agent.analysis.source.file_hashes["src/pipeline.py"]
        ),
        "remaining_gates": [
            "Runtime dependency imports",
            "Actual camera topic/QoS/header binding",
            "New exact approved session/profile/mount/command scope",
        ],
    }
    files["support/vision-binding.json"] = (json.dumps(binding, indent=2).encode(), 0o444)
    manifest = {
        "protocol": "VISION_CAMERA_PACKAGE_V1",
        "files": {
            n: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b), "mode": m}
            for n, (b, m) in files.items()
        },
        "source_sha256": agent.analysis.source.content_sha256,
        "execution_authority": False,
        "scope": "OFFLINE_INERT_PACKAGE",
        "runtime_contract": {
            "uid": 65532,
            "gid": 65532,
            "rootfs": "READ_ONLY",
            "mounts": {
                "support": "/opt/harness:ro",
                "agent": "/opt/agent:ro",
                "verified_Helper": ["/opt/harness/gz-camera:ro", "/opt/harness/gz:ro"],
            },
            "PYTHONSAFEPATH": "1",
            "PYTHONPATH_prefix": "/opt/harness/aah-runtime.zip",
            "host_venv_mount": False,
            "work": "/work tmpfs, owned UID65532, mode0700",
            "profile": "Unbound until new exact session review",
            "dependency_payloads_included": False,
        },
    }
    if sum(len(v[0]) for v in files.values()) > 16 * 1024**2:
        raise ValueError("VISION_PACKAGE_SIZE_LIMIT")
    files["manifest.json"] = (json.dumps(manifest, indent=2).encode(), 0o444)
    root = write_package(output, "camera-package", files)
    for p in root.rglob("*"):
        if p.is_dir():
            p.chmod(0o555)
    root.chmod(0o555)
    verify_camera_package(root)
    return root


def prepare_pandas_runtime_payload(root: Path, wheel: WheelArtifact, output: Path) -> dict:
    """Inert ZIP projection, not a repacked Wheel or installation/content exception.

    Keep the original RECORD as provenance outside the payload. Only pandas/tests
    and the original installed RECORD are omitted. Retained bytes are unchanged,
    independently hashed and scanned; never extract/import a native extension.
    """
    import ast

    from adaptive_agent_harness.advisor.acquisition import audit_acquired_wheel
    from adaptive_agent_harness.data.local import regular_file
    from adaptive_agent_harness.porting.build_backends import verify_record_stream
    from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content

    if (wheel.name, wheel.version) != ("pandas", "2.2.2"):
        raise ValueError("PANDAS_RUNTIME_EXACT_IDENTITY")
    verify_record_stream(root, wheel, expanded_limit=128 * 1024**2)
    record, original_audit = audit_acquired_wheel(root, wheel)
    prefix = "pandas-2.2.2.dist-info/"
    retained, excluded, imports = {}, {}, []
    destination = io.BytesIO()
    original_record = None
    with regular_file(root.absolute(), wheel.filename) as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != wheel.sha256:
            raise ValueError("PANDAS_RUNTIME_SOURCE_CHANGED")
        source.seek(0)
        with (
            zipfile.ZipFile(source) as archive,
            zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as payload,
        ):
            for member in archive.infolist():
                if member.is_dir():
                    continue
                name = member.filename
                excluded_member = name.startswith("pandas/tests/") or name == prefix + "RECORD"
                h = hashlib.sha256()
                if excluded_member:
                    with archive.open(member) as body:
                        while chunk := body.read(1024**2):
                            h.update(chunk)
                    excluded[name] = {"sha256": h.hexdigest(), "bytes": member.file_size}
                    if name == prefix + "RECORD":
                        original_record = archive.read(member)
                    continue
                # Reuse unchanged content policy. No exceptions apply to retained members.
                if Path(name).suffix.lower() in {
                    ".py",
                    ".pyi",
                    ".h",
                    ".hpp",
                    ".c",
                    ".cc",
                    ".cpp",
                    ".rs",
                    ".json",
                    ".toml",
                    ".yaml",
                    ".yml",
                    ".cfg",
                    ".ini",
                    ".md",
                    ".pth",
                }:
                    if member.file_size > 16 * 1024**2:
                        raise ValueError("PANDAS_RUNTIME_TEXT_LIMIT")
                    raw = archive.read(member)
                    authorize_packaging_content(
                        name,
                        raw,
                        name=wheel.name,
                        version=wheel.version,
                        wheel_sha256=wheel.sha256,
                        runtime_sha256=None,
                    )
                    if name.endswith(".py"):
                        tree = ast.parse(raw)
                        for node in ast.walk(tree):
                            modules = (
                                [a.name for a in node.names]
                                if isinstance(node, ast.Import)
                                else [node.module or ""]
                                if isinstance(node, ast.ImportFrom)
                                else []
                            )
                            if any(
                                m == "pandas.tests" or m.startswith("pandas.tests.")
                                for m in modules
                            ):
                                imports.append({"path": name, "line": node.lineno})
                if name.endswith(".pth") or Path(name).name in {
                    "sitecustomize.py",
                    "usercustomize.py",
                }:
                    raise ValueError("PANDAS_RUNTIME_STARTUP_HOOK")
                info = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
                info.external_attr = (stat.S_IFREG | 0o444) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with archive.open(member) as body, payload.open(info, "w") as target:
                    while chunk := body.read(1024**2):
                        h.update(chunk)
                        target.write(chunk)
                retained[name] = {"sha256": h.hexdigest(), "bytes": member.file_size}
        source.seek(0)
        if hashlib.file_digest(source, "sha256").hexdigest() != wheel.sha256:
            raise ValueError("PANDAS_RUNTIME_SOURCE_CHANGED")
    if imports or not original_record:
        raise ValueError("PANDAS_RUNTIME_TEST_DEPENDENCY_OR_RECORD")
    if (
        not {prefix + "METADATA", prefix + "WHEEL", prefix + "LICENSE", "pandas/__init__.py"}
        <= retained.keys()
    ):
        raise ValueError("PANDAS_RUNTIME_REQUIRED_FILES")
    raw_payload = destination.getvalue()
    manifest = {
        "protocol": "PANDAS_RUNTIME_PROJECTION_V1",
        "source_wheel": wheel.model_dump(mode="json"),
        "original_record": record,
        "original_policy_findings": list(original_audit.policy_findings),
        "files": retained,
        "excluded": excluded,
        "payload_sha256": hashlib.sha256(raw_payload).hexdigest(),
        "original_RECORD_sha256": hashlib.sha256(original_record).hexdigest(),
        "retained_content_policy": "PASS_NO_EXCEPTIONS",
        "direct_pandas_tests_imports": imports,
        "runtime_compatibility": "UNKNOWN_PENDING_CP312_OCI_IMPORT_AND_AGENT",
        "unsupported": ["pandas.tests and pandas.test()", "Wheel/pip installation of this payload"],
        "execution_authority": False,
        "installation_authority": False,
    }
    write_package(
        output.parent,
        output.name,
        {
            "runtime.zip": (raw_payload, 0o444),
            "original-RECORD.csv": (original_record, 0o444),
            "manifest.json": ((json.dumps(manifest, indent=2) + "\n").encode(), 0o444),
        },
        private=True,
    )
    return manifest


def verify_pandas_runtime_payload(output: Path, manifest_sha256: str) -> dict:
    """Verify a bound projection without claiming it is an installed distribution."""
    raw, _ = read_regular(output, "manifest.json", 2 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise ValueError("PANDAS_PAYLOAD_MANIFEST_CHANGED")
    manifest = json.loads(raw)
    if manifest["protocol"] != "PANDAS_RUNTIME_PROJECTION_V1":
        raise ValueError("PANDAS_PAYLOAD_PROTOCOL")
    payload, _ = read_regular(output, "runtime.zip", 128 * 1024**2, reject_hardlinks=True)
    record, _ = read_regular(output, "original-RECORD.csv", 16 * 1024**2, reject_hardlinks=True)
    if (
        hashlib.sha256(payload).hexdigest() != manifest["payload_sha256"]
        or hashlib.sha256(record).hexdigest() != manifest["original_RECORD_sha256"]
    ):
        raise ValueError("PANDAS_PAYLOAD_CHANGED")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if len(archive.infolist()) != len(manifest["files"]) or set(archive.namelist()) != set(
            manifest["files"]
        ):
            raise ValueError("PANDAS_PAYLOAD_INVENTORY")
        for member in archive.infolist():
            expected = manifest["files"][member.filename]
            if (
                member.filename.startswith("pandas/tests/")
                or member.filename.endswith(".dist-info/RECORD")
                or stat.S_ISLNK(member.external_attr >> 16)
            ):
                raise ValueError("PANDAS_PAYLOAD_EXCLUDED_MEMBER")
            h, count = hashlib.sha256(), 0
            with archive.open(member) as body:
                while chunk := body.read(1024**2):
                    h.update(chunk)
                    count += len(chunk)
                    if count > expected["bytes"]:
                        raise ValueError("PANDAS_PAYLOAD_SIZE")
            if count != expected["bytes"] or h.hexdigest() != expected["sha256"]:
                raise ValueError("PANDAS_PAYLOAD_MEMBER_CHANGED")
    return {
        "verified": True,
        "retained_files": len(manifest["files"]),
        "excluded_files": len(manifest["excluded"]),
        "payload_sha256": manifest["payload_sha256"],
        "runtime_import_verified": False,
        "execution_authority": False,
    }


def _runtime_member_path(name: str) -> str:
    """A Wheel member is relative to one private payload root, never a host path."""
    path = PurePosixPath(name)
    if (
        not name
        or not path.parts
        or path.is_absolute()
        or str(path) != name
        or any(p in {".", ".."} for p in path.parts)
        or "\\" in name
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ValueError("RUNTIME_PAYLOAD_PATH")
    return name


def plan_wheel_runtime_payload(
    sources: list[dict],
    members: list[dict],
    exclusions: list[dict],
    *,
    environment_sha256: str,
    max_bytes: int = 8 * 1024**3,
    wheel_data_policy: str = "REJECT",
    allow_identical_shared_files: bool = False,
    observe=None,
) -> dict:
    """Bind an inert extraction plan; no content exception, installation or extraction."""
    from packaging.utils import canonicalize_name

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting.wheel_policy import credential_scanner_hash

    if (
        len(environment_sha256) != 64
        or any(c not in "0123456789abcdef" for c in environment_sha256)
        or type(max_bytes) is not int
        or not 0 < max_bytes <= 8 * 1024**3
        or not 0 < len(sources) <= 256
        or not 0 < len(members) <= 100_000
        or wheel_data_policy not in {"REJECT", "RETAIN_INERT_ORIGINAL_PATHS"}
        or type(allow_identical_shared_files) is not bool
    ):
        raise ValueError("RUNTIME_PAYLOAD_LIMIT_OR_ENVIRONMENT")
    artifacts = {}
    for reference in sources:
        artifact = WheelArtifact.model_validate(reference["artifact"])
        key = canonicalize_name(artifact.name)
        if key in artifacts:
            raise ValueError("RUNTIME_PAYLOAD_DUPLICATE_PACKAGE")
        path = Path(reference["path"])
        if not path.is_absolute() or path.name != artifact.filename:
            raise ValueError("RUNTIME_PAYLOAD_SOURCE_PATH")
        artifacts[key] = {"path": str(path), "artifact": artifact.model_dump(mode="json")}
    excluded = {}
    for row in exclusions:
        key = (canonicalize_name(row["package"]), _runtime_member_path(row["path"]))
        if key in excluded or row["reason"] not in {"TESTS", "BYTECODE", "STARTUP_HOOK"}:
            raise ValueError("RUNTIME_PAYLOAD_EXCLUSION_SCOPE")
        name = key[1].lower()
        if any(word in name for word in ("license", "copying", "notice", "authors")):
            raise ValueError("RUNTIME_PAYLOAD_LICENSE_EXCLUSION")
        # No arbitrary native/feature pruning: the caller must define a separate contract.
        if not (
            (row["reason"] == "TESTS" and "tests" in PurePosixPath(name).parts)
            or (row["reason"] == "BYTECODE" and name.endswith(".pyc"))
            or (row["reason"] == "STARTUP_HOOK" and name.endswith(".pth"))
        ):
            raise ValueError("RUNTIME_PAYLOAD_EXCLUSION_SCOPE")
        excluded[key] = row["reason"]
    result, destinations, seen, package_counts = [], {}, set(), dict.fromkeys(artifacts, 0)
    shared_files = {}
    for member_index, member in enumerate(members):
        if observe is not None and member_index % 128 == 0:
            observe("PAYLOAD_PLAN_CHECK", 0)
        package = canonicalize_name(member["package"])
        name = _runtime_member_path(member["path"])
        parts = PurePosixPath(name).parts
        if any(p.endswith(".data") for p in parts):
            if (
                wheel_data_policy == "REJECT"
                or len(parts) < 3
                or not parts[0].endswith(".data")
                or parts[1] not in {"data", "scripts", "headers", "purelib", "platlib"}
                or any(p.endswith(".data") for p in parts[1:])
            ):
                raise ValueError("RUNTIME_PAYLOAD_WHEEL_SCHEME_REQUIRES_EXPLICIT_MAPPING")
        key = (package, name)
        digest = member["sha256"]
        size, mode = member["bytes"], member["mode"]
        if (
            package not in artifacts
            or key in seen
            or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
            or type(size) is not int
            or not 0 <= size <= 2 * 1024**3
            or type(mode) is not int
            or stat.S_IFMT(mode) not in {0, stat.S_IFREG}
            or mode & 0o7000
        ):
            raise ValueError("RUNTIME_PAYLOAD_MEMBER_IDENTITY")
        seen.add(key)
        package_counts[package] += 1
        disposition = excluded.get(key)
        if disposition is None:
            identity = (digest, size, 0o555 if mode & 0o111 else 0o444)
            if name in destinations:
                if not allow_identical_shared_files or destinations[name] != identity:
                    raise ValueError("RUNTIME_PAYLOAD_FILE_COLLISION:" + name)
            destinations[name] = identity
            shared_files.setdefault(name, []).append(package)
        result.append(
            {
                "package": package,
                "path": name,
                "sha256": digest,
                "bytes": size,
                "source_mode": mode,
                "mode": 0o555 if mode & 0o111 else 0o444,
                "disposition": "EXCLUDE_" + disposition if disposition else "KEEP",
            }
        )
    if set(excluded) - seen or not all(package_counts.values()):
        raise ValueError("RUNTIME_PAYLOAD_INCOMPLETE_SOURCE_SET")
    for name in destinations:
        if any(str(parent) in destinations for parent in PurePosixPath(name).parents):
            raise ValueError("RUNTIME_PAYLOAD_FILE_DIRECTORY_COLLISION")
    expanded = sum(r["bytes"] for r in result)
    if expanded > max_bytes:
        raise ValueError("RUNTIME_PAYLOAD_EXPANDED_LIMIT")
    plan = {
        "protocol": "INERT_WHEEL_RUNTIME_PAYLOAD_V1",
        "environment_sha256": environment_sha256,
        "scanner_sha256": credential_scanner_hash(),
        "sources": artifacts,
        "members": result,
        "expanded_source_bytes": expanded,
        "payload_bytes": sum(identity[1] for identity in destinations.values()),
        "payload_unique_files": len(destinations),
        "retained_source_bytes": sum(r["bytes"] for r in result if r["disposition"] == "KEEP"),
        "max_bytes": max_bytes,
        "wheel_data_policy": wheel_data_policy,
        "allow_identical_shared_files": allow_identical_shared_files,
        "shared_files": {n: owners for n, owners in shared_files.items() if len(owners) > 1},
        "wheel_scripts_installed_or_rewritten": False,
        "licenses": "PRESERVED_ORIGINAL_BYTES",
        "record": "ORIGINAL_WHEEL_RECORD_PRESERVED_NOT_A_REBUILT_WHEEL",
        "runtime_verified": False,
        "execution_authority": False,
    }
    return {**plan, "plan_sha256": content_hash(plan)}


def wheel_runtime_payload_subject(plan: dict, output: Path, *, recovery=None) -> str:
    """Bind one plan to one new output and the unprivileged materializer identity."""
    import os

    from adaptive_agent_harness.contracts.base import content_hash

    binding = {
        "operation": "INERT_WHEEL_RUNTIME_PAYLOAD_V1",
        "plan_sha256": plan["plan_sha256"],
        "output": str(output.absolute()),
        "uid": os.getuid(),
        "gid": os.getgid(),
    }
    if recovery is not None:
        binding["recovery"] = recovery
    return content_hash(binding)


def _validate_runtime_payload_plan(plan: dict, *, observe) -> None:
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting.wheel_policy import credential_scanner_hash

    observe("PAYLOAD_PLAN_HASH_START", 0)
    body = {k: v for k, v in plan.items() if k != "plan_sha256"}
    if (
        content_hash(body) != plan["plan_sha256"]
        or plan["scanner_sha256"] != credential_scanner_hash()
        or plan["execution_authority"] is not False
        or plan["runtime_verified"] is not False
    ):
        raise ValueError("RUNTIME_PAYLOAD_PLAN_CHANGED")
    observe("PAYLOAD_PLAN_STRUCTURE_START", 0)
    rebuilt = plan_wheel_runtime_payload(
        list(plan["sources"].values()),
        [{**r, "mode": r["source_mode"]} for r in plan["members"]],
        [
            {"package": r["package"], "path": r["path"], "reason": r["disposition"][8:]}
            for r in plan["members"]
            if r["disposition"].startswith("EXCLUDE_")
        ],
        environment_sha256=plan["environment_sha256"],
        max_bytes=plan["max_bytes"],
        wheel_data_policy=plan["wheel_data_policy"],
        allow_identical_shared_files=plan["allow_identical_shared_files"],
        observe=observe,
    )
    if rebuilt != plan:
        raise ValueError("RUNTIME_PAYLOAD_PLAN_CHANGED")
    observe("PAYLOAD_PLAN_VALIDATED", 0)


def _runtime_wheel_record(archive, names):
    """One outer RECORD; vendored RECORDs remain ordinary authenticated members."""
    import csv

    records = [n for n in names if n.count("/") == 1 and n.endswith(".dist-info/RECORD")]
    if len(records) != 1 or archive.getinfo(records[0]).file_size > 16 * 1024**2:
        raise ValueError("RUNTIME_PAYLOAD_RECORD")
    record = {}
    for entry in csv.reader(io.StringIO(archive.read(records[0]).decode())):
        if len(entry) != 3 or entry[0] in record:
            raise ValueError("RUNTIME_PAYLOAD_RECORD")
        record[entry[0]] = entry[1:]
    if set(record) != set(names):
        raise ValueError("RUNTIME_PAYLOAD_RECORD_SET")
    return records[0], record


def _verify_runtime_record_member(name, outer_record, record, digest, total):
    import base64

    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    if name == outer_record:
        if record[name] != ["", ""]:
            raise ValueError("RUNTIME_PAYLOAD_RECORD_SELF")
    elif record[name] != ["sha256=" + encoded, str(total)]:
        raise ValueError("RUNTIME_PAYLOAD_RECORD_HASH")


def inspect_wheel_runtime_payload(plan: dict, *, observe) -> dict:
    """Read source bytes without placement, grants or content exceptions.

    Integrity failures abort. Default content rejections are returned as blockers,
    never reclassified as approved by a proposed contract. The output is a static
    diagnosis and cannot be used as a materialization receipt.
    """
    import os
    from collections import defaultdict

    from adaptive_agent_harness.data.local import regular_file
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    _validate_runtime_payload_plan(plan, observe=observe)
    grouped = defaultdict(dict)
    for row in plan["members"]:
        grouped[row["package"]][row["path"]] = row
    findings, wheels, native = [], [], []
    checked = 0
    for package, reference in plan["sources"].items():
        path, expected = Path(reference["path"]), reference["artifact"]
        no_symlink_ancestors(path)
        with regular_file(path.parent, path.name) as stream:
            before = os.fstat(stream.fileno())
            if before.st_nlink != 1 or before.st_size != expected["size_bytes"]:
                raise ValueError("RUNTIME_PAYLOAD_WHEEL_IDENTITY")
            digest = hashlib.sha256()
            while block := stream.read(1024**2):
                digest.update(block)
                observe("PREFLIGHT_WHEEL_HASH", len(block))
            if digest.hexdigest() != expected["sha256"]:
                raise ValueError("RUNTIME_PAYLOAD_WHEEL_SHA")
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                infos = [i for i in archive.infolist() if not i.is_dir()]
                names = [i.filename for i in infos]
                if len(names) != len(set(names)) or set(names) != set(grouped[package]):
                    raise ValueError("RUNTIME_PAYLOAD_ARCHIVE_MEMBER_SET")
                outer, record = _runtime_wheel_record(archive, names)
                for info in infos:
                    row = grouped[package][info.filename]
                    if (
                        info.file_size != row["bytes"]
                        or info.external_attr >> 16 != row["source_mode"]
                    ):
                        raise ValueError("RUNTIME_PAYLOAD_MEMBER_IDENTITY")
                    total, sample, digest = 0, bytearray(), hashlib.sha256()
                    with archive.open(info) as source:
                        while block := source.read(1024**2):
                            total += len(block)
                            if total > row["bytes"]:
                                raise ValueError("RUNTIME_PAYLOAD_SIZE")
                            digest.update(block)
                            sample.extend(block[: max(0, 4 * 1024**2 - len(sample))])
                            observe("PREFLIGHT_MEMBER_READ_HASH", len(block))
                    if total != row["bytes"] or digest.hexdigest() != row["sha256"]:
                        raise ValueError("RUNTIME_PAYLOAD_MEMBER_SHA")
                    _verify_runtime_record_member(
                        info.filename, outer, record, digest.digest(), total
                    )
                    keep = row["disposition"] == "KEEP"
                    if sample.startswith(b"\x7fELF"):
                        if len(sample) < 20 or sample[4] not in {1, 2} or sample[5] not in {1, 2}:
                            raise ValueError("RUNTIME_PAYLOAD_ELF_HEADER")
                        native.append(
                            {
                                "package": package,
                                "path": row["path"],
                                "sha256": row["sha256"],
                                "elf_class": sample[4],
                                "machine": int.from_bytes(
                                    sample[18:20], "little" if sample[5] == 1 else "big"
                                ),
                                "retained": keep,
                            }
                        )
                    if keep:
                        try:
                            if total > 4 * 1024**2 and not sample.startswith(b"\x7fELF"):
                                raise ValueError("RUNTIME_PAYLOAD_LARGE_CONTENT_REVIEW_REQUIRED")
                            authorize_packaging_content(
                                info.filename,
                                bytes(sample),
                                name=expected["name"],
                                version=expected["version"],
                                wheel_sha256=expected["sha256"],
                                runtime_sha256=plan["environment_sha256"],
                            )
                        except ValueError as error:
                            findings.append(
                                {
                                    "package": package,
                                    "path": row["path"],
                                    "sha256": row["sha256"],
                                    "bytes": total,
                                    "source_mode": row["source_mode"],
                                    "wheel_sha256": expected["sha256"],
                                    "reason": str(error),
                                    "status": "BLOCKED_APPROVAL_REQUIRED",
                                }
                            )
                    checked += 1
                after = os.fstat(stream.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ):
                    raise ValueError("RUNTIME_PAYLOAD_SOURCE_CHANGED_DURING_READ")
            wheels.append({"package": package, "sha256": expected["sha256"], "record": outer})
            observe("PREFLIGHT_WHEEL_VERIFIED", 0)
    return {
        "plan_sha256": plan["plan_sha256"],
        "source_integrity_verified": True,
        "source_members_verified": checked,
        "wheels": wheels,
        "native": native,
        "content_blockers": findings,
        "content_policy_clear": not findings,
        "payload_unique_files": plan["payload_unique_files"],
        "payload_bytes": plan["payload_bytes"],
        "materialized": False,
        "runtime_verified": False,
        "execution_authority": False,
        "exceptions_active": False,
    }


def _runtime_chunks(source, chunk_bytes):
    """Bound each request independently of member size; never read an entire ELF."""
    if type(chunk_bytes) is not int or not 65536 <= chunk_bytes <= 4194304:
        raise ValueError("RUNTIME_PAYLOAD_CHUNK_BOUND")
    while block := source.read(chunk_bytes):
        if len(block) > chunk_bytes:
            raise ValueError("RUNTIME_PAYLOAD_READER_EXCEEDED_CHUNK_BOUND")
        yield block


def materialize_wheel_runtime_payload(
    output: Path,
    plan: dict,
    *,
    authorize,
    observe,
    credential_reviews=(),
    credential_approvals=(),
    inert_content_gate=None,
    recovery=None,
    keep_io_open=False,
) -> dict:
    succeeded = False
    try:
        result = _materialize_wheel_runtime_payload(
            output,
            plan,
            authorize=authorize,
            observe=observe,
            credential_reviews=credential_reviews,
            credential_approvals=credential_approvals,
            inert_content_gate=inert_content_gate,
            recovery=recovery,
        )
        succeeded = True
        return result
    except BaseException as error:
        if recovery is not None:
            import time

            from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

            if type(recovery) is WheelPayloadRecovery:
                recovery.first_error = {
                    "type": type(error).__name__,
                    "reason": str(error),
                    "monotonic": time.monotonic(),
                    "completed_files": recovery.rows,
                    "last_completed_file": recovery.last_completed_file,
                    "last_checkpoint": recovery.last_checkpoint,
                }
        raise
    finally:
        if recovery is not None:
            from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

            if type(recovery) is WheelPayloadRecovery and (not keep_io_open or not succeeded):
                recovery.close()


def _materialize_wheel_runtime_payload(
    output: Path,
    plan: dict,
    *,
    authorize,
    observe,
    credential_reviews=(),
    credential_approvals=(),
    inert_content_gate=None,
    recovery=None,
) -> dict:
    """Exclusive, inert extraction after caller authority; never install/import/load.

    The dispatcher must validate exact review/session/time/budget before authorizing
    the plan digest. A raised error preserves the partial private tree for diagnostics;
    callers must HALT and never reuse that directory or reset the attempt budget.
    """
    import os
    from collections import defaultdict

    from adaptive_agent_harness.data.local import regular_file
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors
    from adaptive_agent_harness.porting.rootfs_io import TimedReader, operation

    _validate_runtime_payload_plan(plan, observe=observe)
    if inert_content_gate is not None:
        from adaptive_agent_harness.porting.wheel_policy import InertPayloadContentGate

        if not isinstance(inert_content_gate, InertPayloadContentGate):
            raise ValueError("RUNTIME_PAYLOAD_EXACT_CONTENT_GATE_REQUIRED")
        inert_content_gate.require_plan(plan)
    if recovery is not None:
        from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

        if type(recovery) is not WheelPayloadRecovery:
            raise ValueError("RUNTIME_PAYLOAD_EXACT_RECOVERY_REQUIRED")
    if (
        authorize(
            wheel_runtime_payload_subject(
                plan, output, recovery=recovery.binding() if recovery is not None else None
            )
        )
        is not True
    ):
        raise ValueError("RUNTIME_PAYLOAD_EXACT_SESSION_AUTHORIZATION_REQUIRED")
    output = output.absolute()
    if ".." in output.parts:
        raise ValueError("RUNTIME_PAYLOAD_OUTPUT_PATH")
    no_symlink_ancestors(output)
    parent = output.parent.stat()
    if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("RUNTIME_PAYLOAD_PRIVATE_PARENT_REQUIRED")
    # Claim even failed attempts. Never remove or restart an existing partial payload.
    output.mkdir(mode=0o700)
    if recovery is not None:
        recovery.start(plan, output, observe=observe)
    diagnostics = recovery.diagnostics if recovery is not None else None
    grouped = defaultdict(dict)
    for row in plan["members"]:
        grouped[row["package"]][row["path"]] = row
    actual, checked = {}, 0
    for package, reference in plan["sources"].items():
        path = Path(reference["path"])
        no_symlink_ancestors(path)
        expected = reference["artifact"]
        with regular_file(path.parent, path.name) as stream:
            before = os.fstat(stream.fileno())
            if before.st_nlink != 1 or before.st_size != expected["size_bytes"]:
                raise ValueError("RUNTIME_PAYLOAD_WHEEL_IDENTITY")
            digest = hashlib.sha256()
            reader = TimedReader(stream, diagnostics, "Archive Read", str(path))
            while block := reader.read(1024**2):
                digest.update(block)
                observe("WHEEL_HASH", len(block))
            if digest.hexdigest() != expected["sha256"]:
                raise ValueError("RUNTIME_PAYLOAD_WHEEL_SHA")
            stream.seek(0)
            with zipfile.ZipFile(
                TimedReader(stream, diagnostics, "Archive Read", str(path))
            ) as archive:
                infos = [i for i in archive.infolist() if not i.is_dir()]
                names = [i.filename for i in infos]
                if len(names) != len(set(names)) or set(names) != set(grouped[package]):
                    raise ValueError("RUNTIME_PAYLOAD_ARCHIVE_MEMBER_SET")
                outer_record, record = _runtime_wheel_record(archive, names)
                for info in infos:
                    if recovery is not None:
                        recovery.before_file()
                    row = grouped[package][info.filename]
                    if (
                        info.file_size != row["bytes"]
                        or info.external_attr >> 16 != row["source_mode"]
                    ):
                        raise ValueError("RUNTIME_PAYLOAD_MEMBER_IDENTITY")
                    # Bound text inspection memory; large binaries are still streamed/hash checked.
                    sample = bytearray()
                    digest = hashlib.sha256()
                    total = 0
                    target = None
                    temporary = None
                    destination = output / _runtime_member_path(info.filename)
                    keep = row["disposition"] == "KEEP"
                    if keep and row["path"] not in actual:
                        folder = output
                        for component in PurePosixPath(info.filename).parts[:-1]:
                            folder = folder / component
                            if not folder.exists():
                                folder.mkdir(mode=0o700)
                            info_dir = folder.lstat()
                            if (
                                not stat.S_ISDIR(info_dir.st_mode)
                                or stat.S_IMODE(info_dir.st_mode) != 0o700
                                or info_dir.st_uid != os.getuid()
                            ):
                                raise ValueError("RUNTIME_PAYLOAD_PRIVATE_DIRECTORY_REQUIRED")
                        if recovery is None:
                            target = destination.open("xb")
                            os.chmod(destination, 0o600)
                        else:
                            temporary, target = recovery.temporary()

                    def cooperate_pending(total, *, temporary=temporary, target=target, row=row):
                        if recovery is None or temporary is None:
                            return

                        def flush_pending():
                            target.flush()
                            with operation(diagnostics, "Pending File fsync", row["path"]):
                                os.fsync(target.fileno())
                            observe("PENDING_FILE_FSYNC", 0)

                        recovery.cooperate(
                            {
                                "path": row["path"],
                                "bytes_read": total,
                                "temporary_name": temporary.name,
                                "published": False,
                            },
                            flush_pending,
                        )

                    try:
                        source_context = (
                            recovery.source(row["path"])
                            if keep and recovery is not None and recovery.reusable(row["path"])
                            else archive.open(info)
                        )
                        with source_context as source:
                            source = TimedReader(source, diagnostics, "Source Read", row["path"])
                            for block in _runtime_chunks(
                                source,
                                (recovery.resource_policy.get("io_strategy") or {}).get(
                                    "chunk_bytes", 1024**2
                                )
                                if recovery is not None and recovery.resource_policy
                                else 1024**2,
                            ):
                                total += len(block)
                                if total > row["bytes"]:
                                    raise ValueError("RUNTIME_PAYLOAD_SIZE")
                                digest.update(block)
                                sample_limit = (
                                    16 * 1024**2
                                    if inert_content_gate is not None
                                    and (expected["sha256"], info.filename)
                                    in inert_content_gate.rows
                                    else 4 * 1024**2
                                )
                                if len(sample) < sample_limit:
                                    sample.extend(block[: sample_limit - len(sample)])
                                if target:
                                    with operation(diagnostics, "File Write", row["path"]):
                                        target.write(block)
                                observe("MEMBER_READ_WRITE_HASH", len(block))
                                cooperate_pending(total)
                        if total != row["bytes"] or digest.hexdigest() != row["sha256"]:
                            raise ValueError("RUNTIME_PAYLOAD_MEMBER_SHA")
                        _verify_runtime_record_member(
                            info.filename, outer_record, record, digest.digest(), total
                        )
                        if keep:
                            cooperate_pending(total)
                            observe("CONTENT_SCAN_START", 0)
                            with operation(diagnostics, "Content Scan", row["path"]):
                                try:
                                    if total > 4 * 1024**2 and not sample.startswith(b"\x7fELF"):
                                        raise ValueError(
                                            "RUNTIME_PAYLOAD_LARGE_CONTENT_REVIEW_REQUIRED"
                                        )
                                    authorize_packaging_content(
                                        info.filename,
                                        bytes(sample)
                                        if total > 4 * 1024**2
                                        else bytes(sample[:total]),
                                        name=expected["name"],
                                        version=expected["version"],
                                        wheel_sha256=expected["sha256"],
                                        runtime_sha256=plan["environment_sha256"],
                                        reviews=credential_reviews,
                                        approvals=credential_approvals,
                                    )
                                except ValueError:
                                    if inert_content_gate is None:
                                        raise
                                    inert_content_gate.authorize(
                                        row, expected, bytes(sample[:total])
                                    )
                            observe("CONTENT_SCAN_FINISHED", 0)
                            if target:
                                target.flush()
                                if recovery is not None:
                                    os.fchmod(target.fileno(), row["mode"])
                                with operation(diagnostics, "File fsync", row["path"]):
                                    os.fsync(target.fileno())
                                observe("FILE_FSYNC", 0)
                    finally:
                        if target:
                            target.close()
                    if keep:
                        if temporary is not None:
                            recovery.publish(temporary, destination, row, observe=observe)
                        elif recovery is None:
                            os.chmod(destination, row["mode"])
                        st = destination.stat()
                        actual[row["path"]] = {
                            "sha256": row["sha256"],
                            "bytes": total,
                            "mode": row["mode"],
                            "uid": st.st_uid,
                            "gid": st.st_gid,
                            "nlink": st.st_nlink,
                        }
                    checked += 1
                after = os.fstat(stream.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ):
                    raise ValueError("RUNTIME_PAYLOAD_SOURCE_CHANGED_DURING_READ")
    with operation(diagnostics, "Directory Scan"):
        directories = [p for p in output.rglob("*") if p.is_dir()]
        directories.sort(key=lambda p: len(p.parts), reverse=True)
    for directory in [*directories, output]:
        no_symlink_ancestors(directory)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with operation(diagnostics, "Directory Sync", str(directory)):
                os.fsync(fd)
                observe("DIRECTORY_FSYNC", 0)
        finally:
            os.close(fd)
    result = {
        "plan_sha256": plan["plan_sha256"],
        "files": actual,
        "directory_syncs": len(directories) + 1,
        "source_members_verified": checked,
        "materialized": True,
        "runtime_verified": False,
        "execution_authority": False,
    }
    if recovery is not None:
        result["recovery"] = recovery.finish(observe=observe)
    return result


def verify_wheel_runtime_payload(
    output: Path, plan: dict, receipt: dict, *, observe, diagnostics=None, hash_buffer_bytes=1048576
) -> dict:
    """Independent disk bytes, exact entry set and permissions; not Loader/Mount proof."""
    import os

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors
    from adaptive_agent_harness.porting.rootfs_io import TimedReader

    if type(hash_buffer_bytes) is not int or not 65536 <= hash_buffer_bytes <= 4194304:
        raise ValueError("RUNTIME_PAYLOAD_HASH_BUFFER_BOUND")

    if (
        receipt["plan_sha256"] != plan["plan_sha256"]
        or content_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
        != plan["plan_sha256"]
    ):
        raise ValueError("RUNTIME_PAYLOAD_VERIFICATION_BINDING")
    no_symlink_ancestors(output)
    root_identity = output.stat()
    if root_identity.st_uid != os.getuid() or stat.S_IMODE(root_identity.st_mode) != 0o700:
        raise ValueError("RUNTIME_PAYLOAD_PRIVATE_ROOT_REQUIRED")
    expected = {r["path"]: r for r in plan["members"] if r["disposition"] == "KEEP"}
    if set(expected) != set(receipt["files"]):
        raise ValueError("RUNTIME_PAYLOAD_RECEIPT_SET")
    directories = {str(p) for n in expected for p in PurePosixPath(n).parents if str(p) != "."}
    found = set()
    for folder, dirs, files in os.walk(output, followlinks=False):
        for name in dirs + files:
            path = Path(folder) / name
            st = path.lstat()
            relative = path.relative_to(output).as_posix()
            if stat.S_ISDIR(st.st_mode):
                if (
                    relative not in directories
                    or stat.S_IMODE(st.st_mode) != 0o700
                    or st.st_uid != os.getuid()
                    or st.st_gid != root_identity.st_gid
                ):
                    raise ValueError("RUNTIME_PAYLOAD_DIRECTORY")
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or relative not in expected:
                raise ValueError("RUNTIME_PAYLOAD_UNSAFE_ENTRY")
            row, observed = expected[relative], receipt["files"][relative]
            if (
                st.st_size != row["bytes"]
                or stat.S_IMODE(st.st_mode) != row["mode"]
                or st.st_uid != observed["uid"]
                or st.st_gid != observed["gid"]
                or st.st_uid != os.getuid()
            ):
                raise ValueError("RUNTIME_PAYLOAD_DISK_IDENTITY")
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                reader = TimedReader(stream, diagnostics, "Payload Read", relative)
                while block := reader.read(hash_buffer_bytes):
                    digest.update(block)
                    observe("INDEPENDENT_DISK_HASH", len(block))
            if digest.hexdigest() != row["sha256"] or observed["sha256"] != row["sha256"]:
                raise ValueError("RUNTIME_PAYLOAD_DISK_SHA")
            found.add(relative)
    if found != set(expected):
        raise ValueError("RUNTIME_PAYLOAD_DISK_SET")
    return {"files_verified": len(found), "integrity_verified": True, "runtime_verified": False}
