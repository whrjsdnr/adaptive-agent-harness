"""Static package snapshot/reviews only. Never builds, installs or calls Docker."""

import argparse
import hashlib
import json
import os
import stat
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.secure_build import SecureSourceBuildPlan
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.readiness import deployment_audit
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.porting.trusted_product import POLICY_HASH, SOURCE_INVENTORY
from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder
from adaptive_agent_harness.storage.baseline import create_private_output


def product_inventory(root: Path) -> tuple[dict, dict]:
    """Reject links/unsafe modes; bound package selection without importing Agent code."""
    names = [".gitignore", "README.md", "pyproject.toml", "requirements-build.lock", "uv.lock"]
    package = root / "src/adaptive_agent_harness"
    if package.is_symlink():
        raise ValueError("PRODUCT_SOURCE_LINK")
    for directory, dirs, files in os.walk(package, followlinks=False):
        for name in (*dirs, *files):
            if (Path(directory) / name).is_symlink():
                raise ValueError("PRODUCT_SOURCE_LINK")
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if name in (".gitkeep",) or name.endswith(".pyc"):
                continue
            if not name.endswith(".py"):
                raise ValueError("PRODUCT_UNREVIEWED_PACKAGE_DATA")
            names.append((Path(directory) / name).relative_to(root).as_posix())
    hashes, attributes = {}, {}
    for name in sorted(names):
        raw, mode = read_regular(
            root, name, 16 * 1024**2, reject_hardlinks=True, expected_owner=os.geteuid()
        )
        if mode & 0o022:
            raise ValueError("PRODUCT_SOURCE_PERMISSIONS")
        hashes[name] = hashlib.sha256(raw).hexdigest()
        attributes[name] = {
            "mode": oct(stat.S_IMODE(mode)),
            "uid": os.geteuid(),
            "size_bytes": len(raw),
            "hardlinks": 1,
            "symlink": False,
        }
    return hashes, attributes


def prepare(repository: Path, output: Path, prior_plan: Path) -> dict:
    repository, output = repository.absolute(), output.absolute()
    hashes, attributes = product_inventory(repository)
    audit = deployment_audit(repository)
    if audit["errors"]:
        raise ValueError("PRODUCT_DEPLOYMENT_METADATA_INVALID")
    # Existing policy and contracts are inputs, never inferred execution authorization.
    old = SecureSourceBuildPlan.model_validate_json(prior_plan.read_bytes())
    create_private_output(output.parent, output)
    source = create_private_output(output, output / "product-source")
    for name, digest in hashes.items():
        data, _ = read_regular(repository, name, 16 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("PRODUCT_SOURCE_CHANGED")
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with target.open("xb") as f:
            f.write(data)
    if product_inventory(repository)[0] != hashes:
        raise ValueError("PRODUCT_SOURCE_CHANGED")
    build_output = output / "build-results"  # Not created by this static review.
    request = old.build.request.model_copy(
        update={
            "source": old.build.request.source.model_copy(
                update={
                    "root": str(source),
                    "files": hashes,
                    "inventory_sha256": content_hash(hashes),
                }
            ),
            "output_root": str(build_output),
        }
    )
    build = SourceWheelBuilder().plan(request)
    executor = SecureSourceBuildExecutor()
    plan = executor.prepare(build, old.sandbox)
    try:
        executor.prepare_product(build, old.sandbox)
        policy_blockers = []
    except ValueError as error:
        policy_blockers = [str(error)]
    wheels = []
    for w in (request.backend, *request.backend_dependencies):
        inspected = inspect_wheel(Path(request.backend_root), w.filename, expected=w)
        wheels.append(
            {
                "artifact": inspected.artifact.model_dump(mode="json"),
                "requires_dist": inspected.requirements,
                "requires_python": inspected.requires_python,
            }
        )
    manifest = {
        "root": str(source),
        "files": hashes,
        "attributes_at_origin": attributes,
        "inventory_sha256": content_hash(hashes),
        "file_count": len(hashes),
        "expected_wheel_modules": {n[4:]: h for n, h in hashes.items() if n.startswith("src/")},
        "excluded": [
            "tests",
            "docs",
            "examples",
            "artifacts",
            ".venv",
            ".git",
            "__pycache__",
            "*.pyc",
            ".gitkeep",
            "repository aah shell launcher",
        ],
    }

    def write(name, value):
        with (output / name).open("x") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")

    write("product-source-manifest.json", manifest)
    write("secure-build-plan.json", plan.model_dump(mode="json"))
    write("packaging-audit.json", audit)
    write("backend-verification.json", wheels)
    bindings = {
        n: hashlib.sha256((output / n).read_bytes()).hexdigest()
        for n in (
            "product-source-manifest.json",
            "secure-build-plan.json",
            "backend-verification.json",
        )
    }
    common = {
        "execution_authorized": False,
        "authorized_runs": 0,
        "status": "BLOCKED_NOT_EXECUTABLE",
        "phase": "9F-A",
        "review_generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "input_files_sha256": bindings,
        "cpu": 1,
        "ram_bytes": 536870912,
        "pids": 16,
        "network": "none",
        "python": "3.12.15",
        "automatic_retry": False,
        "failure_policy": "Stop first failure; preserve receipt; cleanup only approved attempt resources; never modify source or existing environments",
    }
    write(
        "build-review.blocked.json",
        {
            **common,
            "operation": "TRUSTED_PRODUCT_BUILD",
            "blockers": policy_blockers
            + ["NEW_EXPLICIT_BUILD_APPROVAL_REQUIRED", "FRESH_IMAGE_ISOLATION_PREFLIGHT_REQUIRED"],
            "current_policy_sha256": POLICY_HASH,
            "current_trusted_inventory": SOURCE_INVENTORY,
            "requested_inventory": content_hash(hashes),
            "implementation_sha256": plan.runtime_implementation_sha256,
            "driver_sha256": hashlib.sha256(
                __import__(
                    "adaptive_agent_harness.runtime.build_sandbox", fromlist=["DRIVER"]
                ).DRIVER.encode()
            ).hexdigest(),
            "image_id": plan.sandbox.image_id,
            "image_evidence": "historical only; not queried",
            "backend_argv": list(plan.argv),
            "sandbox": plan.sandbox.model_dump(mode="json"),
            "host_execution_command": None,
            "timeout_seconds": 180,
            "proposed_max_builds": 1,
            "output_root": str(build_output),
            "minimal_resolution": "Review this exact new snapshot as a new product trust anchor without removing R4 identity checks; bind new policy/implementation/approval. Current shared-user-namespace exception does not cover this snapshot.",
        },
    )
    write(
        "install-review.blocked.json",
        {
            **common,
            "operation": "ISOLATED_CLI_INSTALLATION",
            "blockers": [
                "VERIFIED_PRODUCT_WHEEL_MISSING",
                "EXACT_RUNTIME_DEPENDENCY_WHEEL_SET_REQUIRED",
                "INSTALLER_RUNTIME_HASH_AND_SANDBOX_PREFLIGHT_REQUIRED",
                "NEW_INSTALL_APPROVAL_REQUIRED",
            ],
            "wheel_sha256": None,
            "exact_install_command": None,
            "timeout_seconds_proposed": 180,
            "output_root": str(output / "cli-install-results"),
            "environment": "/output/venv",
            "required_install_flags": ["--offline", "--no-index", "--no-build", "--require-hashes"],
            "postinstall_argv": [
                ["/output/venv/bin/aah", "--help"],
                ["/output/venv/bin/aah", "chat", "--help"],
                ["/output/venv/bin/aah", "doctor"],
            ],
            "verification": [
                "importlib.metadata distribution version/files/console_scripts",
                "aah entrypoint adaptive_agent_harness.cli:main",
                "all file hashes/RECORD",
                "sys.path without existing .venv/Conda/SOC",
                "no unexpected .pth",
                "exit codes and sanitized doctor blockers",
                "clean cwd outside source; no PYTHONPATH; script shebang/interpreter inside venv",
            ],
            "note": "Finalize exact installer/runtime/wheel hashes and command only after verified product build. No placeholder is executable approval.",
        },
    )
    return {"files": len(hashes), "policy_blockers": policy_blockers, "audit": audit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prior-plan", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.repository, args.output, args.prior_plan), indent=2))
