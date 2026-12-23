"""Offline tests of the future kernel fixture; no systemd/cgroup mutations."""

import io
import json
import signal
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from tests.fixtures import personal_cgroup_kernel_probe as probe
from tests.unit.test_interactive_harness import approve

from adaptive_agent_harness.contracts.integration import IntegrationAction


@pytest.mark.parametrize("mode", ["benign", "oom", "no_oom", "attach", "timeout", "cleanup"])
def test_kernel_probe_lifecycle_is_bounded_and_fail_closed(monkeypatch, mode):
    parent = Path("/sys/fs/cgroup/system.slice/fixture.service")
    identifier = uuid4()
    events = []

    class Group:
        name = f"aah-laya-{identifier}"
        before = {"current_bytes": 0, "peak_bytes": 0, "events": {"oom_kill": 0}}

        def __init__(self, *args, **kwargs):
            events.append("init")

        def create(self):
            events.append("create")

        def attach(self, pid):
            events.append("attach")
            if mode == "attach":
                raise ValueError("fixture")

        def _read(self, name):
            return "67108864" if mode in {"oom", "no_oom"} else "2147483648"

        def snapshot(self):
            return {
                "current_bytes": 1024,
                "peak_bytes": 1024,
                "events": {"oom_kill": int(mode == "oom")},
            }

        def cleanup(self, **kwargs):
            events.append("cleanup")
            return mode != "cleanup"

    class Input(io.BytesIO):
        def write(self, value):
            assert "attach" in events
            events.append("release")
            return super().write(value)

    class Process:
        pid = 123456789
        returncode = -signal.SIGKILL if mode in {"oom", "no_oom"} else 0
        stdin = Input()
        stdout = io.BytesIO(b"R")
        waits = 0

        def __init__(self, argv, **kwargs):
            assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
            assert argv[1:4] == ["-I", "-B", "-S"]
            events.append("spawn")

        def wait(self, **kwargs):
            self.waits += 1
            if mode == "timeout" and self.waits == 1:
                raise subprocess.TimeoutExpired("fixture", 5)
            return self.returncode

    monkeypatch.setattr(probe, "FixtureMemoryCgroup", Group)
    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(probe.os, "killpg", lambda *_: events.append("kill"))
    monkeypatch.setattr(
        Path, "read_text", lambda *_: "0::/" + str((parent / Group.name).relative_to(probe.ROOT))
    )
    result = probe.run_case(parent, identifier, oom=mode in {"oom", "no_oom"})
    assert result["status"] == ("PASS" if mode in {"benign", "oom"} else "FAILED")
    assert events.count("spawn") == 1 and events[-1] == "cleanup"
    if mode == "attach":
        assert "release" not in events


@pytest.mark.parametrize("mode", ["expired", "wrong_action", "changed_scope"])
def test_gate_blocks_before_any_cgroup_access(tmp_path, monkeypatch, mode):
    review = tmp_path / "review.json"
    review.write_text(json.dumps({"fixture_scope": {"synthetic": True}}))
    approval = approve(
        {"fixture_scope": {"synthetic": True}, "operation": "BENIGN_2GIB_READBACK_ONCE"},
        IntegrationAction.TOOL,
    )
    if mode == "expired":
        approval = approval.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    elif mode == "wrong_action":
        approval = approval.model_copy(update={"action": IntegrationAction.CONNECT})
    else:
        review.write_text(json.dumps({"fixture_scope": {"synthetic": False}}))
    path = tmp_path / "approval.json"
    path.write_text(approval.model_dump_json())

    def forbidden(*args, **kwargs):
        pytest.fail("cgroup access before valid exact approval")

    monkeypatch.setattr(probe, "FixtureMemoryCgroup", forbidden)
    with pytest.raises(ValueError, match="EXPIRED|SCOPE_MISMATCH"):
        probe.main(review, path, tmp_path / "not-opened-oom-approval.json")
