"""Offline three-Agent acceptance through the same Manager; no Agent imports or Live."""

import argparse
import hashlib
import json
import zipfile
from email.parser import BytesParser
from pathlib import Path

from packaging.tags import sys_tags

from adaptive_agent_harness.analyzer.agent import AgentAnalyzer
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.environment import CompatibilityTarget, DistributionMetadata
from adaptive_agent_harness.contracts.harness import (
    BaseImage,
    ContainerHarnessRequest,
    ContainerPlatform,
    DependencyInstallation,
    SecuritySettings,
)
from adaptive_agent_harness.contracts.profiles import (
    HostProfile,
    OperationalRequirements,
    ResourceLimits,
    TargetProfile,
)
from adaptive_agent_harness.porting.dependencies import read_distribution_metadata
from adaptive_agent_harness.porting.manager import PortingManager

PRIOR = Path("artifacts/phase20e-runtime-closure-20261103")


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(root, name, value):
    with (root / name).open("x") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def verify_prior():
    manifest = json.loads((PRIOR / "evidence-manifest.json").read_bytes())
    for name, row in manifest["files"].items():
        if sha(PRIOR / name) != row["sha256"]:
            raise ValueError("GENERALIZED_PRIOR_EVIDENCE_CHANGED")
    return len(manifest["files"])


def mog2_metadata():
    """Reuse pinned installed-snapshot and Wheel metadata as STATIC evidence only."""
    root = Path("artifacts/phase16-k-final-dependency-binding-20261028")
    previous = json.loads((root / "vision-static-dependency-lock.json").read_bytes())
    items, evidence = [], []
    for row in previous["packages"]:
        path = Path(row.get("binding_path", row.get("artifact_path")))
        if sha(path) != row["artifact_sha256"]:
            raise ValueError("MOG2_OLD_BINDING_CHANGED")
        if path.suffix == ".whl":
            with zipfile.ZipFile(path) as archive:
                name = next(
                    n
                    for n in archive.namelist()
                    if n.endswith(".dist-info/METADATA") and n.count("/") == 1
                )
                body = archive.read(name)
            if hashlib.sha256(body).hexdigest() != row["metadata_sha256"]:
                raise ValueError("MOG2_ORIGINAL_METADATA_CHANGED")
            msg = BytesParser().parsebytes(body)
            item = DistributionMetadata(
                name=msg["Name"],
                version=msg["Version"],
                requires_python=msg.get("Requires-Python"),
                requirements=tuple(msg.get_all("Requires-Dist", [])),
                provides_extras=tuple(msg.get_all("Provides-Extra", [])),
                sha256=row["metadata_sha256"],
                reference=str(path),
                origin="WHEEL",
            )
        else:
            binding = json.loads(path.read_bytes())
            # Dpkg-only bindings may not contain original upstream metadata. Keep
            # those distinct rather than manufacture Requires-Dist from Depends.
            if "requirements" not in binding:
                original = next(
                    (
                        x
                        for x in json.loads(
                            Path(
                                "artifacts/phase16-k-dependency-closure-20261028/static-closure-candidates-r2.json"
                            ).read_bytes()
                        )["metadata"]
                        if x["name"] == row["name"]
                    ),
                    None,
                )
                if original is None:
                    continue
                p = Path(original["path"])
                if sha(p) != original["sha256"]:
                    raise ValueError("MOG2_CACHE_METADATA_CHANGED")
                item = read_distribution_metadata(p.parent, p.name)
            else:
                item = DistributionMetadata(
                    name=row["name"],
                    version=row["version"],
                    requires_python=binding.get("requires_python"),
                    requirements=tuple(binding["requirements"]),
                    provides_extras=tuple(binding.get("provides_extras", [])),
                    sha256=row["metadata_sha256"],
                    reference=str(path),
                    origin="BOUND_RUNTIME",
                    artifact_binding_sha256=row["artifact_sha256"],
                )
        items.append(item)
        evidence.append(
            {
                "path": str(path),
                "sha256": row["artifact_sha256"],
                "source_kind": row.get("source_kind", "PINNED_WHEEL"),
                "runtime_reuse_authorized": False,
            }
        )
    return tuple(items), evidence


def prepare(root):
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    root = root.absolute()
    if not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("GENERALIZED_OUTPUT_ROOT")
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    verified = verify_prior()
    prior_host = json.loads(
        Path(
            "artifacts/phase20c-real-runtime-20261102/manifests/current-host-target.json"
        ).read_bytes()
    )
    host = HostProfile.model_validate(prior_host["host"])
    target = TargetProfile.model_validate_json(
        (PRIOR / "manifests/harness-target.CANDIDATE.json").read_bytes()
    )
    context = CompatibilityTarget(
        python_version="3.12.3",
        sys_platform="linux",
        architecture="x86_64",
        compatible_tags=tuple(str(t) for t in sys_tags()),
    )
    reports = json.loads((PRIOR / "manifests/wheel-closure/wheel-revalidation.json").read_bytes())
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
        for r in reports
    )
    historical, historical_refs = mog2_metadata()
    save(root, "mog2-prior-provenance.json", historical_refs)
    registration = json.loads(
        Path(
            "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
        ).read_bytes()
    )
    cases = (
        (
            "real_drone",
            Path("AI_DRONE_TEAM_HANDOFF_V2/01_SOURCE/project"),
            drone_metadata,
            reports,
            None,
        ),
        ("existing_mog2", Path(registration["source_root"]), historical, (), None),
        (
            "lightweight_python",
            Path("tests/fixtures/personal_harness_agent"),
            (),
            (),
            OperationalRequirements(
                python_specifier=known(">=3.12,<3.13", "repository-owned fixture contract"),
                os=known("Linux", "fixture contract"),
                architecture=known("x86_64", "fixture contract"),
                min_cpu_cores=known(1, "fixture contract"),
                min_ram_bytes=known(64 * 1024**2, "fixture contract"),
                gpu_required=known(False, "fixture contract"),
                cuda_required=known(False, "fixture contract"),
            ),
        ),
    )
    manager = PortingManager()
    results = {}
    proposal = json.loads((PRIOR / "manifests/runtime-environment-proposal.json").read_bytes())
    # A proposed environment is data, never an applied mount or granted scope.
    environment = {k: v for k, v in proposal.items() if k != "fingerprint"}
    for name, source, metadata, artifacts, requirements in cases:
        agent = AgentAnalyzer().analyze(
            source, operational_requirements=requirements, include_requirement_analysis=True
        )
        lock = "".join(
            "[[package]]\nname="
            + json.dumps(m.name)
            + "\nversion="
            + json.dumps(m.version)
            + "\n\n"
            for m in metadata
        ).encode()
        evidence = {
            "agent_source_sha256": agent.source.content_sha256,
            "target_sha256": content_hash(target.model_dump(mode="json")),
        }
        if name == "real_drone":
            providers = json.loads((PRIOR / "manifests/native-provider-summary.json").read_bytes())
            raw_native = json.loads(
                (PRIOR / "manifests/wheel-closure/native-readelf-corrected.json").read_bytes()
            )
            raw_base = json.loads((PRIOR / "manifests/base-native-readelf.json").read_bytes())
            prefix = "/opt/aah/venv/lib/python3.12/site-packages/"

            def native_row(row, base=False, prefix=prefix):
                return {
                    "path": "/" + row["path"] if base else prefix + row["path"],
                    "sha256": row["sha256"],
                    "machine": 62
                    if row.get("machine") == "Advanced Micro Devices X86-64"
                    else None,
                    "needed": row["needed"],
                    "soname": row["soname"],
                    "version_requirements": row["version_requirements"],
                    "version_definitions": row["version_definitions"],
                }

            native_inputs = [native_row(row) for row in raw_native]
            provider_inputs = [native_row(row, True) for row in raw_base.values()]
            selected = json.loads(
                (PRIOR / "manifests/minimal-headless-native-plan.json").read_bytes()
            )["selected_native_files"]
            evidence.update(
                native_consumers=native_inputs,
                native_providers=provider_inputs,
                native_roots=[prefix + path for path in selected],
            )
            evidence.update(
                environment=environment,
                environment_sha256=content_hash(environment),
                native_missing_sonames=providers["missing_sonames"],
                rpath_pending=True,
                configuration_origin="MANUAL_CONFIGURATION",
            )
        request = ContainerHarnessRequest(
            image=BaseImage(
                reference=proposal["base_config_digest"],
                platforms=(ContainerPlatform.LINUX_AMD64,),
                python_version=known(
                    "3.12.3", "pinned Base dpkg evidence, no interpreter execution"
                ),
            ),
            argv=tuple(proposal["entrypoint"])
            if name == "real_drone"
            else ("python", "/opt/agent/src/main.py")
            if name == "existing_mog2"
            else ("python", "/opt/agent/app.py"),
            working_directory=known(
                "/opt/drone/project" if name == "real_drone" else "/opt/agent",
                "manual candidate; not applied",
            ),
            source_files=agent.source.file_hashes,
            source_complete=known(
                name == "lightweight_python",
                "only single-file fixture has a complete reviewed source set",
            ),
            network_required=known(False, "OFFLINE candidate only"),
            resource_limits=ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3),
            installation=DependencyInstallation(
                mode="NONE" if name == "lightweight_python" else "UNRESOLVED"
            ),
            security=SecuritySettings(user_id=1000, group_id=1000, pids_limit=128),
        )
        assessment = manager.assess_agent_adaptation(
            agent,
            target,
            context=context,
            metadata=metadata,
            locks=(lock,) if metadata else (),
            artifact_reports=tuple(artifacts),
            runtime_evidence=evidence,
            host=host,
            request=request,
        )
        save(root, name + "-assessment.json", assessment.model_dump(mode="json"))
        save(root, name + "-agent.json", agent.model_dump(mode="json"))
        results[name] = {
            "source_sha256": agent.source.content_sha256,
            "analysis": "STATIC_ANALYZED",
            "dependency_status": assessment.dependency_result["status"],
            "selected_packages": len(assessment.dependency_result["selected_versions"]),
            "compatibility": assessment.compatibility["report"]["verdict"],
            "harness_readiness": assessment.harness_specification.get("static_readiness")
            if assessment.harness_specification
            else "BLOCKED",
            "blocker_codes": [b.code for b in assessment.blockers],
            "execution_readiness": assessment.execution_readiness,
            "runtime_verified": assessment.runtime_verified,
            "automation": "AAH_AUTOMATED_BACKEND_PROCESSING; candidate request/evidence selection is MANUAL_CONFIGURATION",
        }
    save(root, "three-agent-matrix.json", results)
    save(
        root,
        "prior-evidence-recheck.json",
        {
            "files_verified": verified,
            "original_wheels_regenerated": 0,
            "downloads": 0,
            "Agent_imports": 0,
        },
    )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output)))
