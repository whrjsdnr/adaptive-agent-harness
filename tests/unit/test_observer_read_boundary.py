"""No global audit hooks, Setuptools code, Agent imports, subprocess or Docker."""

import codecs
import hashlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import pytest

from adaptive_agent_harness.runtime.read_boundary import ReadBoundary


@pytest.fixture
def inputs(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    source = runtime / "fixture_codec.py"
    source.write_text("value = 17\n")
    hook = tmp_path / "input" / "fixture_hook.py"
    hook.parent.mkdir()
    hook.write_text("# inert fixture, not Setuptools\n")
    files = {}
    for path, category in [(source, "RUNTIME"), (hook, "HOOK")]:
        body = path.read_bytes()
        path.chmod(0o444)
        files[str(path)] = (hashlib.sha256(body).hexdigest(), len(body), category)
    return ReadBoundary(files), source, hook


def test_exact_runtime_and_separate_hook_hashes(inputs):
    boundary, source, hook = inputs
    assert boundary.read_bytes(str(source)) == b"value = 17\n"
    assert boundary.read_bytes(str(hook)).startswith(b"# inert")
    assert [e["source"] for e in boundary.events] == ["RUNTIME", "HOOK"]
    assert all(e["request_read_succeeded"] is True for e in boundary.events)


def test_audit_request_is_not_a_post_read_success(inputs):
    boundary, source, _ = inputs
    boundary.audit("open", (str(source), "r", os.O_RDONLY))
    event = boundary.events[-1]
    assert event["validation_read_succeeded"] is True
    assert event["decision"] == "ALLOW"
    assert event["request_read_succeeded"] is None


@pytest.mark.parametrize(
    "variant", ["traversal", "relative", "double_slash", "leading_double_slash", "fd", "nul"]
)
def test_noncanonical_paths_denied(inputs, variant):
    boundary, source, _ = inputs
    paths = {
        "traversal": str(source.parent / ".." / "runtime" / source.name),
        "relative": source.name,
        "double_slash": str(source).replace("/runtime/", "//runtime/"),
        "leading_double_slash": "/" + str(source),
        "fd": 42,
        "nul": str(source) + "\x00",
    }
    with pytest.raises(PermissionError):
        boundary.audit("open", (paths[variant], "r", 0))
    assert boundary.events[-1]["reason"] == "NON_CANONICAL_PATH"


def test_unapproved_external_read_is_denied_and_path_is_redacted(inputs, tmp_path):
    boundary, _, _ = inputs
    external = tmp_path / "credential-shaped-private-path"
    external.write_text("not a credential")
    with pytest.raises(PermissionError):
        boundary.read_bytes(str(external))
    entry = boundary.events[-1]
    assert not entry["manifest_match"] and entry["normalized_path"] is None
    assert "credential-shaped" not in json.dumps(boundary.events)
    assert entry["request_read_succeeded"] is False


@pytest.mark.parametrize("parent", [False, True])
def test_symlink_component_substitution_denied(inputs, parent):
    boundary, source, _ = inputs
    if parent:
        original = source.parent.with_name("moved")
        source.parent.rename(original)
        source.parent.symlink_to(original, target_is_directory=True)
    else:
        original = source.with_name("original.py")
        source.rename(original)
        source.symlink_to(original)
    with pytest.raises(OSError):
        boundary.read_bytes(str(source))
    assert boundary.events[-1]["decision"] == "DENY"
    assert boundary.events[-1]["validation_errno"] is not None


def test_hardlink_substitution_denied(inputs):
    boundary, source, _ = inputs
    os.link(source, source.with_name("alias.py"))
    with pytest.raises(PermissionError, match="SINGLE_LINK"):
        boundary.read_bytes(str(source))


def test_same_size_hash_change_denied(inputs):
    boundary, source, _ = inputs
    source.chmod(0o644)
    source.write_text("value = 18\n")
    source.chmod(0o444)
    with pytest.raises(PermissionError, match="HASH_MISMATCH"):
        boundary.read_bytes(str(source))
    assert boundary.events[-1]["validation_read_succeeded"] is False
    assert boundary.events[-1]["verifier_read_succeeded"] is True
    assert boundary.events[-1]["request_read_succeeded"] is False


def test_permission_or_size_changes_denied(inputs):
    boundary, source, _ = inputs
    source.chmod(0o644)
    with pytest.raises(PermissionError, match="READONLY"):
        boundary.read_bytes(str(source))
    source.write_text("different size")
    source.chmod(0o444)
    with pytest.raises(PermissionError, match="SIZE_MISMATCH"):
        boundary.read_bytes(str(source))


@pytest.mark.parametrize("mode,flags", [("w", os.O_WRONLY), ("r+", os.O_RDWR), (None, os.O_CREAT)])
def test_write_requests_rejected_without_touching_file(inputs, mode, flags):
    boundary, source, _ = inputs
    with pytest.raises(PermissionError, match="WRITE_FORBIDDEN"):
        boundary.audit("open", (str(source), mode, flags))
    assert source.read_bytes() == b"value = 17\n"


def test_only_manifest_ancestor_directory_listing(inputs):
    boundary, source, _ = inputs
    boundary.audit("os.listdir", (str(source.parent),))
    assert boundary.events[-1]["reason"] == "MANIFEST_ANCESTOR_DIRECTORY"
    with pytest.raises(PermissionError):
        boundary.audit("os.listdir", ("/",))


def test_missing_cache_denied_but_source_fallback_works(inputs):
    boundary, source, _ = inputs
    cache = str(source.parent / "__pycache__" / "fixture_codec.cpython-312.pyc")
    with pytest.raises(FileNotFoundError):
        boundary.audit("open", (cache, "r", 0))
    assert boundary.events[-1]["reason"] == "MISSING_BYTECODE_CACHE_DENIED"
    assert boundary.events[-1]["decision"] == "DENY"
    assert boundary.events[-1]["normalized_path"] == cache
    assert boundary.read_bytes(str(source))


def test_present_unapproved_cache_never_allowed(inputs):
    boundary, source, _ = inputs
    cache = source.parent / "__pycache__" / "fixture_codec.cpython-312.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"invalid cache")
    with pytest.raises(PermissionError):
        boundary.read_bytes(str(cache))
    assert boundary.events[-1]["reason"] == "NOT_IN_MANIFEST"


def test_lazy_codec_import_through_fixture_controlled_open(inputs, monkeypatch):
    boundary, source, _ = inputs
    # A stdlib codec source is copied, not executed as a Setuptools startup hook.
    import encodings

    monkeypatch.setattr(sys, "dont_write_bytecode", True)

    body = (Path(encodings.__file__).parent / "utf_8_sig.py").read_bytes()
    source.chmod(0o644)
    source.write_bytes(body)
    source.chmod(0o444)
    boundary = ReadBoundary({str(source): (hashlib.sha256(body).hexdigest(), len(body), "RUNTIME")})
    observed = []
    original = io.open_code

    def checked_open(path):
        if str(source.parent) in path:
            boundary.audit("open", (path, "r", 0))
            observed.append(path)
        return original(path)

    monkeypatch.setattr(io, "open_code", checked_open)
    # importlib uses the same _io module as io.open_code's implementation.
    import _io

    monkeypatch.setattr(_io, "open_code", checked_open)

    def lookup(name):
        if name != "manifest_fixture_utf8":
            return None
        spec = importlib.util.spec_from_file_location("fixture_codec", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.getregentry()

    codecs.register(lookup)
    try:
        assert codecs.decode(b"\xef\xbb\xbfhello", "manifest_fixture_utf8") == "hello"
    finally:
        codecs.unregister(lookup)
    assert str(source) in observed
    assert any(e["manifest_match"] and e["decision"] == "ALLOW" for e in boundary.events)


def test_verification_budget_and_recursive_audit_do_not_open_boundary(inputs, monkeypatch):
    boundary, source, _ = inputs
    real_open = os.open

    def audited_open(path, flags, **kwargs):
        boundary.audit("open", (path, None, flags))
        return real_open(path, flags, **kwargs)

    monkeypatch.setattr(os, "open", audited_open)
    assert boundary.read_bytes(str(source))
    boundary.max_validation_bytes = boundary.validation_bytes
    with pytest.raises(PermissionError, match="READ_BYTE_BUDGET"):
        boundary.read_bytes(str(source))
    assert not boundary._local.verifying


def test_replacement_during_fd_read_is_denied(inputs, monkeypatch):
    boundary, source, _ = inputs
    read = os.read

    def changed_read(descriptor, count):
        body = read(descriptor, count)
        source.chmod(0o644)
        source.write_text("value = 19\n")
        source.chmod(0o444)
        return body

    monkeypatch.setattr(os, "read", changed_read)
    with pytest.raises(PermissionError, match="CHANGED_DURING"):
        boundary.read_bytes(str(source))


def test_event_overflow_fails_closed(inputs):
    boundary, source, _ = inputs
    boundary.max_events = 1
    boundary.read_bytes(str(source))
    with pytest.raises(PermissionError, match="EVENT_BUDGET"):
        boundary.read_bytes(str(source))
    assert boundary.overflow


def test_manifest_cannot_supply_directory_wildcard_or_invalid_hash():
    for path, digest in [("/runtime/../etc/passwd", "a" * 64), ("/runtime/x", "wrong")]:
        with pytest.raises(ValueError):
            ReadBoundary({path: (digest, 1, "RUNTIME")})


def test_runtime_manifest_hash_binding_and_separate_hook_roles(inputs):
    boundary, source, hook = inputs
    digest, size, _ = boundary.files[str(source)]
    body = json.dumps({"files": {source.name: {"sha256": digest, "size_bytes": size}}}).encode()
    approval = hashlib.sha256(body).hexdigest()
    args = {
        "runtime_root": str(source.parent),
        "hook_files": {str(hook): boundary.files[str(hook)]},
    }
    policy = ReadBoundary.from_runtime_manifest(body, approval, **args)
    assert policy.read_bytes(str(source)) and policy.read_bytes(str(hook))
    with pytest.raises(ValueError, match="APPROVAL_MISMATCH"):
        ReadBoundary.from_runtime_manifest(body + b" ", approval, **args)
    args["hook_files"] = {str(source): (digest, size, "HOOK")}
    with pytest.raises(ValueError, match="OVERLAPPING"):
        ReadBoundary.from_runtime_manifest(body, approval, **args)


def test_logs_are_bounded_even_for_many_long_approved_paths(inputs):
    boundary, source, _ = inputs
    boundary._log_bytes = 32768
    with pytest.raises(PermissionError, match="LOG_BYTE_BUDGET"):
        boundary.read_bytes(str(source))
    assert boundary.overflow


def test_unknown_pth_is_not_automatically_allowed(inputs):
    boundary, source, _ = inputs
    with pytest.raises(PermissionError):
        boundary.audit("open", (str(source.parent / "unapproved.pth"), "r", 0))
    assert boundary.events[-1]["reason"] == "NOT_IN_MANIFEST"


def test_fifo_is_never_read_or_allowed(inputs):
    boundary, source, _ = inputs
    source.unlink()
    os.mkfifo(source, 0o444)
    with pytest.raises(PermissionError, match="REGULAR_SINGLE_LINK"):
        boundary.read_bytes(str(source))
