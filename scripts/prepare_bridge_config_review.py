"""Prepare inactive config-only OCI repair from preserved successful installation evidence."""

import json
from datetime import datetime
from pathlib import Path

from scripts.prepare_bridge_runtime_review import prepare, save, sha, validate_review

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import BridgeConfigRecoveryWatchdogPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.bridge_integration import verify_install_stage_result
from adaptive_agent_harness.runtime.managed import implementation_hash


def prepare_config(root: Path) -> Path:
    project = Path.cwd()
    prior = project / "artifacts/phase16-i-safe-path-recovery-20261027/prepared-final/execution"
    old = (
        project
        / "artifacts/phase16-i-bridge-runtime-integration-20261027/review-final/execution/debs"
    )
    prior_report = json.loads((prior / "final-report.json").read_bytes())
    assert prior_report["status"] == "HALTED" and prior_report["counts"]["ABI_probes_used"] == 0
    source_file = next((prior / "commands").glob("*derived-image-inspect.stdout"))
    source = json.loads(source_file.read_bytes())[0]
    assert source["Id"] == "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"
    review_path = prepare(root, reuse_debs=old)
    review = json.loads(review_path.read_bytes())
    scope = review["scope"]
    execution = Path(scope["execution_root"])
    lock = json.loads(Path(scope["lock_path"]).read_bytes())
    install = json.loads((prior / "install-result.json").read_bytes())
    verify_install_stage_result(
        install, Path(lock["actual_status"]["path"]).read_bytes(), lock["packages"]
    )
    scope.update(
        {
            "operation": "BRIDGE_EXISTING_LAYER_CONFIG_RECOVERY_ABI",
            "source_image_id": source["Id"],
            "source_manifest_digest": source["Descriptor"]["digest"],
            "source_inspect_sha256": content_hash(source),
            "prior_install_result": str(prior / "install-result.json"),
            "implementation_sha256": implementation_hash(),
            "resource_policy": BridgeConfigRecoveryWatchdogPolicy().model_dump(mode="json"),
            "maximum_session_seconds": 2700,
            "export_seconds": 300,
            "load_seconds": 180,
            "OCI_IO_seconds": 1800,
            "OCI_IO_bytes_per_second": 8 * 1024**2,
            "maximum_archive_bytes": 2 * 1024**3,
            "maximum_OCI_exports": 1,
            "maximum_config_repairs": 1,
            "maximum_image_loads": 1,
            "ABI_container_seconds": 90,
            "maximum_containers": 1,
            "maximum_install_containers": 0,
            "maximum_image_commits": 0,
            "maximum_import_preflight_containers": 0,
            "config_contract": {
                "restore": "All Base Config keys including optional/unknown fields; only LD_LIBRARY_PATH and new owner label may differ",
                "null_command_semantics": "OCI JSON null/absent or empty arrays only; no docker commit --change merge",
                "layer_change": "none; source compressed blob SHA256 and diff_ids must remain identical",
                "source_install_reused": True,
                "source_image_and_failed_verdict_preserved": True,
                "load_acceptance": "actual manifest digest, full config, identical source RootFS and original Base prefix",
                "package_verification": "same full dpkg status SHA, 13 exact versions, dpkg --verify MD5 and Bridge ELF SHA256/ABI",
                "memory_scope": "1MiB buffers; no layer decompression/recompression; daemon export/load not hard-cgroup limited",
                "disk_budget": "8GiB minimum per unchanged Balanced policy; two <=2GiB archives plus <=2GiB layout",
            },
            "stages": [
                "Exact SHA, grants, bound inputs, old HALTED/156-row Audit, Base/source image identity and host resources",
                "Durable SESSION_OPEN; independent immutable claim; no old budget reuse",
                "Durable BUILD_IMAGE; one source docker image save; partial archives quarantined on any failure",
                "Reuse local_oci bounded staging/hash verification and OCIIOControl; rewrite only metadata in new owned layout",
                "Pack only reachable graph with unchanged layers; one docker image load under new tag; compare exact Config and digests before ABI",
                "Durable INVOKE_TOOL; one readonly UID65532 network-none ABI/container file probe with CPU2/RAM3GiB/swap0/PID128",
                "Durable TERMINATE_AGENT; owned-only stop/remove, source/Base unchanged; preserve all images/partial files",
                "Queue drain, checkpoint, hash chain, row/writer agreement and separate-process Receipt/Ledger restore before any VERIFIED",
            ],
            "scope_exclusions": [
                "All network/DEB acquisition/APT/reinstallation",
                "Docker commit, image removal, old tags replacement",
                "Helper/PX4/Gazebo compilation",
                "Camera/Gazebo/PX4/ROS topic/Vision Agent Live",
                "User Agent/maps changes",
                "Host system/admin changes",
                "Git stage/commit/push",
            ],
        }
    )
    scope.pop("import_preflight_contract", None)
    scope.pop("late_binding", None)
    docker = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
    abi_name = next(n for n in scope["commands"]["stages"] if n.startswith("aah-bridge-abi-"))
    abi_create = scope["commands"]["create_abi"]
    scope["commands"] = {
        "export_source": docker
        + ["image", "save", "--output", str(execution / "source-image.tar"), source["Id"]],
        "load_repaired": docker
        + ["image", "load", "--input", str(execution / "repaired-image.tar")],
        "create_abi": abi_create,
        "derived_inspect": docker + ["image", "inspect", scope["image_tag"]],
        "stages": {abi_name: scope["commands"]["stages"][abi_name]},
    }
    scope["commands_sha256"] = content_hash(scope["commands"])
    # These files are newly prepared in this call, not past or approved execution records.
    review_path.rename(review_path.with_name("install-template-NOT-AUTHORIZED.json"))
    ledger_path = root.absolute() / "prepared-ledger.json"
    ledger_path.rename(ledger_path.with_name("install-template-ledger-NOT-AUTHORIZED.json"))
    scope_sha = content_hash(scope)
    save(
        ledger_path,
        {
            "status": "PREPARED",
            "run_id": scope["run_id"],
            "session_id": scope["session_id"],
            "scope_sha256": scope_sha,
            "OCI_exports_used": 0,
            "config_repairs_used": 0,
            "image_loads_used": 0,
            "ABI_probes_used": 0,
            "install_used": 0,
            "prior_sessions_reused": False,
        },
    )
    bound = review["bound_files"]
    bound[str(ledger_path)] = sha(ledger_path)
    for f in [
        *prior.rglob("*"),
        Path(__file__).absolute(),
        project / "src/adaptive_agent_harness/porting/local_oci.py",
        project / "src/adaptive_agent_harness/contracts/buildkit_watchdog.py",
    ]:
        if f.is_file():
            bound[str(f)] = sha(f)
    approvals = [
        IntegrationApproval(
            action=action,
            subject_sha256=scope_sha,
            approved_by="USER_APPROVAL_REQUIRED",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
        ).model_dump(mode="json")
        for action in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    save(
        review_path,
        {
            "status": "REQUESTED_NOT_AUTHORIZED",
            "scope": scope,
            "scope_sha256": scope_sha,
            "bound_files": bound,
            "approvals": approvals,
        },
    )
    validate_review(review_path, sha(review_path))
    print(
        json.dumps(
            {
                "review": str(review_path),
                "sha256": sha(review_path),
                "status": "PREPARED_CONFIG_ONLY_NO_EXECUTION",
            }
        )
    )
    return review_path


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    prepare_config(parser.parse_args().output)
