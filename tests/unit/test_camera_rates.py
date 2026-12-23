"""Offline clocks, correspondence and bounded Reader handoff; no ROS or Docker."""

import os
from threading import Event
from types import SimpleNamespace

import pytest

from adaptive_agent_harness.porting.camera_e2e import (
    camera_frame_correspondence,
    camera_rate_measurements,
)
from adaptive_agent_harness.runtime.camera_live import CameraReaderQueue, probe_px4_lock


def frames(count, *, start=0, period=33_333_333, wall_period=100_000_000):
    return [
        dict(
            stamp_ns=start + i * period,
            receive_ns=i * wall_period,
            sha256=str(i),
            width=1280,
            height=960,
        )
        for i in range(count)
    ]


def test_simulation_header_and_host_rate_are_separate():
    rows = frames(31)
    result = camera_rate_measurements(rows)
    assert result["header_fps"] == pytest.approx(30)
    assert result["callback_wall_fps"] == 10
    assert result["header_to_wall_progress_ratio"] == pytest.approx(1 / 3)
    assert rows == frames(31)  # No timestamp normalization or invented messages.


@pytest.mark.parametrize("rows", [[], frames(1)])
def test_no_interval_is_unknown(rows):
    result = camera_rate_measurements(rows)
    assert result["header_fps"] is result["callback_wall_fps"] is None


@pytest.mark.parametrize("last,duplicates,reversed_count", [(0, 1, 0), (-1, 0, 1)])
def test_bad_timestamp_cannot_make_a_rate(last, duplicates, reversed_count):
    result = camera_rate_measurements([dict(stamp_ns=0), dict(stamp_ns=last)])
    assert result["header_fps"] is None
    assert result["duplicate_timestamps"] == duplicates
    assert result["timestamp_reversals"] == reversed_count


def test_correspondence_uses_common_window_instead_of_global_counts():
    native = frames(10)
    ros = [native[4], native[5], native[7]]
    result = camera_frame_correspondence(native, ros)
    assert result["native_unique_frames"] == 4
    assert result["matched"] == 3 and result["unmatched_native"] == 1
    assert result["transport_drop_count"] is None
    altered = [{**native[5], "sha256": "different"}]
    result = camera_frame_correspondence(native, altered)
    assert result["matched"] == 0 and result["unmatched_ros"] == 1


def test_nonoverlapping_observations_cannot_imply_loss():
    result = camera_frame_correspondence(frames(2), frames(2, start=10**10))
    assert result["common_window_ns"] is result["unmatched_native"] is None


def test_queue_handoff_is_bounded_including_active_frame_and_preserves_order():
    entered, release = Event(), Event()
    seen, errors = [], []

    def process(message, capture, received):
        entered.set()
        assert release.wait(2)
        seen.append((message, capture, received))

    queue = CameraReaderQueue(process, errors, max_bytes=8)
    a, b = SimpleNamespace(data=b"1234"), SimpleNamespace(data=b"5678")
    try:
        queue.offer(a, capture=False, callback_enter_ns=1)
        assert entered.wait(2)
        queue.offer(b, capture=True, callback_enter_ns=2)
        with pytest.raises(ValueError, match="BACKPRESSURE"):
            queue.offer(a, capture=True, callback_enter_ns=3)
        assert queue.snapshot()["peak_frames"] == 2
        assert queue.snapshot()["peak_bytes"] == 8
    finally:
        release.set()
        snapshot = queue.close()
    assert seen == [(a, False, 1), (b, True, 2)]
    assert snapshot["processed"] == 2 and snapshot["pending_bytes"] == 0
    assert snapshot["rejected"] == 1 and snapshot["silent_drops"] == 0
    with pytest.raises(ValueError, match="CLOSED"):
        queue.offer(a, capture=False, callback_enter_ns=4)


def test_worker_preserves_failure_and_cancels_remaining_owned_messages():
    entered, release = Event(), Event()
    failure = ValueError("native decoder failed")
    errors = []

    def process(*_):
        entered.set()
        assert release.wait(2)
        raise failure

    queue = CameraReaderQueue(process, errors)
    try:
        queue.offer(SimpleNamespace(data=b"x"), capture=False, callback_enter_ns=1)
        assert entered.wait(2)
        queue.offer(SimpleNamespace(data=b"y"), capture=True, callback_enter_ns=2)
    finally:
        release.set()
        state = queue.close()
    assert errors == [failure]
    assert state["processed"] == 0 and state["cancelled"] == 1
    assert state["pending_frames"] == state["pending_bytes"] == 0


def test_byte_budget_rejects_without_copy_or_processing():
    queue = CameraReaderQueue(lambda *_: pytest.fail("must not process"), [], max_bytes=1)
    try:
        with pytest.raises(ValueError, match="BACKPRESSURE"):
            queue.offer(SimpleNamespace(data=b"xx"), capture=False, callback_enter_ns=0)
    finally:
        state = queue.close()
    assert state["enqueued"] == 0 and state["rejected"] == 1


def test_lock_probe_does_not_adopt_an_existing_file(tmp_path):
    path = tmp_path / "lock"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        probe_px4_lock(path, uid=os.getuid(), gid=os.getgid())
    assert path.read_bytes() == b"original"
    path.unlink()
    assert probe_px4_lock(path, uid=os.getuid(), gid=os.getgid())["write_fsync"]
    assert not path.exists()


def test_reader_contract_preserves_qos_cfr_and_memory_boundary():
    from adaptive_agent_harness.porting.camera_live_review import camera_reader_contract

    contract = camera_reader_contract()
    assert contract["requested_qos"]["depth"] == 2
    assert contract["max_pending_frames_including_active"] == 2
    assert contract["max_pending_bytes_including_active"] == 16 * 1024**2
    assert contract["overflow"] == "FAIL"
    assert not contract["clock_changes"] and not contract["runtime_cfr_policy_override"]
