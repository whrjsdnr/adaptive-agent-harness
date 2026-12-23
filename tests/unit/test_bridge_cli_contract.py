"""Pinned usage semantics and durable captured partial evidence; no Docker."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import bridge_runtime_guest as guest

from adaptive_agent_harness.porting.bridge_integration import (
    parse_abi_journal,
    verify_usage_entrypoint,
)


def help_result():
    # Existing observed output, never re-execute the exhausted Live probe.
    return json.loads(Path("tests/fixtures/bridge_cli_usage.json").read_text())


def test_actual_pinned_usage_contract():
    result = help_result()
    assert guest.usage_contract(guest.PINNED_BRIDGE_VERSION, guest.PINNED_BRIDGE_SHA256, result)
    for field, value in [
        ("exit_code", 0),
        ("exit_code", 1),
        ("stdout", "usage"),
        ("stderr", "error while loading shared libraries: missing.so"),
    ]:
        assert not guest.usage_contract(
            guest.PINNED_BRIDGE_VERSION, guest.PINNED_BRIDGE_SHA256, {**result, field: value}
        )
    assert not guest.usage_contract("new-version", guest.PINNED_BRIDGE_SHA256, result)
    assert not guest.usage_contract(guest.PINNED_BRIDGE_VERSION, "a" * 64, result)


@pytest.mark.parametrize(
    "code,stage",
    [
        (255, "Bridge_Entrypoint"),
        (127, "Dynamic_Loader"),
        (1, "Image_CameraInfo_RMW"),
        (1, "Gazebo_ROS_Shared_Load"),
    ],
)
def test_failed_stage_preserves_prior_evidence(monkeypatch, capsys, code, stage):
    results = iter(
        [
            SimpleNamespace(returncode=0, stdout=b"ELF64", stderr=b""),
            SimpleNamespace(returncode=code, stdout=b"", stderr=b"failure"),
        ]
    )
    monkeypatch.setattr(guest.subprocess, "run", lambda *a, **kw: next(results))
    journal = guest.ABIJournal()
    journal.command(["readelf", "-h", "/test"], {}, stage="ELF_DT_NEEDED")
    with pytest.raises(ValueError, match="BRIDGE_ABI_COMMAND_FAILED"):
        journal.command(["probe"], {}, stage=stage)
    records = parse_abi_journal(capsys.readouterr().err)
    assert [row["verdict"] for row in records] == ["PASS", "FAILED"]
    assert records[-1]["exit_code"] == code
    assert records[-1]["stage"] == stage
    assert records[-1]["elapsed_seconds"] >= 0
    assert json.loads(json.dumps(records)) == records


def test_success_and_journal_tamper(monkeypatch, capsys):
    monkeypatch.setattr(
        guest.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"ok", stderr=b""),
    )
    j = guest.ABIJournal()
    assert j.command(["probe"], {}) == "ok"
    raw = capsys.readouterr().err
    assert parse_abi_journal(raw)[0]["verdict"] == "PASS"
    with pytest.raises(ValueError, match="JOURNAL_INTEGRITY"):
        parse_abi_journal(raw.replace('"stdout": "ok"', '"stdout": "altered"'))


def test_timeout_is_failure_evidence(monkeypatch, capsys):
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired(["probe"], 1)

    monkeypatch.setattr(guest.subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        guest.ABIJournal().command(["probe"], {}, 1)
    assert parse_abi_journal(capsys.readouterr().err)[0]["exit_code"] is None


def test_host_rejects_unqualified_255():
    assert not verify_usage_entrypoint({"help_exit_code": 255})


def test_pinned_host_acceptance_and_evidence_binding(monkeypatch, capsys):
    actual = help_result()
    monkeypatch.setattr(
        guest.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=255, stdout=actual["stdout"].encode(), stderr=actual["stderr"].encode()
        ),
    )
    journal = guest.ABIJournal()
    for stage in [
        "Package_Inventory",
        "ELF_DT_NEEDED",
        "Dynamic_Loader",
        "Gazebo_ROS_Shared_Load",
        "Image_CameraInfo_Type_Support",
        "RMW",
    ]:
        journal.record(stage, ["fixture"], 0, "ok", "", guest.time.monotonic(), "PASS")
    journal.command(
        ["/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge", "--help"],
        {},
        stage="Bridge_Entrypoint",
        accept=lambda r: guest.usage_contract(
            guest.PINNED_BRIDGE_VERSION, guest.PINNED_BRIDGE_SHA256, r
        ),
    )
    result = {
        "help_exit_code": 255,
        "entrypoint_contract": "PINNED_USAGE_RETURN_MINUS_ONE",
        "entrypoint_package_version": guest.PINNED_BRIDGE_VERSION,
        "entrypoint_binary_sha256": guest.PINNED_BRIDGE_SHA256,
        "help_output": actual["stdout"],
        "stages": parse_abi_journal(capsys.readouterr().err),
    }
    assert verify_usage_entrypoint(result)
    result["stages"][0]["stdout"] = "tampered"
    assert not verify_usage_entrypoint(result)
