"""Auxiliary preflight evidence regression; no simulation execution."""

import json
from datetime import UTC, datetime
from enum import StrEnum

import pytest
from pydantic import BaseModel
from scripts.phase15_standalone_preflight import (
    PreflightEvidence,
    PreflightEvidenceError,
    publish_preflight,
)

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildHostSample


@pytest.fixture
def sample():
    return BuildHostSample(
        monotonic_seconds=1,
        available_bytes=4 * 1024**3,
        swap_used_bytes=0,
        memory_some_avg10=0,
        memory_full_avg10=0,
        cpu_some_avg10=1,
        cpu_full_avg10=0,
        disk_free_bytes={"/": 16 * 1024**3},
        disk_io_sectors={"disk": (1, 2)},
        observer_pid=123,
        observer_starttime=1,
    )


def test_sample_nested_model_enum_datetime_roundtrip(tmp_path, sample):
    class State(StrEnum):
        READY = "READY"

    class Nested(BaseModel):
        at: datetime
        state: State
        sample: BuildHostSample

    nested = Nested(at=datetime.now(UTC), state=State.READY, sample=sample)
    path = tmp_path / "preflight.json"
    publish_preflight(path, sample, {"nested": {"rows": [nested]}})
    restored = PreflightEvidence.model_validate_json(path.read_bytes())
    assert restored.host_sample == sample
    assert restored.details["nested"]["rows"][0] == nested.model_dump(mode="json")
    assert restored.stage == "PREFLIGHT_NOT_RUNTIME"
    assert path.stat().st_mode & 0o777 == 0o600
    assert set(p.name for p in tmp_path.iterdir()) == {"preflight.json"}


@pytest.mark.parametrize("failure", ["schema", "serialization", "fsync", "collision"])
def test_failure_no_partial_publication_preserves_prior_evidence(
    tmp_path, sample, monkeypatch, failure
):
    import adaptive_agent_harness.storage.baseline as storage

    prior = {
        name: b"preserve exact bytes" for name in ["receipt.json", "audit.sqlite", "ledger.json"]
    }
    for name, raw in prior.items():
        (tmp_path / name).write_bytes(raw)
    destination = tmp_path / "preflight.json"
    details = {}
    if failure == "schema":
        sample = sample.model_copy(update={"available_bytes": -1})
        sample = sample.model_dump(mode="json")
    elif failure == "serialization":
        details = {"unsupported": object()}
    elif failure == "fsync":

        def fail(_):
            raise OSError("SYNTHETIC_FSYNC_FAILURE")

        monkeypatch.setattr(storage.os, "fsync", fail)
    else:
        destination.write_text(json.dumps({"old": "immutable"}))
    with pytest.raises(PreflightEvidenceError, match="BEFORE_RUNTIME") as caught:
        publish_preflight(destination, sample, details)
    assert caught.value.__cause__ is not None
    if failure == "collision":
        assert json.loads(destination.read_bytes()) == {"old": "immutable"}
    else:
        assert not destination.exists()
    assert not list(tmp_path.glob(".baseline-*"))
    assert all((tmp_path / name).read_bytes() == raw for name, raw in prior.items())
