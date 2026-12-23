"""Archive-only exact-origin exceptions never become runtime or general policy."""

import copy
import hashlib
import io
import stat
import struct
import zipfile

import pytest

from adaptive_agent_harness.porting import arm64_rpath as origin
from adaptive_agent_harness.porting.oci_rootfs import elf_dynamic, elf_dynamic_fields


@pytest.fixture
def scoped_fields():
    name, digest = next(iter(origin.PINNED_ELFS.items()))
    member = "opencv_contrib_python.libs/" + name
    fields = {
        "status": "RAW_DYNAMIC_FIELDS_ONLY",
        "machine": 183,
        "interpreter": None,
        "dynamic_text": "(NEEDED) [libc.so.6]\n(SONAME) [tiny.so]\n(RPATH) [$ORIGIN]",
    }
    approval = {
        "environment": origin.ENVIRONMENT,
        "virtual_root": origin.VIRTUAL_ROOT,
        "wheel_sha256": origin.WHEEL_SHA,
        "runtime_loading_authorized": False,
        "exceptions": [
            {
                "path": member,
                "sha256": digest,
                "DT_RPATH": ["$ORIGIN"],
                "DT_RUNPATH": [],
                "DT_NEEDED": ["libc.so.6"],
                "SONAME": "tiny.so",
                "resolved_directory": origin.resolve_origin(member, "$ORIGIN"),
            }
        ],
    }
    return fields, member, digest, approval


def test_exact_static_scope_retains_original_rpath_and_no_execution(scoped_fields):
    fields, member, digest, approval = scoped_fields
    result = origin.accept(fields, member, digest, artifact_sha=origin.WHEEL_SHA, approval=approval)
    assert result["rpath"] == ["$ORIGIN"]
    assert result["needed"] == ["libc.so.6"]
    assert result["scoped_origin_exception"]["runtime_loading_authorized"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        None,
        "wheel",
        "elf",
        "environment",
        "root",
        "other_package",
        "runpath",
        "needed",
        "escape",
        "runtime",
        "unknown_policy",
    ],
)
def test_pillow_exact_eight_policy_is_distinct_and_cannot_expand(scoped_fields, mutation):
    fields, _, _, opencv_scope = copy.deepcopy(scoped_fields)
    name, digest = next(iter(origin.PILLOW_PINNED_ELFS.items()))
    member = "pillow.libs/" + name
    wheel = origin.PILLOW_WHEEL_SHA
    directory = origin.resolve_origin(member, "$ORIGIN", package="pillow")
    scope = {
        "environment": origin.PILLOW_ENVIRONMENT,
        "wheel_sha256": wheel,
        "virtual_root": "/__aah_static__/pillow/" + wheel,
        "runtime_loading_authorized": False,
        "exceptions": [
            {
                "path": member,
                "sha256": digest,
                "DT_RPATH": ["$ORIGIN"],
                "DT_RUNPATH": [],
                "DT_NEEDED": ["libc.so.6"],
                "SONAME": "tiny.so",
                "resolved_directory": directory,
            }
        ],
    }
    if mutation == "wheel":
        wheel = "0" * 64
    if mutation == "elf":
        digest = "0" * 64
    if mutation == "environment":
        scope["environment"] = origin.ENVIRONMENT
    if mutation == "root":
        scope["virtual_root"] = origin.VIRTUAL_ROOT
    if mutation == "other_package":
        scope = opencv_scope
    if mutation == "runpath":
        fields["dynamic_text"] += "\n(RUNPATH) [$ORIGIN]"
    if mutation == "needed":
        fields["dynamic_text"] = fields["dynamic_text"].replace("libc.so.6", "changed.so")
    if mutation == "escape":
        member = "pillow.libs/../" + name
    if mutation == "runtime":
        scope["runtime_loading_authorized"] = True
    if mutation is not None:
        with pytest.raises(ValueError):
            origin.accept(
                fields,
                member,
                digest,
                artifact_sha=wheel,
                approval=scope,
                package="not_registered" if mutation == "unknown_policy" else "pillow",
            )
    else:
        result = origin.accept(
            fields, member, digest, artifact_sha=wheel, approval=scope, package="pillow"
        )
        assert result["rpath"] == ["$ORIGIN"]
        assert result["scoped_origin_exception"]["environment"] == origin.PILLOW_ENVIRONMENT
        assert result["scoped_origin_exception"]["runtime_loading_authorized"] is False
        with pytest.raises(ValueError):
            origin.accept(fields, member, digest, artifact_sha=wheel, approval=scope)


@pytest.mark.parametrize(
    "field", ["environment", "wheel_sha256", "virtual_root", "runtime_loading_authorized"]
)
def test_approval_cannot_transfer_environment_or_execution(scoped_fields, field):
    fields, member, digest, approval = scoped_fields
    approval[field] = "changed"
    with pytest.raises(ValueError, match="APPROVAL_SCOPE"):
        origin.accept(fields, member, digest, artifact_sha=origin.WHEEL_SHA, approval=approval)


@pytest.mark.parametrize(
    "mutation", ["wheel", "elf", "path", "needed", "runpath", "colon", "entry"]
)
def test_exact_file_dynamic_and_exception_binding(scoped_fields, mutation):
    fields, member, digest, approval = copy.deepcopy(scoped_fields)
    wheel = origin.WHEEL_SHA
    if mutation == "wheel":
        wheel = "0" * 64
    if mutation == "elf":
        digest = "0" * 64
    if mutation == "path":
        member = "other/" + member
    if mutation == "needed":
        fields["dynamic_text"] = fields["dynamic_text"].replace("libc.so.6", "replacement.so")
    if mutation == "runpath":
        fields["dynamic_text"] += "\n(RUNPATH) [$ORIGIN]"
    if mutation == "colon":
        fields["dynamic_text"] = fields["dynamic_text"].replace("[$ORIGIN]", "[$ORIGIN:]")
    if mutation == "entry":
        approval["exceptions"] = []
    with pytest.raises(ValueError):
        origin.accept(fields, member, digest, artifact_sha=wheel, approval=approval)


@pytest.mark.parametrize(
    "member,value",
    [
        ("../opencv_contrib_python.libs/a.so", "$ORIGIN"),
        ("/opencv_contrib_python.libs/a.so", "$ORIGIN"),
        ("opencv_contrib_python.libs/../a.so", "$ORIGIN"),
        ("opencv_contrib_python.libs/a.so", "$ORIGIN/../tmp"),
        ("opencv_contrib_python.libs/a.so", "/tmp"),
        ("other/a.so", "$ORIGIN"),
    ],
)
def test_origin_escape_rejected(member, value):
    with pytest.raises(ValueError, match="PATH_ESCAPE_OR_SCOPE"):
        origin.resolve_origin(member, value)


@pytest.mark.parametrize(
    "mode",
    [stat.S_IFLNK | 0o777, stat.S_IFREG | 0o666, stat.S_IFDIR | 0o777, stat.S_IFREG | 0o4644],
)
def test_links_write_and_setid_modes_rejected(mode):
    info = zipfile.ZipInfo("opencv_contrib_python.libs/a.so")
    info.external_attr = mode << 16
    with pytest.raises(ValueError, match="LINK_OR_WRITABLE_MODE"):
        origin.archive_mode(info)


@pytest.mark.parametrize("mutation", ["hardlink", "symlink", "write", "hash"])
def test_source_archive_identity_rejected_before_zip_or_execution(tmp_path, monkeypatch, mutation):
    path = tmp_path / "source.whl"
    payload = b"bounded nonexecuted fixture"
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(origin, "WHEEL_SHA", digest)
    if mutation == "hardlink":
        (tmp_path / "alias.whl").hardlink_to(path)
    if mutation == "symlink":
        alias = tmp_path / "alias.whl"
        alias.symlink_to(path)
        path = alias
    if mutation == "write":
        path.chmod(0o666)
    if mutation == "hash":
        path.write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError):
        origin.analyze(
            tmp_path, {"filename": path.name, "sha256": digest, "size_bytes": len(payload)}
        )


@pytest.mark.parametrize("position", [768, 4 * 1024**2 + 128])
def test_raw_fields_preserved_but_default_dynamic_policy_still_rejects(position):
    raw = bytearray(position + 128)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, 183)
    struct.pack_into("<Q", raw, 32, 64)
    struct.pack_into("<HH", raw, 54, 56, 2)
    struct.pack_into("<IIQQQQQQ", raw, 64, 1, 0, 0, 0, 0, len(raw), len(raw), 4096)
    struct.pack_into("<IIQQQQQQ", raw, 120, 2, 0, 512, 512, 0, 64, 64, 8)
    strings = b"$ORIGIN\0"
    raw[position : position + len(strings)] = strings
    for i, (tag, value) in enumerate([(5, position), (10, len(strings)), (15, 0), (0, 0)]):
        struct.pack_into("<qQ", raw, 512 + i * 16, tag, value)
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a.so", raw)
    with zipfile.ZipFile(memory) as archive:
        fields = origin.raw_member_fields(archive, archive.getinfo("a.so"))["fields"]
    assert fields["machine"] == 183
    assert fields["dynamic_text"] == "(RPATH) [$ORIGIN]"
    assert elf_dynamic_fields(bytes(raw), bytes(raw[512:576])) == fields
    with pytest.raises(ValueError, match="UNSAFE_SEARCH_PATH"):
        elf_dynamic(bytes(raw), bytes(raw[512:576]))
