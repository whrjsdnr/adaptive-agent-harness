"""No Docker/model/simulator execution: local image trust and inherited Core gates."""

import copy
import gzip
import hashlib
import io
import json
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4 import (
    MESSAGE_TYPES,
    PX4LocalRuntimeImage,
    PX4TelemetryProfile,
    PX4TelemetryState,
    PX4TopicBinding,
    px4_runtime_policy_hash,
)
from adaptive_agent_harness.porting.px4_runtime_finalization import finalized_runtime_environment
from adaptive_agent_harness.porting.px4_runtime_image import (
    approved_runtime_build_request,
    runtime_context_inventory,
    runtime_image_labels,
    verify_local_runtime_image,
    verify_runtime_image_archive,
)


@pytest.fixture
def local_case():
    raw = dict(
        image_reference="docker.io/px4io/px4-sitl-gazebo-ros2@sha256:" + "1" * 64,
        firmware_revision="a" * 40,
        messages_revision="b" * 40,
        message_evidence="IMAGE_DEFINITIONS_VERIFIED",
        topics=[
            PX4TopicBinding(
                key=k,
                message_version=0 if k == "vehicle_attitude" else 1,
                definition_sha256="c" * 64,
                firmware_definition_sha256="c" * 64,
            )
            for k in MESSAGE_TYPES
        ],
    )
    original = PX4TelemetryProfile(**raw)
    proof = PX4LocalRuntimeImage(
        image_id="sha256:" + "2" * 64,
        manifest_digest="sha256:" + "3" * 64,
        base_image_id="sha256:" + "4" * 64,
        upstream_base_digest="sha256:" + "5" * 64,
        base_rootfs_diff_ids=("sha256:" + "6" * 64,),
        bundle_manifest_sha256="7" * 64,
        context_sha256="8" * 64,
        recipe_sha256="9" * 64,
        runtime_policy_sha256=px4_runtime_policy_hash(original),
        environment_sha256=content_hash(finalized_runtime_environment()),
        firmware_revision=original.firmware_revision,
        messages_revision=original.messages_revision,
        definition_sha256={k: "c" * 64 for k in MESSAGE_TYPES},
        type_hashes={n: "RIHS01_" + "d" * 64 for n in MESSAGE_TYPES.values()},
        gazebo_sim_package_version="8.10.0-1~noble",
    )
    profile = PX4TelemetryProfile(
        **{**raw, "image_reference": proof.reference, "local_runtime": proof}
    )
    image = {
        "Id": proof.image_id,
        "Descriptor": {"digest": proof.manifest_digest},
        "RepoDigests": [proof.reference],
        "Os": "linux",
        "Architecture": "amd64",
        "RootFS": {"Layers": [*proof.base_rootfs_diff_ids, "sha256:" + "e" * 64]},
        "Config": {
            "User": "65532:65532",
            "WorkingDir": "/work",
            "Entrypoint": [],
            "Cmd": [],
            "Volumes": None,
            "OnBuild": None,
            "Labels": {
                **runtime_image_labels(proof),
                "org.adaptive-harness.install.base": proof.upstream_base_digest,
            },
            "Env": [k + "=" + v for k, v in finalized_runtime_environment().items()],
        },
    }
    return original, profile, proof, image


def test_official_profile_serialization_preserved_and_local_requires_proof(local_case):
    original, profile, proof, image = local_case
    assert "local_runtime" not in original.model_dump(mode="json")
    assert profile.local_runtime == proof and not proof.execution_authority
    raw = profile.model_dump(mode="json")
    raw.pop("local_runtime")
    with pytest.raises(ValueError, match="QUALIFICATION_REQUIRED"):
        PX4TelemetryProfile.model_validate(raw)
    verify_local_runtime_image(image, proof)


@pytest.mark.parametrize(
    "field,value",
    [
        ("firmware_revision", "f" * 40),
        ("messages_revision", "f" * 40),
        ("cpu_affinity", [2, 3]),
        ("message_evidence", "EXPECTED_FROM_FIRMWARE"),
        ("image_reference", "aah-px4-runtime@sha256:" + "f" * 64),
    ],
)
def test_profile_provenance_or_budget_tamper_blocks(local_case, field, value):
    _, p, _, _ = local_case
    raw = p.model_dump(mode="json")
    raw[field] = value
    with pytest.raises(ValueError, match="BINDING"):
        PX4TelemetryProfile.model_validate(raw)


@pytest.mark.parametrize(
    "case", ["id", "descriptor", "no_digest", "layers", "user", "volume", "env", "label", "arch"]
)
def test_actual_metadata_must_match_not_just_a_model_assertion(local_case, case):
    _, _, proof, original = local_case
    image = copy.deepcopy(original)
    if case == "id":
        image["Id"] = proof.base_image_id
    if case == "descriptor":
        image["Descriptor"]["digest"] = proof.base_image_id
    if case == "no_digest":
        image["RepoDigests"] = []
    if case == "layers":
        image["RootFS"]["Layers"][0] = "sha256:" + "f" * 64
    if case == "user":
        image["Config"]["User"] = "0:0"
    if case == "volume":
        image["Config"]["Volumes"] = {"/work": {}}
    if case == "env":
        image["Config"]["Env"] = []
    if case == "label":
        image["Config"]["Labels"] = {}
    if case == "arch":
        image["Architecture"] = "arm64"
    with pytest.raises(ValueError, match="PROVENANCE"):
        verify_local_runtime_image(image, proof)


def test_managed_default_does_not_admit_bare_local_id(local_case, container_inputs, tmp_path):
    from adaptive_agent_harness.analyzer import AgentAnalyzer
    from adaptive_agent_harness.harness import ContainerHarnessBuilder
    from adaptive_agent_harness.porting.manager import PortingManager
    from adaptive_agent_harness.runtime.docker import CommandResult, RuntimeFailure
    from adaptive_agent_harness.runtime.managed import ManagedDockerCLI

    _, profile, proof, image = local_case
    old, target, host, _, _ = container_inputs
    fixture = Path(__file__).absolute().parents[1] / "fixtures/px4_telemetry_agent"
    agent = AgentAnalyzer().analyze(fixture, operational_requirements=old.requirements)
    spec, support = PortingManager().plan_px4_telemetry_harness(
        agent, host, target, profile, fixture
    )
    package = ContainerHarnessBuilder().build(
        spec, agent, target, host, output_root=tmp_path, support_files=support
    )
    image = copy.deepcopy(image)
    image["RepoDigests"] = []
    adapter = object.__new__(ManagedDockerCLI)
    adapter.approval = SimpleNamespace(
        require_current=lambda: None,
        allow_preinstalled=False,
        allow_prepared_data=False,
        base_image_id=proof.image_id,
        execution=SimpleNamespace(
            specification_sha256=hashlib.sha256(
                (package.directory / "harness.yaml").read_bytes()
            ).hexdigest()
        ),
    )
    adapter.command = lambda *a, **k: CommandResult(json.dumps([image]).encode(), b"")
    with pytest.raises(RuntimeFailure, match="Local immutable base image differs"):
        adapter.build(package.directory, "unused", spec, 60, False)


def test_build_request_needs_fresh_exact_approval_and_preserves_links(tmp_path):
    root = tmp_path / "context"
    root.mkdir()
    (root / "Dockerfile.runtime").write_text("FROM aah-px4-installed@sha256:" + "1" * 64 + "\n")
    (root / "px4").write_bytes(b"fixture")
    (root / "link").symlink_to("px4")
    inventory = runtime_context_inventory(root)
    plan = {
        "kind": "PX4_RUNTIME_COPY_ONLY",
        "base_reference": "aah-px4-installed@sha256:" + "1" * 64,
        "run_id": str(uuid4()),
        "context_sha256": content_hash(inventory),
        "recipe_sha256": hashlib.sha256((root / "Dockerfile.runtime").read_bytes()).hexdigest(),
        "image_labels": {"org.adaptive-harness.runtime": "unit-only"},
    }
    grant = IntegrationApproval(
        action=IntegrationAction.BUILD,
        subject_sha256=content_hash(plan),
        approved_by="unit-only",
        status="REQUESTED",
        review_sha256="a" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    with pytest.raises(ValueError):
        approved_runtime_build_request(root, inventory, plan, grant)
    grant = grant.model_copy(update={"status": "APPROVED"})
    route, body = approved_runtime_build_request(root, inventory, plan, grant)
    assert parse_qs(route.split("?", 1)[1])["networkmode"] == ["none"]
    with tarfile.open(fileobj=io.BytesIO(body)) as archive:
        assert archive.getmember("link").issym() and archive.getmember("link").linkname == "px4"
    (root / "px4").write_bytes(b"changed")
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        approved_runtime_build_request(root, inventory, plan, grant)


def test_local_core_builder_sqlite_and_readonly_adapter(container_inputs, local_case, tmp_path):

    from adaptive_agent_harness.analyzer import AgentAnalyzer
    from adaptive_agent_harness.harness import ContainerHarnessBuilder
    from adaptive_agent_harness.porting.manager import PortingManager
    from adaptive_agent_harness.porting.px4 import (
        MockPX4TelemetryAdapter,
        checkpoint_telemetry,
        telemetry_progress,
    )
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    _, profile, _, _ = local_case
    old, target, host, _, _ = container_inputs
    fixture = Path(__file__).absolute().parents[1] / "fixtures/px4_telemetry_agent"
    agent = AgentAnalyzer().analyze(fixture, operational_requirements=old.requirements)
    spec, support = PortingManager().plan_px4_telemetry_harness(
        agent, host, target, profile, fixture
    )
    assert (
        spec.compatibility.verdict.value == "FIT" and spec.network.effective_network_mode == "none"
    )
    package = ContainerHarnessBuilder().build(
        spec, agent, target, host, output_root=tmp_path, support_files=support
    )
    ContainerHarnessBuilder().verify(package.directory)
    events = [
        dict(
            topic=t.topic,
            ros_type=t.ros_type,
            receive_id=n + 1,
            timestamp_us=100,
            received_monotonic_ns=100_000_000,
            payload_sha256="a" * 64,
            state_sha256="b" * 64,
            valid=True,
        )
        for n, t in enumerate(profile.topics)
    ]
    raw = json.dumps(
        dict(
            workload_id=str(profile.workload_id),
            profile_sha256=content_hash(profile.model_dump(mode="json")),
            evidence="SIMULATED",
            start_ns=0,
            finish_ns=1_000_000_000,
            events=events,
        )
    ).encode()
    adapter = MockPX4TelemetryAdapter(profile, lambda: raw)
    assert adapter.connect().status == "OK" and adapter.observe().status == "OK"
    assert adapter.send_action({"arm": True}).status == "UNSUPPORTED"
    with SQLiteHarnessStateStore(tmp_path / "state.sqlite") as store:
        store.save(
            PX4TelemetryState(profile=profile, source_sha256=agent.source.content_sha256),
            operation="CHECKPOINT",
        )
        assert checkpoint_telemetry(store, raw).status == "MOCK_VALIDATED"
        with pytest.raises(ValueError, match="ALREADY_USED"):
            checkpoint_telemetry(store, raw)
    assert telemetry_progress(tmp_path / "state.sqlite")["recorded_stage"] == "COMPLETED"


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "content",
        "extra",
        "whiteout",
        "hardlink",
        "diffid",
        "blob",
        "timeout",
        "work_owner",
        "work_mode",
        "work_file",
        "work_extra",
    ],
)
@pytest.mark.parametrize(
    "media",
    [
        "application/vnd.oci.image.layer.v1.tar",
        "application/vnd.oci.image.layer.v1.tar+gzip",
        "application/vnd.docker.image.rootfs.diff.tar.gzip",
        "application/vnd.oci.image.layer.v1.tar+unsupported",
    ],
)
def test_oci_archive_hash_modes_and_links_without_extracting(local_case, tmp_path, fault, media):
    _, _, proof, _ = local_case

    def layer(name, data, mode=0o444, link=None):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as archive:
            m = tarfile.TarInfo(name)
            m.mode = mode
            if fault == "hardlink" and name.startswith("opt/"):
                m.type = tarfile.LNKTYPE
                m.linkname = "etc/base"
                archive.addfile(m)
            elif link:
                m.type = tarfile.SYMTYPE
                m.linkname = link
                archive.addfile(m)
            else:
                m.size = len(data)
                archive.addfile(m, io.BytesIO(data))
            if name.startswith("opt/"):
                work = tarfile.TarInfo("work")
                work.type = tarfile.DIRTYPE
                work.uid = work.gid = 65532
                work.mode = 0o755
                if fault == "work_owner":
                    work.uid = 0
                elif fault == "work_mode":
                    work.mode = 0o777
                elif fault == "work_file":
                    work.type = tarfile.REGTYPE
                archive.addfile(work)
                if fault == "work_extra":
                    archive.addfile(tarfile.TarInfo("work/unreviewed"))
        return buf.getvalue()

    base = layer("etc/base", b"base")
    name = "opt/aah-runtime/bin/px4"
    if fault == "extra":
        name = "opt/aah-runtime/bin/unapproved"
    if fault == "whiteout":
        name = "opt/aah-runtime/bin/.wh.px4"
    copied = layer(name, b"BAD" if fault == "content" else b"px4", 0o555)

    def digest(raw):
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    cfg = json.dumps(
        {
            "rootfs": {
                "diff_ids": [
                    digest(base),
                    "sha256:" + "0" * 64 if fault == "diffid" else digest(copied),
                ]
            }
        }
    ).encode()
    encoded = [
        gzip.compress(x) if media.endswith(("+gzip", ".gzip")) else x for x in [base, copied]
    ]
    manifest = json.dumps(
        {
            "config": {"digest": digest(cfg)},
            "layers": [{"digest": digest(x), "mediaType": media} for x in encoded],
        }
    ).encode()
    proof = proof.model_copy(
        update={"manifest_digest": digest(manifest), "base_rootfs_diff_ids": (digest(base),)}
    )
    output = tmp_path / "image.tar"
    with tarfile.open(output, "w") as tar:
        for raw in [*encoded, cfg, manifest]:
            m = tarfile.TarInfo("blobs/sha256/" + digest(raw)[7:])
            m.size = len(raw)
            tar.addfile(
                m,
                io.BytesIO(raw if not (fault == "blob" and raw == encoded[1]) else b"X" * len(raw)),
            )
    inv = {
        "runtime/bin/px4": {
            "kind": "regular",
            "bytes": 3,
            "sha256": hashlib.sha256(b"px4").hexdigest(),
            "mode": 0o555,
        }
    }
    if fault or media.endswith("+unsupported"):
        with pytest.raises((ValueError, TimeoutError)):
            verify_runtime_image_archive(
                output, proof, inv, deadline=time.monotonic() + (-1 if fault == "timeout" else 10)
            )
        return
    assert (
        verify_runtime_image_archive(output, proof, inv, deadline=time.monotonic() + 10)[
            "verified_copied_files_and_links"
        ]
        == 1
    )
    inv["runtime/bin/px4"]["mode"] = 0o444
    with pytest.raises(ValueError, match="CONTENT_OR_MODE"):
        verify_runtime_image_archive(output, proof, inv, deadline=time.monotonic() + 10)
