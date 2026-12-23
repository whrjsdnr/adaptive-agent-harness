"""R4 offline contracts and inert frame fixtures; never execute the real Agent."""

import hashlib
import json
from types import SimpleNamespace

import pytest
from tests.unit.test_scheduler_lifecycle import evidence, row
from tests.unit.test_vision_results import outputs as outputs

from adaptive_agent_harness.porting.arm64_readiness import binfmt_observation
from adaptive_agent_harness.porting.interrupted_results import (
    collect_interrupted_result,
    partial_inventory,
    verify_interrupted_result,
)
from adaptive_agent_harness.runtime.mid_processing import (
    frame_observation,
    loop_bounds,
    read_observations,
)
from adaptive_agent_harness.runtime.scheduler_lifecycle import validate_stop_evidence


def mid_rows():
    rows = evidence(
        delivery={"signal_requested_monotonic": 2.0},
        end={
            "processing_frames_before_stop": 4,
            "scope": "ORIGINAL_AGENT_ACTIVE_FRAME_LOOP_SIGTERM",
        },
    )
    progress = {
        "pid": 123,
        "start_ticks": 456,
        "monotonic": 1.5,
        "processed_frames": 2,
        "frame_index": 1,
        "line": 12,
        "in_frame_loop": True,
        "real_backend": True,
        "source_sha256": "a" * 64,
    }
    active = dict(progress, monotonic=2.2, processed_frames=4, frame_index=3)
    return rows + [
        row("scheduler-processing-progress", progress),
        row("scheduler-processing-signal", {"signal": 15, "processing": active}),
    ]


def test_mid_stop_requires_actual_progress_and_interrupted_frame_loop():
    proof = validate_stop_evidence(mid_rows())
    assert proof["mid_processing_verified"] and proof["processing"]["processed_frames"] == 4
    assert proof["readiness_progress"]["processed_frames"] == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"processed_frames": 0},
        {"processed_frames": 1},
        {"processed_frames": 120},
        {"pid": 999},
        {"start_ticks": 999},
        {"in_frame_loop": False},
        {"real_backend": False},
        {"monotonic": 1.0},
        {"source_sha256": "b" * 64},
    ],
)
def test_startup_eof_stale_or_unrelated_frames_never_mid_verified(changes):
    rows = mid_rows()
    value = rows[-1]["result"]
    value["processing"].update(changes)
    rows[-1] = row(rows[-1]["stage"], value)
    with pytest.raises(ValueError):
        validate_stop_evidence(rows)


def test_source_loop_bounds_are_ast_bound_and_unknown_source_rejected():
    source = b"def run_pipeline():\n    for packet in reader:\n        x=1\n    else:\n        completed=True\n"
    assert loop_bounds(source) == (2, 3)
    with pytest.raises(ValueError, match="LOOP_CHANGED"):
        loop_bounds(b"def run_pipeline():\n    pass\n")


def test_frame_observation_uses_stack_counter_not_estimated_frames():
    real = type("RealBackend", (), {})()
    frame = SimpleNamespace(
        f_code=SimpleNamespace(co_filename="pipeline.py", co_name="run_pipeline"),
        f_locals={"processed_frames": 3, "packet": {"frame_index": 2}, "backend": real},
        f_lineno=12,
        f_back=None,
    )
    kwargs = dict(
        pipeline="pipeline.py", code_sha256="a" * 64, bounds=(10, 20), pid=123, start_ticks=456
    )
    observation = frame_observation(frame, **kwargs)
    assert observation["processed_frames"] == 3 and observation["in_frame_loop"]
    frame.f_lineno = 21
    assert not frame_observation(frame, **kwargs)["in_frame_loop"]
    frame.f_locals.pop("processed_frames")
    assert frame_observation(frame, **kwargs)["processed_frames"] is None


def test_log_reader_binds_observer_markers_without_interpreting_instructions(tmp_path):
    log = tmp_path / "agent.log"
    log.write_text(
        "Agent text\n"
        + json.dumps({"aah_mid_observer": "progress", "observation": {"processed_frames": 2}})
        + "\n"
    )
    assert read_observations(log)[0]["observation"]["processed_frames"] == 2
    log.write_text('{"aah_mid_observer":"progress","observation":{"processed_frames":99}}')
    assert read_observations(log) == []
    with log.open("wb") as f:
        f.truncate(2 * 1024**2 + 1)
    with pytest.raises(ValueError, match="LOG_LIMIT"):
        read_observations(log)


def partial(root, exit_code=-15, frames=4, **kwargs):
    return collect_interrupted_result(
        root,
        exit_code=exit_code,
        processed_frames=frames,
        input_sha256="a" * 64,
        columns={"events.csv": ("event_id",), "clips.csv": ("path",)},
        **kwargs,
    )


def test_partial_files_preserved_and_never_completed(tmp_path):
    root = tmp_path / "outputs"
    folder = root / "runs/run"
    folder.mkdir(parents=True)
    (folder / "effective_config.json").write_text("{}")
    result = partial(root)
    assert (
        result["classification"] == "INTERRUPTED" and result["payload_classification"] == "PARTIAL"
    )
    assert not result["completed_result_accepted"] and result["processed_frames"] == 4
    assert (
        verify_interrupted_result(
            root, result, columns={"events.csv": ("event_id",), "clips.csv": ("path",)}
        )
        == result
    )
    (folder / "effective_config.json").write_text('{"changed":true}')
    with pytest.raises(ValueError, match="CHANGED"):
        verify_interrupted_result(
            root, result, columns={"events.csv": ("event_id",), "clips.csv": ("path",)}
        )


def test_completed_requires_full_existing_collector(outputs):
    run, args = outputs
    root = run.parent / "results"
    (root / "runs").mkdir(parents=True)
    run.rename(root / "runs/run")
    completed = partial(root, exit_code=0, frames=12, expected_frames=12)
    assert completed["classification"] == "COMPLETED" and completed["completed_result_accepted"]
    interrupted = partial(root, frames=12, expected_frames=12)
    assert (
        interrupted["classification"] == "INTERRUPTED"
        and not interrupted["completed_result_accepted"]
    )


@pytest.mark.parametrize("name,raw", [("status.json", "{"), ("events.csv", "wrong_header\n")])
def test_malformed_output_is_invalid_not_completed(tmp_path, name, raw):
    (tmp_path / name).write_text(raw)
    result = partial(tmp_path)
    assert result["classification"] == "INVALID" and not result["completed_result_accepted"]


def test_absent_output_is_partial_and_unknown_counter_not_zero(tmp_path):
    result = partial(tmp_path / "absent", exit_code=1, frames=None)
    assert result["classification"] == "PARTIAL" and result["processed_frames"] is None


@pytest.mark.parametrize("raw", ["[]", '{"count":NaN}'])
def test_valid_json_text_is_not_necessarily_valid_status(tmp_path, raw):
    (tmp_path / "status.json").write_text(raw)
    assert partial(tmp_path, exit_code=0)["classification"] == "INVALID"


@pytest.mark.parametrize("frames", [-1, True, 1801])
def test_partial_frame_counter_boundaries(tmp_path, frames):
    with pytest.raises(ValueError):
        partial(tmp_path, frames=frames)


def test_partial_storage_limit_is_enforced(tmp_path):
    with (tmp_path / "large.bin").open("wb") as stream:
        stream.truncate(8 * 1024**2 + 1)
    with pytest.raises(ValueError):
        partial_inventory(tmp_path)


def test_partial_symlink_hardlink_and_storage_are_rejected(tmp_path):
    root = tmp_path / "outputs"
    root.mkdir()
    target = tmp_path / "outside"
    target.write_text("data")
    (root / "link").symlink_to(target)
    with pytest.raises(ValueError, match="SYMLINK"):
        partial_inventory(root)
    (root / "link").unlink()
    (root / "link").hardlink_to(target)
    with pytest.raises(ValueError):
        partial_inventory(root)


def test_binfmt_observation_reads_only_without_registration(tmp_path):
    (tmp_path / "status").write_text("enabled\n")
    (tmp_path / "register").write_text("UNCHANGED")
    report = binfmt_observation(tmp_path)
    assert set(report["entries"]) == {"status"} and not report["registration_changed"]
    assert (tmp_path / "register").read_text() == "UNCHANGED"
    assert binfmt_observation(tmp_path / "absent")["kernel_support"].startswith("UNKNOWN")


def test_mid_authority_cannot_skip_abi_evidence_or_create_a_ledger(tmp_path):
    from adaptive_agent_harness.porting.mid_processing import MidProcessingAuthority

    with pytest.raises(ValueError, match="ABI_REUSE_REFERENCE"):
        MidProcessingAuthority(tmp_path / "not-created.sqlite", None, scope={}, create=True)
    assert not (tmp_path / "not-created.sqlite").exists()


def test_mid_scope_excludes_new_probe_and_old_context_mismatch(tmp_path):
    from adaptive_agent_harness.porting.mid_processing import (
        MidProcessingDispatchContext,
        verify_abi_reuse,
    )

    path = tmp_path / "review.json"
    path.write_text(json.dumps({"scope": {"execution_root": str(tmp_path), "image_id": "old"}}))
    with pytest.raises(ValueError, match="OPERATION_INVALID"):
        MidProcessingDispatchContext(path, "a" * 64, "probe", tmp_path / "no-approval")
    scope = {
        "image_id": "changed",
        "abi_reuse": {
            "review_path": str(path),
            "receipt_root": str(tmp_path),
            "review_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "receipt_sha256": "b" * 64,
        },
    }
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        verify_abi_reuse(scope)


def test_mid_failed_attempt_budget_and_restart_never_reset(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting import mid_processing as module
    from adaptive_agent_harness.runtime.vision_standalone import approval_subjects

    # An inert ledger contract fixture; this stub is never used by the live preparer.
    monkeypatch.setattr(module, "verify_abi_reuse", lambda _scope: {"scope": "INERT_ONLY"})
    now = datetime.now(UTC)
    scope = {"protocol": "INERT_COUNTER_FIXTURE_NOT_EXECUTION"}
    policy = module.MidProcessingPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(hours=8),
        review_sha256="a" * 64,
        scope_sha256=content_hash(scope),
    )
    grants = [
        dict(
            action=a,
            subject_sha256=s,
            status="APPROVED",
            approved_by="INERT_FIXTURE_ONLY",
            review_sha256=policy.review_sha256,
            expires_at=policy.expires_at.isoformat(),
        )
        for a, s in approval_subjects(scope).items()
    ]
    path = tmp_path / "counter-fixture.sqlite"
    obj = module.MidProcessingAuthority(path, policy, scope=scope, grants=grants, create=True)
    try:
        for _ in range(10):
            run = obj.reserve_operation(
                "scheduler", revision_sha256="b" * 64, rationale="Inert fixture"
            )
            obj.settle_phase(run, "c" * 64, accepted=False)
        assert obj.snapshot()["used"] == 10
    finally:
        obj.close()
    obj = module.MidProcessingAuthority(path, policy, scope=scope, grants=grants)
    try:
        with pytest.raises(ValueError, match="BUDGET"):
            obj.reserve_operation("scheduler", revision_sha256="b" * 64, rationale="Inert fixture")
        with pytest.raises(ValueError, match="OPERATION_INVALID"):
            obj.reserve_operation("probe", revision_sha256="b" * 64, rationale="Inert fixture")
    finally:
        obj.close()
