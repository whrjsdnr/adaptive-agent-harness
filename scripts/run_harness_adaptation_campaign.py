"""Phase21 offline source-bound fixtures. No Agent import, network or Runtime execution."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from packaging.tags import sys_tags
from scripts.prepare_generalized_adaptation import mog2_metadata

from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import CompatibilityTarget, DistributionMetadata
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessRequest,
    ContainerHarnessSpecification,
)
from adaptive_agent_harness.contracts.profiles import AgentProfile, ResourceLimits, TargetProfile
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.adaptation_campaign import fixture_campaign
from adaptive_agent_harness.orchestration.bootstrap import local_profile
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.runtime.managed import implementation_hash

PRIOR = Path("artifacts/phase20f-generalized-adaptation-20261103/manifests/three-agent-final")


def save(path, data):
    with path.open("x") as f:
        json.dump(data, f, indent=2, allow_nan=False)


def run(root):
    root = root.absolute()
    no_symlink_ancestors(root)
    if not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("CAMPAIGN_PROJECT_OUTPUT_REQUIRED")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = root / "campaigns"
    destination.mkdir(mode=0o700)
    revision = implementation_hash()
    script_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    save(
        destination / "implementation-revision.json",
        {
            "implementation_sha256": revision,
            "script_sha256": script_sha,
            "scope": "OFFLINE_CAMPAIGN_NO_EXECUTION_AUTHORITY",
        },
    )
    input_paths = [
        *PRIOR.glob("*-agent.json"),
        *PRIOR.glob("*-assessment.json"),
        Path(
            "artifacts/phase20e-runtime-closure-20261103/manifests/wheel-closure/wheel-revalidation.json"
        ),
        Path("scripts/prepare_generalized_adaptation.py"),
    ]
    save(
        destination / "input-evidence-manifest.json",
        {
            "scope": "READ_ONLY_SNAPSHOT_NOT_CURRENT_RUNTIME_TRUST",
            "files": [
                {
                    "path": str(p),
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    "bytes": p.stat().st_size,
                }
                for p in sorted(input_paths)
            ],
        },
    )
    host = local_profile()
    mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    available = int(mem["MemAvailable"].split()[0]) * 1024
    cores = min(2, host.hardware.resources.cpu_cores.value or 0, len(os.sched_getaffinity(0)))
    if not cores:
        raise ValueError("CAMPAIGN_HOST_CPU_UNKNOWN")
    pool = sample_admission_pool(
        ResourceLimits(cpu_cores=float(cores), ram_bytes=host.hardware.resources.ram_bytes.value),
        {},
    )
    if pool.cpu_cores.value is None or pool.ram_bytes.value is None:
        raise ValueError("CAMPAIGN_HOST_CGROUP_CAPACITY_UNKNOWN")
    cores = pool.cpu_cores.value
    available = min(available, pool.ram_bytes.value)
    target = TargetProfile.simulate_resources(
        host,
        ResourceLimits(cpu_cores=float(cores), ram_bytes=int(available * 0.75)),
        "Phase21 LOCAL RESOURCE SIMULATION; drone device UNKNOWN",
    )
    save(
        destination / "hardware-profile.json",
        {
            "host": host.model_dump(mode="json"),
            "target": target.model_dump(mode="json"),
            "observed_available_ram_bytes": available,
            "available_ram_is_not_reserved": True,
            "project_cpu_proposal_ceiling": cores,
            "admission_sample": pool.model_dump(mode="json"),
        },
    )
    old_wheels = json.loads(
        Path(
            "artifacts/phase20e-runtime-closure-20261103/manifests/wheel-closure/wheel-revalidation.json"
        ).read_text()
    )
    drone_metadata = tuple(
        DistributionMetadata(
            name=r["artifact"]["name"],
            version=r["artifact"]["version"],
            requires_python=r["requires_python"],
            requirements=tuple(r["requirements"]),
            provides_extras=tuple(r["provides_extras"]),
            sha256=r["artifact"]["metadata_sha256"],
            reference=r["artifact"]["filename"],
            origin="WHEEL",
        )
        for r in old_wheels
    )
    mog2, _ = mog2_metadata()
    context = CompatibilityTarget(
        python_version="3.12.3",
        sys_platform="linux",
        architecture="x86_64",
        compatible_tags=tuple(str(t) for t in sys_tags()),
    )
    summaries = []
    for name, metadata, fixture_bytes in [
        ("lightweight_python", (), 64 * 1024**2),
        ("existing_mog2", mog2, 96 * 1024**2),
        ("real_drone", drone_metadata, 256 * 1024**2),
    ]:
        folder = destination / name
        folder.mkdir(mode=0o700)
        original = AgentProfile.model_validate_json((PRIOR / (name + "-agent.json")).read_bytes())
        agent = AgentAnalyzer().analyze(
            Path(original.source.root),
            operational_requirements=original.requirements,
            include_requirement_analysis=True,
        )
        if agent.source.content_sha256 != original.source.content_sha256:
            raise ValueError("CAMPAIGN_SOURCE_CHANGED")
        previous = json.loads((PRIOR / (name + "-assessment.json")).read_text())
        old_spec = ContainerHarnessSpecification.model_validate(previous["harness_specification"])
        generator = HarnessSpecificationGenerator()
        real_budget = generator.propose_resource_budget(
            host,
            available_ram_bytes=available,
            cpu_quota=cores,
            agent_bytes=agent.requirements.min_ram_bytes.value,
            overhead_bytes=32 * 1024**2,
        )
        fixture_budget = generator.propose_resource_budget(
            host,
            available_ram_bytes=available,
            cpu_quota=cores,
            agent_bytes=fixture_bytes + (384 * 288 * 3) * (32 + 4 + 8),
            overhead_bytes=32 * 1024**2,
        )
        if fixture_budget.limits is None:
            raise ValueError("CAMPAIGN_FIXTURE_BUDGET_UNAVAILABLE")
        models, model_root = {}, None
        if name == "real_drone":
            model_root = Path("AI_DRONE_TEAM_HANDOFF_V2/02_MODELS").absolute()
            for model in sorted(model_root.glob("*.pt")):
                no_symlink_ancestors(model)
                with model.open("rb") as stream:
                    models[model.name] = hashlib.file_digest(stream, "sha256").hexdigest()
            declared_models = json.loads((model_root / "model_metadata.json").read_text())
            if {row["file"]: row["sha256"] for row in declared_models} != models or any(
                (model_root / row["file"]).stat().st_size != row["size"] for row in declared_models
            ):
                raise ValueError("CAMPAIGN_MODEL_PROVENANCE_CHANGED")
            save(
                folder / "model-artifacts.json",
                {
                    "root": str(model_root),
                    "files": models,
                    "total_bytes": sum((model_root / n).stat().st_size for n in models),
                    "scope": "STATIC_READ_ONLY_HASH_NOT_TORCH_LOAD",
                    "actual_inference_memory": "UNKNOWN",
                    "prior_metadata_sha256": hashlib.sha256(
                        (model_root / "model_metadata.json").read_bytes()
                    ).hexdigest(),
                },
            )
        request = ContainerHarnessRequest.model_validate(
            {
                **{
                    k: v
                    for k, v in old_spec.model_dump(mode="json").items()
                    if k in ContainerHarnessRequest.model_fields
                    and k not in {"schema_version", "created_at"}
                },
                "source_files": agent.source.file_hashes,
                "resource_limits": fixture_budget.limits.model_dump(mode="json"),
            }
        )
        lock = "".join(
            "[[package]]\nname="
            + json.dumps(m.name)
            + "\nversion="
            + json.dumps(m.version)
            + "\n\n"
            for m in metadata
        ).encode()
        assessment = PortingManager().assess_agent_adaptation(
            agent,
            target,
            context=context,
            metadata=metadata,
            artifact_reports=tuple(old_wheels) if name == "real_drone" else (),
            locks=(lock,) if metadata else (),
            host=host,
            request=request,
        )
        if assessment.harness_specification is None:
            raise ValueError("CAMPAIGN_STATIC_GENERATION_BLOCKED")
        spec = ContainerHarnessSpecification.model_validate(assessment.harness_specification)
        save(folder / "agent-profile.json", agent.model_dump(mode="json"))
        save(folder / "assessment.json", assessment.model_dump(mode="json"))
        save(folder / "initial-harness.json", spec.model_dump(mode="json"))
        initial_binding = PortingManager().bind_agent(
            spec,
            agent,
            model_files=models,
            model_root=model_root,
            io_contract={
                "input": "UNKNOWN_UNTIL_SENSOR_CONTRACT_BOUND",
                "output": "UNKNOWN_UNTIL_RUNTIME_SCHEMA_VALIDATION",
            },
        )
        save(folder / "initial-binding.json", initial_binding.model_dump(mode="json"))
        save(
            folder / "resource-proposals.json",
            {
                "actual_requirements_proposal": real_budget.model_dump(mode="json"),
                "fixture_only_proposal": fixture_budget.model_dump(mode="json"),
                "fixture_parameters_origin": "CODEX_ASSISTED_DECLARED_MODEL_NOT_MEASURED_AGENT_MEMORY",
                "evaluation_workload": {
                    "agent_bytes": fixture_bytes,
                    "overhead_bytes": 32 * 1024**2,
                    "frame_bytes": 384 * 288 * 3,
                    "frame_ms": 30,
                },
            },
        )
        state = fixture_campaign(
            spec,
            agent,
            target,
            path=folder / "campaign.sqlite",
            campaign_id="phase21-" + name,
            model_files=models,
            model_root=model_root,
            fixture_workload={
                "agent_bytes": fixture_bytes,
                "overhead_bytes": 32 * 1024**2,
                "frame_bytes": 384 * 288 * 3,
                "frame_ms": 30,
            },
            progress=lambda c, name=name: print(
                "CYCLE_CHECKPOINTED", name, c.cycle_id, c.decision["disposition"], flush=True
            ),
        )
        PortingManager().bind_agent(spec, agent, model_files=models, model_root=model_root)
        if (
            AgentAnalyzer()
            .analyze(
                Path(original.source.root),
                operational_requirements=original.requirements,
                include_requirement_analysis=True,
            )
            .source.content_sha256
            != agent.source.content_sha256
        ):
            raise ValueError("CAMPAIGN_SOURCE_CHANGED_DURING_EVALUATION")
        for c in state.cycles:
            save(folder / (c.cycle_id + ".json"), c.model_dump(mode="json"))
        summary = {
            "agent": name,
            "source_sha256": agent.source.content_sha256,
            "target_sha256": content_hash(target.model_dump(mode="json")),
            "dependency_status": assessment.dependency_result["status"],
            "static_harness_readiness": spec.static_readiness.value,
            "real_execution_readiness": assessment.execution_readiness,
            "real_blockers": [b.code for b in assessment.blockers],
            "fixture_resource_bytes": fixture_budget.limits.ram_bytes,
            "actual_resource_proposal": real_budget.limits.model_dump(mode="json")
            if real_budget.limits
            else None,
            "cycles": len(state.cycles),
            "decision_counts": {
                kind: sum(c.decision["disposition"] == kind for c in state.cycles)
                for kind in ["ADOPT_OFFLINE", "REJECT", "HOLD"]
            },
            "scope": "OFFLINE_FIXTURE_NOT_AGENT_EXECUTION",
            "live_executions": 0,
            "optimization_verified": False,
        }
        summaries.append(summary)
    if (
        implementation_hash() != revision
        or hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != script_sha
    ):
        raise ValueError("CAMPAIGN_IMPLEMENTATION_CHANGED")
    save(
        destination / "summary.json",
        {
            "agents": summaries,
            "completed_distinct_cycles": sum(x["cycles"] for x in summaries),
            "live_executions": 0,
        },
    )
    save(
        destination / "evidence-manifest.json",
        {
            "scope": "OFFLINE_ONLY",
            "files": [
                {
                    "path": str(p.relative_to(destination)),
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    "bytes": p.stat().st_size,
                }
                for p in sorted(destination.rglob("*"))
                if p.is_file() and not p.name.endswith(("-wal", "-shm", ".lock"))
            ],
        },
    )
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
