"""Plugin-only graph and export guards. No execution, removal or implicit approval."""

import hashlib
import inspect
import json
from pathlib import Path

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

PLUGIN_TARGETS = (
    "OpticalFlowSystem",
    "TemplatePlugin",
    "MovingPlatformController",
    "GenericMotorModelPlugin",
    "BuoyancySystemPlugin",
    "SpacecraftThrusterModelPlugin",
)
PLUGIN_FILES = tuple("lib" + target + ".so" for target in PLUGIN_TARGETS)
SUPPORT_FILE = "libOpticalFlow.so"
ALLOWED_TARGETS = frozenset((*PLUGIN_TARGETS, "px4_gz_msgs", "OpticalFlow", "OpticalFlow-build"))
CAMERA_TARGETS = ("GstCameraSystem",)
CAMERA_ALLOWED_TARGETS = frozenset((*CAMERA_TARGETS, "px4_gz_msgs"))


def validate_plugin_graph(
    graph: dict[str, list[str]], *, camera_only: bool = False
) -> tuple[str, ...]:
    """Visit reviewed roots only; camera recovery cannot rebuild the other plugins."""
    roots = CAMERA_TARGETS if camera_only else PLUGIN_TARGETS
    allowed = CAMERA_ALLOWED_TARGETS if camera_only else ALLOWED_TARGETS
    visited, active = set(), set()

    def visit(name):
        if name not in allowed:
            raise ValueError("PLUGIN_FORBIDDEN_BUILD_DEPENDENCY:" + name)
        if name not in graph:
            raise ValueError("PLUGIN_BUILD_DEPENDENCY_UNRESOLVED:" + name)
        if name in active:
            raise ValueError("PLUGIN_BUILD_DEPENDENCY_CYCLE")
        if name in visited:
            return
        active.add(name)
        for dependency in graph[name]:
            visit(dependency)
        active.remove(name)
        visited.add(name)

    for name in roots:
        visit(name)
    return tuple(sorted(visited))


def read_plugin_codemodel(reply: Path, *, camera_only: bool = False) -> dict[str, list[str]]:
    """Read bounded CMake File API v2 replies without accepting escaping paths."""
    no_symlink_ancestors(reply)

    def read(name):
        if Path(name).name != name or not name.endswith(".json"):
            raise ValueError("PLUGIN_CODEMODEL_PATH_INVALID")
        raw, _ = read_regular(reply, name, 16 * 1024**2, reject_hardlinks=True)
        return json.loads(raw)

    indices = sorted(reply.glob("index-*.json"))
    if len(indices) != 1:
        raise ValueError("PLUGIN_CODEMODEL_SINGLE_FRESH_INDEX_REQUIRED")
    index = read(indices[0].name)
    obj = index["reply"]["codemodel-v2"]
    if obj["version"]["major"] != 2:
        raise ValueError("PLUGIN_CODEMODEL_VERSION_INVALID")
    model = read(obj["jsonFile"])
    if len(model["configurations"]) != 1:
        raise ValueError("PLUGIN_CODEMODEL_CONFIGURATION_INVALID")
    targets = model["configurations"][0]["targets"]
    ids = {row["id"]: row["name"] for row in targets}
    if len(ids) != len(targets) or len(set(ids.values())) != len(targets):
        raise ValueError("PLUGIN_CODEMODEL_DUPLICATE_TARGET")
    graph = {}
    for row in targets:
        data = read(row["jsonFile"])
        if data["id"] != row["id"] or data["name"] != row["name"]:
            raise ValueError("PLUGIN_CODEMODEL_TARGET_ID_CHANGED")
        graph[row["name"]] = [ids[d["id"]] for d in data.get("dependencies", [])]
    validate_plugin_graph(graph, camera_only=camera_only)
    return graph


def verify_plugin_exports(
    directory: Path, records: dict[str, dict], *, camera_only: bool = False
) -> dict:
    """Require the exact export set for the selected recovery scope."""
    required = {"libGstCameraSystem.so"} if camera_only else {*PLUGIN_FILES, SUPPORT_FILE}
    no_symlink_ancestors(directory)
    if set(records) != required or {p.name for p in directory.iterdir()} != required:
        raise ValueError("PLUGIN_EXPORT_SET_MISMATCH")
    total = 0
    for name in sorted(required):
        raw, _ = read_regular(directory, name, 128 * 1024**2, reject_hardlinks=True)
        total += len(raw)
        if total > 512 * 1024**2:
            raise ValueError("PLUGIN_EXPORT_TOTAL_SIZE_EXCEEDED")
        if (
            len(raw) != records[name]["bytes"]
            or hashlib.sha256(raw).hexdigest() != records[name]["sha256"]
        ):
            raise ValueError("PLUGIN_EXPORT_HASH_MISMATCH:" + name)
        if (
            len(raw) < 20
            or raw[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(raw[16:18], "little") != 3
            or int.from_bytes(raw[18:20], "little") != 62
        ):
            raise ValueError("PLUGIN_EXPORT_ELF_AMD64_SHARED_REQUIRED")
    return {
        "status": "EXPORTED_BYTES_VALIDATED",
        "plugins": ["libGstCameraSystem.so"] if camera_only else list(PLUGIN_FILES),
        "support": None if camera_only else SUPPORT_FILE,
        "bytes": total,
        "execution_authority": False,
    }


def plugin_cleanup_disposition(
    *,
    exported: bool,
    evidence_persisted: bool,
    stopped_owned_verified: bool,
    preservation_approved: bool,
) -> str:
    if not stopped_owned_verified:
        return "BLOCKED_STATE_OR_OWNERSHIP_UNCONFIRMED"
    if exported and evidence_persisted:
        return "REMOVE_OWNED"
    return "PRESERVE_STOPPED" if preservation_approved else "BLOCKED_PRESERVATION_APPROVAL_REQUIRED"


def render_guest_graph_helpers() -> str:
    """Stdlib-only copy of the tested graph guard for the isolated build image."""
    header = """import json
from pathlib import Path

def no_symlink_ancestors(path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError("CODEMODEL_SYMLINK")

def read_regular(root, name, limit, **kwargs):
    path = root / name
    no_symlink_ancestors(path)
    def identity(s):
        return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid,
                s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    before = path.stat()
    if not path.is_file() or before.st_nlink != 1 or before.st_size > limit:
        raise ValueError("CODEMODEL_FILE_INVALID")
    raw = path.read_bytes()
    if identity(before) != identity(path.stat()):
        raise ValueError("CODEMODEL_CHANGED")
    return raw, None

"""
    return (
        header
        + "PLUGIN_TARGETS = "
        + repr(PLUGIN_TARGETS)
        + "\n"
        + "ALLOWED_TARGETS = frozenset("
        + repr(tuple(sorted(ALLOWED_TARGETS)))
        + ")\nCAMERA_TARGETS = "
        + repr(CAMERA_TARGETS)
        + "\nCAMERA_ALLOWED_TARGETS = frozenset("
        + repr(tuple(sorted(CAMERA_ALLOWED_TARGETS)))
        + ")\n\n"
        + inspect.getsource(validate_plugin_graph)
        + "\n"
        + inspect.getsource(read_plugin_codemodel)
    )
