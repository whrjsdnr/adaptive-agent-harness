"""Offline timestamp-preserving selection, separate from actual Camera/Agent proof."""

import pytest
from tests.unit.test_sensor_data import endpoints, image, k

from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.porting.sensors import SensorAdapter
from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter


def adapter(tmp_path, count=120):
    req, src = endpoints(rate_hz=k(1000 / 33))
    req = req.model_copy(update={"allow_throttle": True})
    return VisionFileInputAdapter(
        tmp_path / "capture",
        SensorAdapter(req, src),
        VisionFilePolicy(
            sampling="NEAREST_SOURCE",
            maximum_source_interval_ns=40_000_000,
            maximum_cfr_jitter_ns=20_000_000,
            max_frames=count,
        ),
    )


def test_120_unique_actual_stamp_frames_with_fps30_and_explicit_jitter(tmp_path):
    a = adapter(tmp_path)
    stamps = []
    stamp = 4_128_000_000
    try:
        for i in range(130):
            stamps.append(stamp)
            a.offer(image(stamp_ns=stamp))
            a.drain_one()
            if len(a.rows) == 120:
                break
            stamp += [32, 32, 32, 36][i % 4] * 1_000_000
        proof = a.seal()
        selected = [r["stamp_ns"] for r in proof["frames"]]
        assert len(selected) == len(set(selected)) == 120
        assert all(stamp in stamps for stamp in selected)
        assert all(abs(r["source_jitter_ns"]) <= 20_000_000 for r in proof["frames"])
        assert proof["fps"] == 30 and proof["frames_duplicated"] == 0
        assert proof["source_original_stamps_preserved"]
        assert proof["received"] == len(stamps) and proof["received"] > 120
        assert proof["resample_discarded"] + proof["tail_discarded"] == len(stamps) - 120
        assert proof["dropped"] == 0 and proof["queue_pending"] == 0
    finally:
        a.cleanup()
    assert not a.root.exists()


def test_lost_source_frame_is_not_filled_or_retimed(tmp_path):
    a = adapter(tmp_path, 3)
    try:
        a.offer(image(stamp_ns=0))
        a.drain_one()
        with pytest.raises(ValueError, match="SOURCE_FRAME_GAP"):
            a.offer(image(stamp_ns=64_000_000))
        assert len(a.rows) == 1 and a.rows[0]["stamp_ns"] == 0
    finally:
        a.cleanup()


def test_seal_cannot_pass_incomplete_120frame_selection(tmp_path):
    a = adapter(tmp_path)
    try:
        a.offer(image(stamp_ns=0))
        a.drain_one()
        with pytest.raises(ValueError, match="INCOMPLETE"):
            a.seal()
    finally:
        a.cleanup()


def test_direct_and_managed_default_cfr_bound_unchanged():
    assert VisionFilePolicy().maximum_cfr_jitter_ns == 1_000_000
    assert VisionFilePolicy().sampling == "DIRECT"
    with pytest.raises(ValueError, match="LEGACY_CFR"):
        VisionFilePolicy(maximum_cfr_jitter_ns=20_000_000)
    with pytest.raises(ValueError, match="NEAREST_SOURCE"):
        VisionFilePolicy(sampling="NEAREST_SOURCE", maximum_cfr_jitter_ns=20_000_000)
