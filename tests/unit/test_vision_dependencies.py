"""Offline content authority, bounded extraction and semantic acceptance failures."""

import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts.vision_dependency_guest import materialize

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
)
from adaptive_agent_harness.porting import vision_dependencies as deps
from adaptive_agent_harness.porting.bridge_integration import require_bridge_grants
from adaptive_agent_harness.porting.wheel_policy import credential_matches, credential_scanner_hash


@pytest.mark.parametrize("kind", ["OCI_IMPORT", "STATIC_METADATA", "HOST_PY310"])
def test_agent_exact_pin_requires_same_oci_import_not_static_or_host(kind):
    row = {
        "version": "2.2.2",
        "evidence": kind,
        "image_id": "image",
        "python": [3, 12],
        "source_sha256": "a" * 64,
    }
    result = deps.assess_agent_dependencies("pandas==2.2.2", {"pandas": row}, image_id="image")
    assert result["launch_blocked"] is (kind != "OCI_IMPORT")
    assert not result["Agent_execution_verified"] and not result["execution_authority"]
    row["image_id"] = "different-image"
    assert deps.assess_agent_dependencies("pandas==2.2.2", {"pandas": row}, image_id="image")[
        "launch_blocked"
    ]


def test_agent_newer_pandas_is_not_substituted_for_original_pin():
    result = deps.assess_agent_dependencies(
        "pandas==2.2.2\nmatplotlib==3.8.4",
        {"pandas": {"version": "3.0.6", "evidence": "STATIC_METADATA"}},
        image_id="image",
    )
    assert [r["status"] for r in result["rows"]] == ["PIN_MISMATCH", "UNKNOWN"]
    assert result["launch_blocked"]


def test_probe_schema_retains_real_serialization_and_rejection():
    import pydantic
    from scripts.vision_dependency_guest import validate_probe_schema

    from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy

    policy, evidence = validate_probe_schema(VisionFilePolicy, pydantic.ValidationError)
    assert VisionFilePolicy.model_validate_json(evidence["serialized_output"]) == policy
    assert (
        evidence["serialized_output_sha256"]
        == hashlib.sha256(evidence["serialized_output"].encode()).hexdigest()
    )
    assert any(error["loc"] == ("fps",) for error in evidence["validation_errors"])
    assert "fps" in evidence["error_message"]
    assert evidence["invalid_policy_rejected"]


def test_probe_schema_rejects_validator_that_accepts_invalid_input():
    import pydantic
    from scripts.vision_dependency_guest import validate_probe_schema

    class BrokenPolicy(pydantic.BaseModel):
        fps: int = 30

    with pytest.raises(ValueError, match="VISION_INVALID_SCHEMA_ACCEPTED"):
        validate_probe_schema(BrokenPolicy, pydantic.ValidationError)


def test_dependency_probe_keeps_full_agent_dependencies_out_of_decoder_scope():
    from types import SimpleNamespace

    from scripts.vision_dependency_guest import verify_probe_versions

    modules = {
        name: SimpleNamespace(__version__=version)
        for name, version in {
            "cv2": "4.10.0",
            "numpy": "1.26.4",
            "pydantic": "2.13.5",
            "pydantic_core": "2.46.5",
        }.items()
    }
    result = verify_probe_versions(modules, "4.10.0.84")
    assert not result["Agent_runtime_verified"]
    modules["numpy"].__version__ = "2.0.0"
    with pytest.raises(ValueError, match="VISION_DEPENDENCY_VERSION:numpy"):
        verify_probe_versions(modules, "4.10.0.84")


def test_dependency_probe_rejects_distribution_build_or_module_scope_change():
    from types import SimpleNamespace

    from scripts.vision_dependency_guest import verify_probe_versions

    modules = {
        name: SimpleNamespace(__version__=version)
        for name, version in {
            "cv2": "4.10.0",
            "numpy": "1.26.4",
            "pydantic": "2.13.5",
            "pydantic_core": "2.46.5",
        }.items()
    }
    with pytest.raises(ValueError, match="VISION_OPENCV_DISTRIBUTION_PIN"):
        verify_probe_versions(modules, "4.10.0.85")
    modules["pandas"] = SimpleNamespace(__version__="2.2.2")
    with pytest.raises(ValueError, match="VISION_PROBE_MODULE_SET"):
        verify_probe_versions(modules, "4.10.0.84")


def test_content_approval_required_before_any_materialization(monkeypatch):
    raw = b'"""http://user:password@example.invalid"""'
    review = CredentialContentReview(
        distribution="fixture",
        version="1",
        wheel_sha256="a" * 64,
        member="fixture.py",
        member_sha256=hashlib.sha256(raw).hexdigest(),
        scanner_sha256=credential_scanner_hash(),
        matches=credential_matches(raw),
        classification="FALSE_POSITIVE",
        rationale="Test only",
        evidence_reference="fixture",
    )
    env = {"image": "fixture-only"}
    scope = {
        "mode": "DEV_TEST",
        "vision_dependencies": {
            "environment": env,
            "environment_sha256": content_hash(env),
            "content_review": review.model_dump(mode="json"),
            "wheels": [
                {
                    "name": "fixture",
                    "version": "1",
                    "path": "/fixture/fixture-1-py3-none-any.whl",
                    "sha256": "a" * 64,
                    "size_bytes": 1,
                    "members": {"fixture.py": hashlib.sha256(raw).hexdigest()},
                }
            ],
        },
    }
    monkeypatch.setattr(deps, "verified_members", lambda *a, **k: {"fixture.py": raw})
    with pytest.raises(ValueError, match="APPROVAL_REQUIRED"):
        deps.authorize_probe_dependencies(scope, [])
    grant = CredentialContentApproval(
        approved_by="fixture-only",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        decision="APPROVE",
        review_sha256=content_hash(review.model_dump(mode="json")),
        environment_sha256=content_hash(env),
        risk_acknowledgement="Fixture only",
    )
    deps.authorize_probe_dependencies(scope, [grant.model_dump(mode="json")])
    scope["vision_dependencies"]["environment"]["image"] = "changed"
    with pytest.raises(ValueError, match="ENVIRONMENT_CHANGED"):
        deps.authorize_probe_dependencies(scope, [grant.model_dump(mode="json")])


def test_combined_scope_needs_install_authority_but_no_image_grant():
    scope = {
        "operation": deps.OPERATION,
        "mode": "DEV_TEST",
        "acquisition": {"requests_maximum": 0},
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    h = content_hash(scope)
    review = {"scope": scope, "scope_sha256": h}

    def grant(action):
        return IntegrationApproval(
            action=action,
            subject_sha256=h,
            review_sha256="b" * 64,
            approved_by="fixture-only",
            status="APPROVED",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        ).model_dump(mode="json")

    rows = [
        grant(a) for a in ["SESSION_OPEN", "INSTALL_ENVIRONMENT", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    require_bridge_grants(review, "b" * 64, rows)
    with pytest.raises(ValueError, match="COVERAGE"):
        require_bridge_grants(
            review, "b" * 64, [r for r in rows if r["action"] != "INSTALL_ENVIRONMENT"]
        )
    scope["mode"] = "MANAGED"
    with pytest.raises(ValueError, match="DEV_TEST_ONLY"):
        require_bridge_grants(review, "b" * 64, rows)


def wheel_plan(tmp_path, name="fixture.py", symlink=False):
    wheel = tmp_path / "fixture.whl"
    raw = b"pass\n"
    with zipfile.ZipFile(wheel, "w") as z:
        info = zipfile.ZipInfo(name)
        if symlink:
            info.external_attr = 0o120777 << 16
        z.writestr(info, raw)
    row = {
        "path": str(wheel),
        "size_bytes": wheel.stat().st_size,
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "members": {name: hashlib.sha256(raw).hexdigest()},
    }
    return {"wheels": [row]}


def test_tmpfs_materialization_keeps_exact_bytes(tmp_path):
    plan = wheel_plan(tmp_path)
    assert materialize(plan, tmp_path / "deps", wheel_root=tmp_path) == 5
    assert (tmp_path / "deps/fixture.py").read_bytes() == b"pass\n"
    with pytest.raises(FileExistsError):
        materialize(plan, tmp_path / "deps", wheel_root=tmp_path)


@pytest.mark.parametrize(
    "change", ["traversal", "symlink", "hash", "member-hash", "pth", "data", "duplicate"]
)
def test_unapproved_or_unsafe_wheel_never_imported(tmp_path, change):
    name = {
        "traversal": "../escape.py",
        "pth": "fixture.pth",
        "data": "fixture.data/purelib/file.py",
    }.get(change, "fixture.py")
    plan = wheel_plan(tmp_path, name, change == "symlink")
    if change == "hash":
        plan["wheels"][0]["sha256"] = "c" * 64
    if change == "member-hash":
        plan["wheels"][0]["members"][name] = "c" * 64
    if change == "duplicate":
        plan["wheels"] *= 2
    with pytest.raises(ValueError):
        materialize(plan, tmp_path / "deps", wheel_root=tmp_path)
    assert not (tmp_path.parent / "escape.py").exists()


def complete_result():
    return {
        "vision_dependency_probe": dict(
            protocol="VISION_DEPENDENCY_PROBE_V1",
            python=[3, 12],
            cv2_distribution="4.10.0.84",
            numpy="1.26.4",
            pydantic="2.13.5",
            pydantic_core="2.46.5",
            frames=120,
            dimensions=[384, 288],
            fps=30,
            decoder_backend="FFMPEG",
            all_pixels_verified=True,
            schema_validation=True,
            safe_path=True,
            cleanup=True,
            Agent_runs=0,
            camera_messages=0,
            AVI_bytes=39813120,
            native_libraries=[
                dict(name=n, ELF_DT_NEEDED="ELF64 X86-64", ldd="libc.so.6 => /lib/libc.so.6")
                for n in ["cv2", "numpy", "pydantic_core"]
            ],
        )
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("frames", 119),
        ("numpy", "2.5.3"),
        ("pydantic", "2.14.1"),
        ("all_pixels_verified", False),
        ("cleanup", False),
        ("decoder_backend", "UNKNOWN"),
        ("Agent_runs", 1),
        ("schema_validation", False),
        ("AVI_bytes", 64 * 1024**2 + 1),
    ],
)
def test_exit_zero_never_replaces_semantic_evidence(field, value):
    result = complete_result()
    deps.verify_vision_probe(result)
    result["vision_dependency_probe"][field] = value
    with pytest.raises(ValueError):
        deps.verify_vision_probe(result)


def test_missing_library_rejected_even_after_import():
    result = complete_result()
    result["vision_dependency_probe"]["native_libraries"][0]["ldd"] = "lib.so => not found"
    with pytest.raises(ValueError, match="NATIVE_EVIDENCE_FAILED"):
        deps.verify_vision_probe(result)


@pytest.mark.parametrize(
    "missing",
    [
        "Vision_Probe_Versions",
        "Vision_Schema_Validation",
        "Vision_FFmpeg_Backend",
        "Vision_AVI_Decode",
    ],
)
def test_final_overlay_acceptance_requires_independent_decoder_and_version_evidence(missing):
    import time

    from scripts.bridge_runtime_guest import ABIJournal

    result = complete_result()
    overlay = {"guest_path": deps.CORE_GUEST_PATH, "sha256": "a" * 64}
    v = result["vision_dependency_probe"]
    v["core_native_overlay"] = {
        "path": deps.CORE_GUEST_PATH,
        "sha256": overlay["sha256"],
        "work_native_absent": True,
        "package_search_path": [
            str(Path(deps.CORE_GUEST_PATH).parent),
            "/work/vision-deps/pydantic_core",
        ],
    }
    core = next(row for row in v["native_libraries"] if row["name"] == "pydantic_core")
    core.update(path=deps.CORE_GUEST_PATH, sha256=overlay["sha256"])
    names = [
        "Vision_Native_Mount",
        "Vision_Core_Native_Bytes",
        "Vision_Probe_Versions",
        "Vision_Import_numpy",
        "Vision_Import_cv2",
        "Vision_Import_pydantic",
        "Vision_Import_pydantic_core",
        "Vision_Import_pydantic_core._pydantic_core",
        "Vision_ELF_pydantic_core",
        "Vision_Loader_pydantic_core",
        "Vision_ELF_cv2",
        "Vision_Loader_cv2",
        "Vision_ELF_numpy",
        "Vision_Loader_numpy",
        "Vision_Schema_Validation",
        "Vision_FFmpeg_Backend",
        "Vision_AVI_Decode",
        "Vision_Cleanup",
    ]
    journal = ABIJournal()
    for name in names:
        journal.record(name, ["fixture-only"], 0, "offline fixture", "", time.monotonic(), "PASS")
    result["vision_stages"] = journal.records
    deps.verify_vision_probe(result, expected_overlay=overlay)
    # Renumber and rehash a complete-looking journal that omitted one real stage.
    omitted = ABIJournal()
    for name in names:
        if name != missing:
            omitted.record(
                name, ["fixture-only"], 0, "offline fixture", "", time.monotonic(), "PASS"
            )
    result["vision_stages"] = omitted.records
    with pytest.raises(ValueError, match="INDEPENDENT_STAGE_EVIDENCE_INCOMPLETE"):
        deps.verify_vision_probe(result, expected_overlay=overlay)


def test_probe_journal_continues_bridge_sequence_without_altering_its_result(capsys):
    import time

    from scripts import bridge_runtime_guest as base
    from scripts.vision_dependency_guest import continued_journal

    from adaptive_agent_harness.porting.bridge_integration import parse_abi_journal

    first = base.ABIJournal()
    first.record("Bridge_Entrypoint", ["fixture"], 255, "usage", "", time.monotonic(), "PASS")
    result = {"stages": first.records}
    journal, offset = continued_journal(base, result)
    journal.record("Vision_Dependencies", ["fixture"], 0, "fixture", "", time.monotonic(), "PASS")
    assert offset == 1 and len(result["stages"]) == 1
    assert [row["sequence"] for row in parse_abi_journal(capsys.readouterr().err)] == [1, 2]


def test_original_output_contract_survives_json_array_roundtrip():
    from scripts.vision_dependency_guest import output_columns_match

    columns = {"events.csv": ("timestamp", "event"), "clips.csv": ("path", "frames")}
    import json

    binding = {"output_columns": json.loads(json.dumps(columns))}
    assert output_columns_match(columns, binding)
    binding["output_columns"]["events.csv"].append("unexpected")
    assert not output_columns_match(columns, binding)


def test_foreign_work_is_rejected_and_preserved_before_cleanup(tmp_path):
    from scripts.vision_dependency_guest import require_fresh_work

    root = tmp_path / "foreign"
    root.mkdir()
    (root / "keep").write_bytes(b"owned elsewhere")
    with pytest.raises(ValueError, match="WORK_ALREADY_EXISTS"):
        require_fresh_work(tmp_path / "new", root)
    assert (root / "keep").read_bytes() == b"owned elsewhere"
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="WORK_ALREADY_EXISTS"):
        require_fresh_work(link)


def access_scope(source):
    return {
        "vision_dependencies": {
            "environment": {"uid": 65532, "gid": 65532},
            "bind_sources": {"/opt/vision-wheels/fixture.whl": str(source)},
        }
    }


def test_uid_mount_readability_is_checked_before_execution(tmp_path):
    path = tmp_path / "fixture.whl"
    path.write_bytes(b"fixture")
    path.chmod(0o600)
    with pytest.raises(ValueError, match="UID_ACCESS_DENIED"):
        deps.mount_access_contract(access_scope(path))
    path.chmod(0o444)
    contract = deps.mount_access_contract(access_scope(path))
    assert contract["/opt/vision-wheels/fixture.whl"][0]["mode"] == 0o444
    path.chmod(0o644)
    assert contract != deps.mount_access_contract(access_scope(path))


def test_safe_wheel_copies_preserve_private_originals(tmp_path):
    from scripts.prepare_vision_dependency_review import prepare_wheel_mount_copies

    source = tmp_path / "fixture.whl"
    source.write_bytes(b"original")
    source.chmod(0o600)
    rows = [
        {"path": str(source), "size_bytes": 8, "sha256": hashlib.sha256(b"original").hexdigest()}
    ]
    copied = prepare_wheel_mount_copies(tmp_path / "copies", rows)
    target = Path(copied[0]["path"])
    try:
        assert source.stat().st_mode & 0o777 == 0o600
        assert source.read_bytes() == target.read_bytes() == b"original"
        assert source.stat().st_ino != target.stat().st_ino
        assert target.stat().st_mode & 0o777 == 0o444 and target.stat().st_nlink == 1
        deps.mount_access_contract(access_scope(target))
    finally:
        target.parent.chmod(0o755)


@pytest.mark.parametrize("failure", ["symlink", "hardlink", "directory", "uid", "acl"])
def test_mount_access_boundary_rejects_unsafe_inputs(tmp_path, monkeypatch, failure):
    import os

    source = tmp_path / "fixture"
    source.write_bytes(b"x")
    source.chmod(0o444)
    if failure == "symlink":
        link = tmp_path / "link"
        link.symlink_to(source)
        source = link
    if failure == "hardlink":
        os.link(source, tmp_path / "hardlink")
    if failure == "directory":
        source = tmp_path / "private"
        source.mkdir(mode=0o700)
    scope = access_scope(source)
    if failure == "uid":
        scope["vision_dependencies"]["environment"]["uid"] = 1000
    if failure == "acl":
        monkeypatch.setattr(deps.os, "getxattr", lambda *a, **kw: b"ACL fixture")
    with pytest.raises(ValueError):
        deps.mount_access_contract(scope)


def test_wheel_copy_integrity_failure_preserves_original(tmp_path):
    from scripts.prepare_vision_dependency_review import prepare_wheel_mount_copies

    source = tmp_path / "fixture.whl"
    source.write_bytes(b"unchanged")
    source.chmod(0o600)
    with pytest.raises(ValueError, match="COPY_CHANGED"):
        prepare_wheel_mount_copies(
            tmp_path / "partial", [{"path": str(source), "size_bytes": 9, "sha256": "a" * 64}]
        )
    assert source.read_bytes() == b"unchanged" and source.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "flags,allowed",
    [("rw,nosuid,nodev,noexec", False), ("rw,nosuid,nodev", True), ("ro,nosuid,nodev", False)],
)
def test_native_tmpfs_actual_mount_flags(flags, allowed):
    from scripts.vision_dependency_guest import native_tmpfs_mount

    text = f"1 0 0:1 / / rw - overlay overlay rw\n2 1 0:2 / /work {flags} - tmpfs tmpfs rw,size=131072k\n"
    result = native_tmpfs_mount(text, "/work/vision-deps")
    assert (
        result["mount_point"] == "/work"
        and result["native_mapping_allowed_by_mount_flags"] == allowed
    )


def test_nested_native_mount_and_escaped_paths():
    from scripts.vision_dependency_guest import native_tmpfs_mount

    text = "1 0 0:1 / / rw - overlay overlay rw\n2 1 0:2 / /work rw - tmpfs tmpfs rw\n3 2 0:3 / /work/a\\040b rw,noexec - tmpfs tmpfs rw\n"
    assert not native_tmpfs_mount(text, "/work/a b/deps")["native_mapping_allowed_by_mount_flags"]
    with pytest.raises(ValueError, match="INVALID"):
        native_tmpfs_mount("bad fields", "/work/deps")
    with pytest.raises(ValueError, match="TARGET"):
        native_tmpfs_mount(text, "../work")


def test_import_evidence_survives_next_module_failure(capsys):
    from types import SimpleNamespace

    from scripts.bridge_runtime_guest import ABIJournal
    from scripts.vision_dependency_guest import import_stage

    from adaptive_agent_harness.porting.bridge_integration import parse_abi_journal

    journal = ABIJournal()
    import_stage("fixture-good", journal, loader=lambda _: SimpleNamespace(__version__="fixture"))

    def fail(_):
        raise ImportError("failed to map segment from shared object")

    with pytest.raises(ImportError):
        import_stage("fixture-failed", journal, loader=fail)
    rows = parse_abi_journal(capsys.readouterr().err)
    assert [r["verdict"] for r in rows] == ["PASS", "FAILED"]
    assert json.loads(rows[0]["stdout"])["version"] == "fixture"


def test_work_remains_noexec_and_overlay_requires_review(tmp_path):
    from scripts.prepare_vision_dependency_review import prepare_vision, preserve_work_noexec

    original = [
        "docker",
        "create",
        "--tmpfs",
        "/work:rw,nosuid,nodev,size=134217728",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=16777216",
    ]
    result = preserve_work_noexec(original)
    assert result[3] == "/work:rw,nosuid,nodev,size=134217728,noexec"
    assert original[3] == "/work:rw,nosuid,nodev,size=134217728" and result[5] == original[5]
    with pytest.raises(ValueError, match="NEW_REVIEW_SCOPE"):
        prepare_vision(tmp_path / "must-not-create")
    assert not (tmp_path / "must-not-create").exists()


@pytest.mark.parametrize("bad", ["none", "work-exec", "native-noexec", "native-rw", "wrong-mount"])
def test_native_file_mapping_is_separate_from_noexec_work(bad):
    from scripts.vision_dependency_guest import split_mount_contract

    from adaptive_agent_harness.porting.vision_dependencies import CORE_GUEST_PATH

    work = "rw,noexec,nosuid,nodev"
    native = "ro"
    point = CORE_GUEST_PATH
    if bad == "work-exec":
        work = "rw,nosuid,nodev"
    if bad == "native-noexec":
        native = "ro,noexec"
    if bad == "native-rw":
        native = "rw"
    if bad == "wrong-mount":
        point = "/opt/vision-native-ext"
    text = f"1 0 0:1 / / ro - overlay overlay ro\n2 1 0:2 / /work {work} - tmpfs tmpfs rw\n3 1 8:1 /native.so {point} {native} - ext4 /dev/sdd rw\n"
    result = split_mount_contract(text, CORE_GUEST_PATH)
    assert result["verified"] == (bad == "none")
    assert result["work"]["mount_point"] == "/work"


def test_materialization_does_not_copy_native_extension_to_work(tmp_path):
    from adaptive_agent_harness.porting.vision_dependencies import CORE_MEMBER

    wheel = tmp_path / "core.whl"
    blobs = {CORE_MEMBER: b"ELF-fixture", "pydantic_core/__init__.py": b'__version__="fixture"\n'}
    with zipfile.ZipFile(wheel, "w") as z:
        for name, raw in blobs.items():
            z.writestr(name, raw)

    def digest(b):
        return hashlib.sha256(b).hexdigest()

    wheel_sha = digest(wheel.read_bytes())
    plan = {
        "wheels": [
            {
                "path": str(wheel),
                "size_bytes": wheel.stat().st_size,
                "sha256": wheel_sha,
                "members": {n: digest(b) for n, b in blobs.items()},
            }
        ],
        "core_native_overlay": {
            "wheel_sha256": wheel_sha,
            "member": CORE_MEMBER,
            "sha256": digest(blobs[CORE_MEMBER]),
        },
    }
    materialize(plan, tmp_path / "work", wheel_root=tmp_path)
    assert not (tmp_path / "work" / CORE_MEMBER).exists()
    assert (tmp_path / "work/pydantic_core/__init__.py").read_bytes() == blobs[
        "pydantic_core/__init__.py"
    ]


@pytest.mark.parametrize("failure", [None, "init-hash", "extension-hash", "initialization"])
def test_original_core_init_with_explicit_overlay_path(tmp_path, monkeypatch, failure):
    import sys

    from scripts.vision_dependency_guest import execute_core_overlay

    from adaptive_agent_harness.porting.vision_dependencies import CORE_MEMBER

    for name in list(sys.modules):
        if name == "pydantic_core" or name.startswith("pydantic_core."):
            monkeypatch.delitem(sys.modules, name)
    deps_root = tmp_path / "work"
    pure = deps_root / "pydantic_core"
    pure.mkdir(parents=True)
    source = b'from .support import VALUE\n__version__="fixture"\n'
    if failure == "initialization":
        source = b'raise RuntimeError("fixture failure")\n'
    (pure / "__init__.py").write_bytes(source)
    (pure / "support.py").write_text("VALUE=42\n")
    ext = tmp_path / "ro-native" / Path(CORE_MEMBER).name
    ext.parent.mkdir()
    ext.write_bytes(b"not executed native fixture")
    overlay = {
        "guest_path": str(ext),
        "member": CORE_MEMBER,
        "sha256": hashlib.sha256(ext.read_bytes()).hexdigest(),
        "init_sha256": hashlib.sha256(source).hexdigest(),
    }
    if failure == "init-hash":
        overlay["init_sha256"] = "a" * 64
    if failure == "extension-hash":
        overlay["sha256"] = "b" * 64
    try:
        if failure:
            with pytest.raises((ValueError, RuntimeError)):
                execute_core_overlay(deps_root, overlay)
            assert "pydantic_core" not in sys.modules
        else:
            module = execute_core_overlay(deps_root, overlay)
            assert module.VALUE == 42 and module.__path__ == [str(ext.parent), str(pure)]
            assert (pure / "__init__.py").read_bytes() == source
    finally:
        for name in list(sys.modules):
            if name == "pydantic_core" or name.startswith("pydantic_core."):
                del sys.modules[name]


def test_native_loader_failure_keeps_command_evidence(tmp_path):
    from scripts.vision_dependency_guest import native_evidence

    class Journal:
        def command(self, argv, env, **kw):
            return "ELF64 AArch64" if "readelf" in argv[0] else "libc.so.6 => not found"

    with pytest.raises(ValueError, match="NATIVE_LOADER_FAILED"):
        native_evidence("fixture", tmp_path / "native.so", Journal())


def test_work_exec_proposal_is_rejected():
    from scripts.prepare_vision_dependency_review import preserve_work_noexec

    with pytest.raises(ValueError, match="WORK_EXEC_FORBIDDEN"):
        preserve_work_noexec(["docker", "create", "--tmpfs", "/work:rw,exec,nosuid,nodev"])


def test_independent_schema_decoder_failure_evidence(capsys):
    from scripts.bridge_runtime_guest import ABIJournal
    from scripts.vision_dependency_guest import evidence_stage

    from adaptive_agent_harness.porting.bridge_integration import parse_abi_journal

    journal = ABIJournal()
    with evidence_stage(journal, "Schema", ["fixture"]) as details:
        details["schema"] = "PASS"
    with pytest.raises(ValueError):
        with evidence_stage(journal, "Decode", ["fixture"]) as details:
            details["frames"] = 119
            raise ValueError("frame mismatch")
    rows = parse_abi_journal(capsys.readouterr().err)
    assert [r["verdict"] for r in rows] == ["PASS", "FAILED"]
    assert json.loads(rows[-1]["stdout"])["frames"] == 119


def core_overlay_case(tmp_path):
    from adaptive_agent_harness.porting.vision_dependencies import CORE_GUEST_PATH, CORE_MEMBER

    native = tmp_path / "core.so"
    native.write_bytes(b"fixture ELF")
    native.chmod(0o444)
    digest = hashlib.sha256(native.read_bytes()).hexdigest()
    overlay = {
        "host_path": str(native),
        "guest_path": CORE_GUEST_PATH,
        "member": CORE_MEMBER,
        "sha256": digest,
        "size_bytes": 11,
        "wheel_sha256": "a" * 64,
        "version": "2.46.5",
        "init_sha256": "b" * 64,
    }
    data = {
        "core_native_overlay": overlay,
        "wheels": [
            {
                "name": "pydantic-core",
                "sha256": "a" * 64,
                "members": {CORE_MEMBER: digest, "pydantic_core/__init__.py": "b" * 64},
            }
        ],
        "bind_sources": {CORE_GUEST_PATH: str(native)},
    }
    return data


@pytest.mark.parametrize("failure", [None, "path", "member", "hash", "init", "bytes", "wheel"])
def test_core_overlay_is_bound_to_exact_wheel_and_file(tmp_path, failure):
    data = core_overlay_case(tmp_path)
    if failure == "path":
        data["core_native_overlay"]["guest_path"] = "/opt/wrong.so"
    if failure == "member":
        data["core_native_overlay"]["member"] = "other.so"
    if failure == "hash":
        data["core_native_overlay"]["sha256"] = "c" * 64
    if failure == "init":
        data["core_native_overlay"]["init_sha256"] = "c" * 64
    if failure == "wheel":
        data["core_native_overlay"]["wheel_sha256"] = "c" * 64
    if failure == "bytes":
        path = Path(data["core_native_overlay"]["host_path"])
        path.unlink()  # Only this disposable fixture; original artifacts are never modified.
        path.write_bytes(b"changed")
    if failure:
        with pytest.raises(ValueError):
            deps.validate_core_overlay(data)
    else:
        deps.validate_core_overlay(data)


def test_only_native_member_is_prepared_without_loading_it(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from scripts import prepare_vision_dependency_review as prep

    from adaptive_agent_harness.porting.vision_dependencies import CORE_MEMBER

    blobs = {
        CORE_MEMBER: b"\x7fELF fixture not executed",
        "pydantic_core/__init__.py": b"# original\n",
        "core.dist-info/licenses/LICENSE": b"MIT fixture",
    }
    monkeypatch.setattr(prep, "verified_members", lambda *a, **k: blobs)
    monkeypatch.setattr(
        prep.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout="ELF64 X86-64 (NEEDED) [libc.so.6]"),
    )
    row = {
        "name": "pydantic-core",
        "version": "2.46.5",
        "path": str(tmp_path / "pydantic_core-2.46.5-cp312-cp312-manylinux_2_17_x86_64.whl"),
        "sha256": "a" * 64,
        "size_bytes": 1,
    }
    root = tmp_path / "artifact"
    try:
        result = prep.prepare_core_extension(root, row)
        assert Path(result["host_path"]).read_bytes() == blobs[CORE_MEMBER]
        assert not (root / "__init__.py").exists()
        assert {p.name for p in root.iterdir()} == {Path(CORE_MEMBER).name, "static-elf.json"}
    finally:
        if root.exists():
            root.chmod(0o755)


def test_python_abi_guard_precedes_all_file_access(monkeypatch):
    from types import SimpleNamespace

    from scripts import vision_dependency_guest as guest

    monkeypatch.setattr(
        guest, "sys", SimpleNamespace(version_info=(3, 10), flags=SimpleNamespace(safe_path=True))
    )
    with pytest.raises(ValueError, match="PYTHON_CONTRACT"):
        guest.probe({}, None)
