"""Controller integration with a fake Docker transport and real fresh SQLite Audit."""

import hashlib
import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts import prepare_camera_closure_probe as prepare
from scripts import run_camera_closure_probe as runner
from tests.unit.test_buildkit_watchdog import observation

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.px4_simulation import SimulationResourcePolicy
from adaptive_agent_harness.porting import camera_runtime, support_access
from adaptive_agent_harness.runtime import buildkit_watchdog, docker
from adaptive_agent_harness.runtime.camera_inventory import publish_helper_artifact

ELF_BYTES = b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\x00" + b"\0" * 44


def reviewed(
    tmp_path,
    monkeypatch,
    *,
    approved=True,
    compile_failure=False,
    export_failure=False,
    cleanup_failure=False,
    inventory_only=False,
    status_tamper=False,
):
    root = tmp_path / "execution"
    ancestor = tmp_path / "ancestor/receipt.json"
    ancestor.parent.mkdir()
    ancestor.write_text("{}")
    (tmp_path / "support-access.json").write_text("{}")
    (tmp_path / "prepared-ledger.json").write_text('{"status":"PREPARED"}')
    image = {"Id": "sha256:" + "c" * 64, "Architecture": "amd64", "Config": {}, "RootFS": {}}
    prefix = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
    output_contract = camera_runtime.prepare_helper_output(
        tmp_path,
        "11111111-1111-4111-8111-111111111111",
        guest_uid=os.geteuid(),
        guest_gid=os.getegid(),
    )
    scope = {
        "operation": "CAMERA_CLOSURE_INVENTORY_AND_SINGLE_HELPER_COMPILE",
        "audit_completion_contract": "STRICT_COMMIT_V1",
        "artifact_export_protocol": "PERSISTENT_BIND_V1",
        "artifact_output_contract": output_contract,
        "artifact_maximum_bytes": 4 * 1024**2,
        "run_id": "11111111-1111-4111-8111-111111111111",
        "session_id": "fixture-session",
        "project_root": str(Path.cwd()),
        "execution_root": str(root),
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "implementation_sha256": "a" * 64,
        "image_id": image["Id"],
        "image_config_and_rootfs_sha256": content_hash({"config": {}, "rootfs": {}}),
        "resource_policy": SimulationResourcePolicy().model_dump(mode="json"),
        "container_seconds": 150,
        "overall_seconds": 215,
        "commands": {
            key: prefix + args
            for key, args in {
                "create": ["create", "fixture"],
                "start": ["start", "fixture"],
                "inspect": ["inspect", "fixture"],
                "logs": ["logs", "fixture"],
                "stop": ["stop", "--time", "5", "fixture"],
                "kill_if_still_owned_and_running": ["kill", "fixture"],
                "remove_after_confirmed_stop": ["rm", "fixture"],
            }.items()
        },
    }
    if inventory_only:
        scope.update(
            operation="BRIDGE_INSTALLED_STATUS_AND_ABI_READ_ONLY",
            artifact_export_protocol="READ_ONLY_INVENTORY_V1",
            artifact_output_contract=None,
            max_helper_compiles=0,
            maximum_guest_log_bytes=32 * 1024**2,
        )
    review = {
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "bound_files": {str(ancestor): hashlib.sha256(ancestor.read_bytes()).hexdigest()},
    }
    path = tmp_path / "review.json"
    path.write_text(json.dumps(review))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(prepare, "implementation_hash", lambda: "a" * 64)
    monkeypatch.setattr(support_access, "verify_scope_support_access", lambda scope: None)

    class Sampler:
        def __init__(self, *args, **kwargs):
            pass

        def sample(self):
            return observation(monotonic_seconds=time.monotonic(), oom_kill_count=0)

    monkeypatch.setattr(buildkit_watchdog, "LinuxBuildHostSampler", Sampler)
    monkeypatch.setattr(
        camera_runtime, "verify_camera_completion", camera_runtime.restore_camera_completion
    )
    calls = []

    class Docker:
        def __init__(self, **kwargs):
            self.running = False
            self.proof = None

        def command(self, args, **kwargs):
            calls.append(args)
            value = b""
            if args[:2] == ["image", "inspect"]:
                value = json.dumps([image]).encode()
            elif args[0] == "create":
                value = b"fixture-container"
            elif args[0] == "inspect":
                value = json.dumps(
                    [
                        {
                            "Id": "fixture-container",
                            "Image": image["Id"],
                            "Config": {
                                "Labels": {
                                    "org.adaptive-harness.camera-closure": "11111111-1111-4111-8111-111111111111"
                                },
                                "User": "65532:65532",
                            },
                            "HostConfig": {
                                "NetworkMode": "none",
                                "ReadonlyRootfs": True,
                                "Memory": 3221225472,
                                "MemorySwap": 3221225472,
                                "PidsLimit": 128,
                                "NanoCpus": 2000000000,
                                "CpusetCpus": "0,1",
                            },
                            "Mounts": [
                                {
                                    "Destination": "/opt/harness",
                                    "RW": False,
                                    "Source": "fixture-support",
                                },
                                {
                                    "Destination": "/artifacts",
                                    "RW": True,
                                    "Source": output_contract["root"],
                                },
                            ][:1]
                            if inventory_only
                            else [
                                {
                                    "Destination": "/opt/harness",
                                    "RW": False,
                                    "Source": "fixture-support",
                                },
                                {
                                    "Destination": "/artifacts",
                                    "RW": True,
                                    "Source": output_contract["root"],
                                },
                            ],
                            "State": {
                                "Pid": 0,
                                "Running": self.running,
                                "ExitCode": 1 if compile_failure else 0,
                                "OOMKilled": False,
                            },
                        }
                    ]
                ).encode()
            elif args[0] == "logs":
                if inventory_only:
                    status = b"Package: fixture\nStatus: install ok installed\nVersion: 1\nArchitecture: amd64\n"
                    value = json.dumps(
                        {
                            "uid": 65532,
                            "architecture": "x86_64",
                            "gazebo_started": False,
                            "agent_started": False,
                            "dpkg_status": {
                                "raw": status.decode(),
                                "bytes": len(status),
                                "sha256": "f" * 64
                                if status_tamper
                                else hashlib.sha256(status).hexdigest(),
                                "actual_guest_file": True,
                            },
                        }
                    ).encode()
                    return docker.CommandResult(value, b"")
                value = json.dumps(
                    {
                        "uid": 65532,
                        "architecture": "x86_64",
                        "gazebo_started": False,
                        "agent_started": False,
                        "helper_compile": {"exit_code": 1 if compile_failure else 0},
                        "helper_export": self.proof,
                        "persisted_helper_elf": {
                            "shared_resolution": {
                                "exit_code": 0,
                                "stdout": "fixture libraries resolved",
                            }
                        },
                        "helper_entrypoint_probe": {"exit_code": 64},
                        "helper_elf": {
                            "elf": True,
                            "sha256": hashlib.sha256(ELF_BYTES).hexdigest(),
                        },
                        **(
                            {"first_failure": "CAMERA_HELPER_COMPILE_FAILED"}
                            if compile_failure
                            else (
                                {"first_failure": "EXPORT_FIXTURE_FAILURE"}
                                if export_failure
                                else {}
                            )
                        ),
                    }
                ).encode()
            elif args[0] == "cp":
                raise AssertionError("No Docker cp allowed for persistent output")
            elif args[0] == "start":
                if not inventory_only and not compile_failure and not export_failure:
                    source = tmp_path / "fixture-helper-source"
                    source.write_bytes(ELF_BYTES)
                    self.proof = publish_helper_artifact(
                        source,
                        Path(output_contract["root"]),
                        output_contract,
                        hashlib.sha256(ELF_BYTES).hexdigest(),
                    )
                self.running = False
            elif args[0] in {"stop", "kill"}:
                self.running = False
            elif args[0] == "rm" and cleanup_failure:
                raise OSError("CLEANUP_FIXTURE_FAILURE")
            elif args[0] not in {"ps", "start", "rm", "stop", "kill"}:
                raise AssertionError(args)
            return docker.CommandResult(value, b"")

    monkeypatch.setattr(docker, "DockerCLI", Docker)
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=review["scope_sha256"],
            approved_by="OFFLINE_FIXTURE_ONLY",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
            review_sha256=sha,
            status="APPROVED" if approved else "REQUESTED",
        ).model_dump(mode="json")
        for a in ["SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    grants_path = tmp_path / "grants.json"
    grants_path.write_text(json.dumps({"review_sha256": sha, "grants": grants}))
    return path, sha, grants_path, root, calls


def test_controller_uses_commit_barrier_and_final_restoration(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(tmp_path, monkeypatch)
    runner.main(path, sha, grants)
    report = json.loads((root / "final-report.json").read_text())
    assert (
        report["status"] == "COMPLETED"
        and report["completion_proof"]["critical_events_verified"] == 3
    )
    assert report["counts"]["helper_compiles_used"] == 1
    assert [c[0] for c in calls].count("create") == 1
    assert [c[0] for c in calls].count("start") == 1
    assert [c[0] for c in calls].count("cp") == 0
    assert [c[0] for c in calls].count("rm") == 1
    with pytest.raises(ValueError, match="ALREADY_CLAIMED"):
        runner.main(path, sha, grants)


def test_requested_grants_cannot_create_or_claim(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(tmp_path, monkeypatch, approved=False)
    with pytest.raises(ValueError, match="NOT_GRANTED"):
        runner.main(path, sha, grants)
    assert not root.exists() and not calls


def test_first_failure_is_preserved_cleanup_no_retry(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(tmp_path, monkeypatch, compile_failure=True)
    runner.main(path, sha, grants)
    report = json.loads((root / "final-report.json").read_text())
    assert report["status"] == "HALTED"
    assert report["first_failure"]["reason"] == "CAMERA_HELPER_COMPILE_FAILED"
    assert report["cleanup"]["removed"]
    assert [c[0] for c in calls].count("start") == 1
    assert not any(c[0] == "cp" for c in calls)


def test_persistent_export_survives_guest_exit_and_cleanup(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(tmp_path, monkeypatch)
    runner.main(path, sha, grants)
    assert not any(c[0] in {"cp", "exec"} for c in calls)
    assert (tmp_path / "output/gz-camera").read_bytes() == ELF_BYTES
    assert json.loads((root / "helper-preserved-after-cleanup.json").read_text())["host_verified"]


def test_artifact_failure_and_cleanup_failure_remain_distinct(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(
        tmp_path, monkeypatch, export_failure=True, cleanup_failure=True
    )
    runner.main(path, sha, grants)
    report = json.loads((root / "final-report.json").read_text())
    assert report["status"] == "HALTED"
    assert report["first_failure"]["reason"] == "EXPORT_FIXTURE_FAILURE"
    assert any(
        e["stage"] == "CLEANUP" and e["reason"] == "CLEANUP_FIXTURE_FAILURE"
        for e in report["secondary_errors"]
    )
    assert [c[0] for c in calls].count("cp") == 0


def test_inventory_only_reuses_barrier_cleanup_and_status_restore(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(tmp_path, monkeypatch, inventory_only=True)
    runner.main(path, sha, grants)
    result = json.loads((root / "final-report.json").read_text())
    assert result["status"] == "COMPLETED" and result["installed_status_verified"]
    assert result["counts"] == {
        "container_start_attempts": 1,
        "probe_used": 1,
        "helper_compiles_used": 0,
    }
    assert result["completion_proof"]["critical_events_verified"] == 3
    assert (root / "installed-dpkg-status").stat().st_mode & 0o777 == 0o600
    assert not list((tmp_path / "output").iterdir())
    assert [c[0] for c in calls].count("start") == [c[0] for c in calls].count("rm") == 1
    assert not any(c[0] in {"cp", "exec", "build"} for c in calls)
    (root / "installed-dpkg-status").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="INSTALLED_STATUS_ARTIFACT_CHANGED"):
        camera_runtime.restore_camera_completion(root)


def test_inventory_status_hash_failure_preserves_error_and_cleanup(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(
        tmp_path, monkeypatch, inventory_only=True, status_tamper=True
    )
    runner.main(path, sha, grants)
    result = json.loads((root / "final-report.json").read_text())
    assert result["status"] == "HALTED" and not result["installed_status_verified"]
    assert result["cleanup"]["removed"] and result["counts"]["helper_compiles_used"] == 0
    assert [c[0] for c in calls].count("start") == 1


def test_inventory_proof_is_preserved_when_restart_is_refused(tmp_path, monkeypatch):
    path, sha, grants, root, calls = reviewed(tmp_path, monkeypatch, inventory_only=True)
    runner.main(path, sha, grants)
    assert json.loads((root / "final-report.json").read_text())["installed_status_verified"]
    before = (root / "receipt.json").read_bytes()
    with pytest.raises(ValueError, match="ALREADY_CLAIMED"):
        runner.main(path, sha, grants)
    assert (root / "receipt.json").read_bytes() == before
    assert [c[0] for c in calls].count("start") == 1
