"""Static SOC demo preparation. This module never imports or executes soc_agent."""

import argparse
import hashlib
import json
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

from adaptive_agent_harness.analyzer import AgentAnalyzer, TargetProfiler
from adaptive_agent_harness.analyzer.data import AgentDataRequirementAnalyzer
from adaptive_agent_harness.contracts import (
    BaseImage,
    ContainerHarnessRequest,
    DependencyInstallation,
    HostProfile,
    ResourceLimits,
    SecuritySettings,
    TargetProfile,
    known,
)
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.porting.manager import PortingManager


def dependency_audit(source: Path) -> list[dict[str, str | bool | None]]:
    """Compare declarations with lock metadata without installing/importing dependencies."""
    project, _ = read_regular(source, "pyproject.toml", 2_000_000)
    lock, _ = read_regular(source, "uv.lock", 16 * 1024**2)
    versions: dict[str, list[str]] = {}
    for package in tomllib.loads(lock.decode())["package"]:
        if "version" in package:
            versions.setdefault(package["name"], []).append(package["version"])
    findings = []
    for declaration in tomllib.loads(project.decode())["project"].get("dependencies", []):
        requirement = Requirement(declaration)
        matches = versions.get(requirement.name, [])
        version = matches[0] if len(matches) == 1 else None
        findings.append(
            {
                "name": requirement.name,
                "specifier": str(requirement.specifier),
                "locked_version": version,
                "satisfies_declaration": version in requirement.specifier if version else None,
                "installation_verified": False,
            }
        )
    return findings


def prepare_soc(source: Path, output: Path, host: HostProfile) -> Path:
    """Write a fresh, private review package; leave all execution gates closed.

    The built-in scenario is part of the source bundle, not external operational data.
    Source completeness and dependency installation remain unverified until review.
    """
    source = source.resolve(strict=True)
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError("OUTPUT_MUST_BE_SEPARATE_FROM_SOURCE")
    agent = AgentAnalyzer().analyze(source)
    if agent.project_name.value != "autonomous-soc-agent":
        raise ValueError("UNEXPECTED_SOC_PROJECT")
    # Copy only the explicit runtime Python inventory and the reviewed package assets.
    selected = {
        name: digest
        for name, digest in agent.source.file_hashes.items()
        if name.startswith("src/soc_agent/") and name.endswith(".py")
    }
    required = (
        "src/soc_agent/demo/__main__.py",
        "src/soc_agent/demo/command_center.py",
        "src/soc_agent/demo/scenarios.py",
        "src/soc_agent/demo/composition.py",
        "src/soc_agent/demo/tools.py",
    )
    if not all(name in selected for name in required):
        raise ValueError("SOC_DEMO_SOURCE_INCOMPLETE")
    for name in ("pyproject.toml", "README.md", "src/soc_agent/api/dashboard/style.css"):
        data, _ = read_regular(source, name, 2_000_000)
        selected[name] = hashlib.sha256(data).hexdigest()
    data_requirements = AgentDataRequirementAnalyzer().analyze(agent)
    dependencies = dependency_audit(source)
    platform = {"x86_64": "linux/amd64", "aarch64": "linux/arm64"}.get(
        host.hardware.platform.architecture.value
    )
    if platform is None:
        raise ValueError("UNSUPPORTED_PREPARATION_HOST")
    target = TargetProfile(
        name="SOC offline trial on local host (execution unverified)",
        hardware=host.hardware,
        runtimes=host.runtimes,
        deployment=host.deployment,
    )
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference="python:3.12-slim",
            platforms=(platform,),
            python_version=known("3.12", "proposed container runtime"),
        ),
        argv=(
            "python",
            "-B",
            "-m",
            "soc_agent.demo",
            "seed",
            "--directory",
            "/tmp/soc-harness",
            "--scenario",
            "b",
        ),
        working_directory=known("/opt/agent", "SOC package installation"),
        resource_limits=ResourceLimits(cpu_cores=2, ram_bytes=2**30),
        network_required=known(False, "reviewed demo seed uses scripted LLM and synthetic tools"),
        security=SecuritySettings(
            read_only_rootfs_compatible=known(
                False, "demo seed creates private SQLite state inside the disposable container"
            )
        ),
        source_files=selected,
        # Do not turn a static inventory into an execution-readiness assertion.
        installation=DependencyInstallation(mode="PROJECT", python_executable="python"),
    )
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, model in (
        ("agent", agent),
        ("host", host),
        ("target", target),
        ("request", request),
        ("data-requirements", data_requirements),
    ):
        path = output / f"{name}.json"
        path.write_text(model.model_dump_json(indent=2) + "\n")
        path.chmod(0o600)
    package = PortingManager().prepare_harness(
        agent,
        host,
        target,
        request,
        output_root=output,
    )
    ContainerHarnessBuilder().verify(package.directory)
    # Reanalyze, preserving identity, to detect concurrent source changes as well.
    after = AgentAnalyzer().analyze(source, agent_id=agent.agent_id)
    if (
        after.source.content_sha256 != agent.source.content_sha256
        or after.source.file_hashes != agent.source.file_hashes
    ):
        raise ValueError("SOC_SOURCE_CHANGED_DURING_PREPARATION")
    for name, digest in selected.items():
        data, _ = read_regular(source, name, 2_000_000)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("SOC_ASSET_CHANGED_DURING_PREPARATION")
    report = {
        "schema_version": "phase6a-preparation-v1",
        "status": "INCONCLUSIVE",
        "agent_source_sha256": agent.source.content_sha256,
        "source_bundle_sha256": package.manifest.source_bundle_sha256,
        "specification_sha256": package.manifest.specification_sha256,
        "manifest_sha256": hashlib.sha256(
            (package.directory / "manifest.json").read_bytes()
        ).hexdigest(),
        "package": package.directory.name,
        "source_unchanged": True,
        "data": {
            "kind": "BUILT_IN_SYNTHETIC_SCENARIO",
            "scenario": "b",
            "source_sha256": selected["src/soc_agent/demo/scenarios.py"],
            "external_data_prepared": False,
        },
        "dependencies": [item.model_dump(mode="json") for item in agent.dependencies],
        "dependency_audit": dependencies,
        "image_built": False,
        "execution_authorized": False,
        "execution_verified": False,
        "validated_package": None,
        "baseline": {
            "status": "NOT_RUN",
            "planned_warmups": 1,
            "planned_repetitions": 3,
            "runs": [],
            "wall_clock_seconds": None,
            "cpu_usage": None,
            "ram_bytes": None,
            "success_rate": None,
            "timeout": None,
            "oom": None,
            "data_delivery_latency": None,
            "tool_results": None,
        },
        "candidate_experiments": [],
        "functional_validation": "UNKNOWN",
        "comparison": "INCONCLUSIVE_NO_MEASURED_BASELINE",
        "blockers": [
            "Explicit execution approval has not been supplied",
            "Container build, pinned dependencies and source completeness are unverified",
            "Semantic workflow/tool evaluation contract is not implemented",
            "No measured baseline: evidence-based candidates cannot yet be generated",
        ],
    }
    if host.deployment.docker_access.value is not True:
        report["blockers"].append("Docker Engine access is unavailable or unverified")
    path = output / "inconclusive.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    path.chmod(0o600)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(prepare_soc(args.source, args.output, TargetProfiler().profile_host()))


if __name__ == "__main__":
    main()
