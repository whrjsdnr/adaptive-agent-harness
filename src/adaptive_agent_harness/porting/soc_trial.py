"""Prepare a concrete SOC trial for review; never build, import or execute SOC."""

import argparse
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.analyzer import AgentAnalyzer, TargetProfiler
from adaptive_agent_harness.contracts import AgentProfile, HostProfile, TargetProfile, known
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.data import (
    DataApproval,
    DataField,
    DataFormat,
    DataPipelineSpecification,
    DataRequirement,
    DataSchema,
    DataSource,
    PipelineLimits,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest, DependencyInstallation
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.data import LocalFilePipeline
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting import soc_evaluator
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.soc import prepare_soc
from adaptive_agent_harness.porting.soc_lock import resolved_requirements


def prepare_trial(source: Path, output: Path, host: HostProfile, *, image: str) -> Path:
    """Read/copy the requested synthetic data; leave execution authorization absent."""
    if "@sha256:" not in image or host.hardware.platform.architecture.value != "x86_64":
        raise ValueError("SOC_PINNED_AMD64_IMAGE_REQUIRED")
    prepared_report = prepare_soc(source, output, host)
    output = prepared_report.parent
    agent = AgentProfile.model_validate_json((output / "agent.json").read_bytes())
    target = TargetProfile.model_validate_json((output / "target.json").read_bytes())
    request = ContainerHarnessRequest.model_validate_json((output / "request.json").read_bytes())
    pins = resolved_requirements(Path(agent.source.root))
    inputs = output / "inputs"
    inputs.mkdir(mode=0o700)
    dataset = b'{"scenario":"b"}\n' * 10
    (inputs / "scenario-b.jsonl").write_bytes(dataset)
    (inputs / "scenario-b.jsonl").chmod(0o600)
    schema = DataSchema(fields={"scenario": DataField(type="string")})
    pipeline = DataPipelineSpecification(
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        source=DataSource(
            path="scenario-b.jsonl",
            format=DataFormat.JSONL,
            sha256=hashlib.sha256(dataset).hexdigest(),
            version="synthetic-b10-v1",
        ),
        input_schema=schema,
        argument_index=3,
        version="synthetic-b10-v1",
        limits=PipelineLimits(
            max_source_bytes=4096,
            max_output_bytes=4096,
            max_record_bytes=256,
            max_records=10,
            buffer_records=1,
            buffer_bytes=256,
        ),
    )
    # The user's requested local synthetic data preparation is read-only, not Agent execution.
    approval = DataApproval(
        approval_id=uuid4(),
        approved_by="Phase6A request: owned synthetic data preparation only",
        source_id=pipeline.source.source_id,
        source_sha256=pipeline.source.sha256,
        specification_sha256=content_hash(pipeline.model_dump(mode="json")),
    )
    porting = PortingManager(local_pipeline=LocalFilePipeline(inputs))
    data = porting.prepare_data(pipeline, approval=approval, output_root=output)
    evaluator = Path(soc_evaluator.__file__).read_text(encoding="utf-8")
    evaluator_hash = hashlib.sha256(evaluator.encode()).hexdigest()
    requirement = DataRequirement(
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        pipeline_specification_sha256=data.binding.version.specification_sha256,
        requires_data=known(True, "Harness passes reviewed existing demo scenario selectors"),
        formats=known((DataFormat.JSONL,), "Reviewed selector schema"),
        input_schema=schema,
        order_dependent=known(False, "Ten identical independent synthetic reports"),
    )
    values = request.model_dump(mode="json")
    values.update(
        image=request.image.model_copy(update={"reference": image}).model_dump(mode="json"),
        argv=["python", "-B", "/opt/harness/soc_evaluator.py", pipeline.container_path],
        support_files={"soc_evaluator.py": evaluator_hash},
        # This declares the copied inventory's scope; installation/function remain unverified.
        source_complete=known(
            True,
            "Reviewed full SOC Python runtime inventory, package metadata and dashboard CSS",
            EvidenceKind.DECLARED,
        ).model_dump(mode="json"),
        installation=DependencyInstallation(
            mode="PROJECT",
            python_executable="python",
            resolved_requirements=pins,
        ).model_dump(mode="json"),
        data_requirement=requirement.model_dump(mode="json"),
    )
    trial_request = ContainerHarnessRequest.model_validate(values)
    package = porting.prepare_harness(
        agent,
        host,
        target,
        trial_request,
        output_root=output,
        prepared_data=data,
        support_files={"soc_evaluator.py": evaluator.encode()},
    )
    manifest = ContainerHarnessBuilder().verify(package.directory)
    plan = BaselinePlan(
        input_sha256=data.binding.version.output_sha256,
        evaluator_sha256=evaluator_hash,
        seed=0,
        warmups=1,
        repetitions=3,
        timeout_seconds=120,
        build_timeout_seconds=900,
        log_limit_bytes=65536,
        expected_stdout=soc_evaluator.batch_stdout(),
    )
    current = AgentAnalyzer().analyze(source, agent_id=agent.agent_id)
    if current.source.file_hashes != agent.source.file_hashes:
        raise ValueError("SOC_SOURCE_CHANGED_DURING_TRIAL_PREPARATION")
    report = {
        "contract": "soc-offline-trial-review:v1",
        "status": "AWAITING_USER_APPROVAL",
        "agent_source_sha256": agent.source.content_sha256,
        "source_bundle_sha256": manifest.source_bundle_sha256,
        "specification_sha256": manifest.specification_sha256,
        "manifest_sha256": hashlib.sha256(
            (package.directory / "manifest.json").read_bytes()
        ).hexdigest(),
        "evaluator_sha256": evaluator_hash,
        "input_sha256": data.binding.version.output_sha256,
        "pipeline_version_id": str(data.binding.version.version_id),
        "package": package.directory.name,
        "dependency_versions": list(pins),
        "source_unchanged": True,
        "data_validation": data.binding.validation.model_dump(mode="json"),
        "scope": "Existing SOC demo seed, 10 synthetic b cases; scripted LLM; read-only tools",
        "execution_approval": None,
        "agent_executed": False,
        "image_built": False,
        "candidate_experiments": [],
        "measurements": None,
        "reviewed_unknowns": list(manifest.unknowns),
    }
    for name, value in (
        ("trial-request", trial_request),
        ("trial-plan", plan),
        ("trial-data", data.binding),
    ):
        path = output / f"{name}.json"
        path.write_text(value.model_dump_json(indent=2) + "\n")
        path.chmod(0o600)
    path = output / "trial-review.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    path.chmod(0o600)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(
        prepare_trial(args.source, args.output, TargetProfiler().profile_host(), image=args.image)
    )


if __name__ == "__main__":
    main()
