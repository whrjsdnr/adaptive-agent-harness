"""Real filesystem staging guards, with no Docker or ROS execution."""

import copy
import hashlib
import os
import shutil
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.porting.px4_runtime_staging import (
    inspect_staged_tree,
    inventory_hash,
    make_staging_plan,
    validate_preserved_container,
    validate_staging_outputs,
    validate_staging_plan,
    verify_staged_source,
)


@pytest.fixture
def case(tmp_path):
    source = tmp_path / "payload"
    source.mkdir()
    (source / "data").write_bytes(b"verified")
    files = inspect_staged_tree(source)
    roots = {str(source): {"files": files}}
    mounts = {str(source): "/opt/aah-input/sources/runtime-payload"}
    plan = make_staging_plan(
        roots=roots,
        mounts=mounts,
        artifact=str(tmp_path / "artifacts"),
        execution=str(tmp_path / "execution"),
    )
    return source, roots, mounts, plan


def test_basename_mismatch_reproduces_old_failure_and_shared_mapping_fixes_it(case, tmp_path):
    source, roots, mounts, plan = case
    row = plan["sources"][0]
    assert row["staged_source_root"] == "/opt/aah-build/sources/runtime-payload"
    validate_staging_plan(plan, roots, mounts)
    stage = tmp_path / "sources" / "runtime-payload"
    shutil.copytree(source, stage)
    assert not (stage.parent / source.name).exists()  # original bug
    row = {**row, "staged_source_root": str(stage)}
    assert verify_staged_source(row, roots[str(source)]["files"])["files"] == 1


@pytest.mark.parametrize(
    "change", ["destination", "source", "count", "digest", "duplicate", "overlap"]
)
def test_mapping_and_manifest_mismatch_block_before_copy(case, change):
    source, roots, mounts, original = case
    plan = copy.deepcopy(original)
    row = plan["sources"][0]
    if change == "destination":
        row["staged_source_root"] = "/opt/aah-build/sources/payload"
    elif change == "source":
        row["source_root"] += "-unknown"
    elif change == "count":
        row["file_count"] += 1
    elif change == "digest":
        row["inventory_sha256"] = "0" * 64
    elif change == "duplicate":
        plan["sources"].append(copy.deepcopy(row))
    else:
        plan["artifact_root"] = str(source / "output")
    with pytest.raises(ValueError):
        validate_staging_plan(plan, roots, mounts)


@pytest.mark.parametrize(
    "path",
    [
        "/opt/aah-build/sources/../escape",
        "/opt/aah-build//sources/runtime-payload",
        "relative",
        "//opt/x",
    ],
)
def test_noncanonical_paths_block(case, path):
    _, roots, mounts, plan = case
    plan["sources"][0]["staged_source_root"] = path
    with pytest.raises(ValueError):
        validate_staging_plan(plan, roots, mounts)


@pytest.mark.parametrize("change", ["bytes", "mode", "extra", "missing"])
def test_staged_tampering_is_rejected(case, change):
    source, roots, _, plan = case
    row = {**plan["sources"][0], "staged_source_root": str(source)}
    if change == "bytes":
        (source / "data").write_bytes(b"tampered")
    elif change == "mode":
        (source / "data").chmod(0o700)
    elif change == "extra":
        (source / "extra").write_text("extra")
    else:
        (source / "data").unlink()
    with pytest.raises(ValueError, match="STAGED_SOURCE_CHANGED"):
        verify_staged_source(row, roots[str(source)]["files"])


def test_links_and_hardlinks(case, tmp_path):
    source, _, _, _ = case
    (source / "safe").symlink_to("data")
    assert inspect_staged_tree(source)["safe"]["target"] == "data"
    (source / "escape").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="ESCAPE"):
        inspect_staged_tree(source)
    (source / "escape").unlink()
    os.link(source / "data", source / "hard")
    with pytest.raises(ValueError, match="IDENTITY"):
        inspect_staged_tree(source)


def test_symlink_ancestor_and_cycle_block(case, tmp_path):
    source, _, _, _ = case
    link = tmp_path / "alias"
    link.symlink_to(source, target_is_directory=True)
    with pytest.raises(ValueError, match="ANCESTOR"):
        inspect_staged_tree(link)
    (source / "cycle").symlink_to("cycle")
    with pytest.raises(ValueError, match="LINK_INVALID"):
        inspect_staged_tree(source)


def test_replacement_during_hash_is_rejected(case, monkeypatch):
    source, _, _, _ = case
    original = hashlib.file_digest

    def replace(stream, algorithm):
        result = original(stream, algorithm)
        (source / "data").unlink()
        (source / "data").write_bytes(b"verified")
        return result

    monkeypatch.setattr(hashlib, "file_digest", replace)
    with pytest.raises(ValueError, match="CHANGED"):
        inspect_staged_tree(source)


def test_duplicate_execution_and_output_symlink_block_before_dispatch(case, tmp_path):
    _, _, _, plan = case
    validate_staging_outputs(plan, owner_uid=os.getuid())
    execution = tmp_path / "execution"
    execution.mkdir()
    with pytest.raises(ValueError, match="OUTPUT_EXISTS"):
        validate_staging_outputs(plan, owner_uid=os.getuid())
    execution.rmdir()
    execution.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="OUTPUT_SYMLINK"):
        validate_staging_outputs(plan, owner_uid=os.getuid())


def test_manifest_escape_rejected(case):
    _, roots, mounts, plan = case
    row = plan["sources"][0]
    files = roots[row["source_root"]]["files"]
    files["../escape"] = files.pop("data")
    row["inventory_sha256"] = inventory_hash(files)
    with pytest.raises(ValueError, match="PATH_ESCAPE"):
        validate_staging_plan(plan, roots, mounts)


@pytest.mark.parametrize("change", [None, "expired", "id", "label", "running"])
def test_stopped_container_eligibility_never_grants_execution(change):
    now = datetime.now(UTC)
    checkpoint = {
        "container_id": "a" * 64,
        "run_id": "old-run",
        "status": "STOPPED_NOT_AN_IMAGE",
        "expires_at": (now + timedelta(hours=1)).isoformat(),
    }
    inspect = {
        "Id": "a" * 64,
        "Config": {"Labels": {"org.adaptive-harness.phase13-build": "old-run"}},
        "State": {"Status": "exited", "Running": False, "Pid": 0},
    }
    if change == "expired":
        checkpoint["expires_at"] = now.isoformat()
    elif change == "id":
        inspect["Id"] = "b" * 64
    elif change == "label":
        inspect["Config"]["Labels"] = {}
    elif change == "running":
        inspect["State"]["Running"] = True
    if change is None:
        assert validate_preserved_container(inspect, checkpoint, now=now) is None
    else:
        with pytest.raises(ValueError):
            validate_preserved_container(inspect, checkpoint, now=now)
