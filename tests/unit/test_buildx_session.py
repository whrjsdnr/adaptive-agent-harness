"""Model-free, no Docker or network: OCI integrity and native client session boundaries."""

import hashlib
import io
import json
import os
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.build_session import DevBuildSessionScope
from adaptive_agent_harness.porting.local_oci import stage_oci_archive, verify_oci_layout
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildx_session import (
    BUILDX_SHA256,
    BuildxSessionClient,
    local_source_policy,
    verify_buildx_binary,
)


def oci_case(tmp_path, *, changes=None):
    blobs = {}

    def blob(value):
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        blobs["blobs/sha256/" + digest[7:]] = raw
        return dict(digest=digest, size=len(raw))

    layer = blob(b"tiny synthetic layer")
    config = blob(dict(os="linux", architecture="amd64", rootfs=dict(diff_ids=[layer["digest"]])))
    manifest = blob(dict(schemaVersion=2, config=config, layers=[layer]))
    files = {
        "oci-layout": b'{"imageLayoutVersion":"1.0.0"}',
        "index.json": json.dumps(dict(manifests=[manifest])).encode(),
        **blobs,
    }
    if changes:
        changes(files)
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as tar:
        for name, raw in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return archive, manifest["digest"], layer


def test_existing_oci_archive_staging_and_identity(tmp_path):
    archive, digest, layer = oci_case(tmp_path)
    before = archive.read_bytes()
    layout = tmp_path / "oci"
    proof = stage_oci_archive(archive, layout, digest, deadline=time.monotonic() + 2)
    assert proof["manifest_digest"] == digest and proof["layers"] == 1
    assert proof["layer_bytes"] == len(b"tiny synthetic layer")
    assert proof["rootfs_diff_ids"] == [layer["digest"]]
    assert archive.read_bytes() == before
    assert layout.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in layout.rglob("*") if p.is_file())
    with pytest.raises(FileExistsError):
        stage_oci_archive(archive, layout, digest, deadline=time.monotonic() + 2)


@pytest.mark.parametrize(
    "mutation", ["hash", "index", "escape", "duplicate", "symlink", "deadline", "hardlink"]
)
def test_oci_archive_rejects_untrusted_inputs(tmp_path, mutation):
    archive, digest, _ = oci_case(tmp_path)
    if mutation in {"escape", "duplicate", "symlink"}:
        with tarfile.open(archive, "a") as tar:
            info = tarfile.TarInfo("../escape" if mutation == "escape" else "oci-layout")
            if mutation == "symlink":
                info.name, info.type, info.linkname = "unsafe", tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
    elif mutation == "hash":
        data = archive.read_bytes().replace(b"tiny synthetic layer", b"evil synthetic layer")
        archive.write_bytes(data)
    elif mutation == "index":
        digest = "sha256:" + "f" * 64
    elif mutation == "hardlink":
        os.link(archive, tmp_path / "other")
    with pytest.raises((ValueError, TimeoutError)):
        stage_oci_archive(
            archive,
            tmp_path / "oci",
            digest,
            deadline=time.monotonic() + (-1 if mutation == "deadline" else 2),
        )
    assert not (tmp_path / "escape").exists()


def test_oci_live_layout_blob_replacement(tmp_path):
    archive, digest, layer = oci_case(tmp_path)
    root = tmp_path / "layout"
    stage_oci_archive(archive, root, digest, deadline=time.monotonic() + 2)
    (root / "blobs/sha256" / layer["digest"][7:]).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        verify_oci_layout(root, digest, deadline=time.monotonic() + 2)


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "project"
    root = project / "artifacts/session"
    root.mkdir(parents=True, mode=0o700)
    return DevBuildSessionScope(
        project_root=str(project),
        test_root=str(root),
        context_root=str(root / "context"),
        payload_sha256="a" * 64,
        base_image_id="b" * 64,
        bundle_manifest_sha256="c" * 64,
        docker_sha256="d" * 64,
        buildx_path=str(project / "artifacts/tools/buildx"),
        buildx_sha256=BUILDX_SHA256,
        base_oci_root=str(root / "local-base"),
        expires_at=datetime.now(UTC) + timedelta(hours=2),
    )


def test_optional_client_pins_preserve_old_scope_serialization(scope):
    old = scope.model_copy(update=dict(buildx_path=None, buildx_sha256=None, base_oci_root=None))
    assert "buildx_path" not in old.model_dump(mode="json")
    with pytest.raises(ValueError, match="PINS_INCOMPLETE"):
        DevBuildSessionScope.model_validate(
            {**old.model_dump(mode="json"), "buildx_sha256": BUILDX_SHA256}
        )


def test_missing_client_blocks_before_control_query_or_build(scope):
    calls = []
    client = BuildxSessionClient(
        scope, Path(scope.test_root) / "config", command=lambda *a, **kw: calls.append(a)
    )
    with pytest.raises(ValueError, match="UNSAFE_SOURCE"):
        client.preflight()
    assert calls == []
    assert not client.config_root.exists()


def test_wrong_binary_or_scope_pin_rejected(scope):
    path = Path(scope.buildx_path)
    path.parent.mkdir()
    path.write_bytes(b"fake ELF")
    path.chmod(0o700)
    with pytest.raises(ValueError, match="INTEGRITY_OR_MODE"):
        verify_buildx_binary(scope)
    with pytest.raises(ValueError, match="PIN_REQUIRED"):
        verify_buildx_binary(scope.model_copy(update={"buildx_sha256": "f" * 64}))


def test_local_source_policy_deny_first_exact_digest_only():
    policy = local_source_policy("sha256:" + "a" * 64)
    assert policy["rules"][0] == dict(action=1, selector=dict(identifier="*", match_type=0))
    assert len(policy["rules"]) == 4
    assert policy["rules"][-1]["selector"]["identifier"].endswith("a" * 64 + "$")
    assert all("docker-image://" not in rule["selector"]["identifier"] for rule in policy["rules"])
    with pytest.raises(ValueError):
        local_source_policy("latest")


def plan_case(scope):
    run = str(uuid4())
    output = Path(scope.test_root) / run
    output.mkdir()
    return dict(
        run_id=run,
        output_root=str(output),
        base_reference="aah-px4-installed:fixed@sha256:" + scope.base_image_id,
        base_oci_root=scope.base_oci_root,
        buildx_sha256=scope.buildx_sha256,
        image_labels={"org.adaptive-harness.px4.assembly_run": run},
    )


def test_native_build_argv_local_oci_no_pull_or_credentials(scope):
    client = BuildxSessionClient(scope, Path(scope.test_root) / "config")
    plan = plan_case(scope)
    argv, env = client.build_argv(plan, Path(plan["output_root"]))
    assert "--network=none" in argv and "--pull=false" in argv
    assert "--builder" in argv and "default" in argv
    assert any("=oci-layout://" in v for v in argv)
    assert not any(v.startswith(("--secret", "--ssh", "--push", "--cache-from")) for v in argv)
    assert "EXPERIMENTAL_BUILDKIT_SOURCE_POLICY" in env
    assert not any(k in env for k in ("AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY", "SSH_AUTH_SOCK"))
    assert env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    with pytest.raises(FileExistsError):
        client.build_argv(plan, Path(plan["output_root"]))


@pytest.mark.parametrize(
    "field,value",
    [
        ("base_oci_root", "/tmp/other"),
        ("buildx_sha256", "e" * 64),
        ("base_reference", "ubuntu:latest"),
    ],
)
def test_build_arguments_scope_tamper_denied(scope, field, value):
    client = BuildxSessionClient(scope, Path(scope.test_root) / "config")
    plan = plan_case(scope)
    plan[field] = value
    with pytest.raises(ValueError):
        client.build_argv(plan, Path(plan["output_root"]))


@pytest.mark.parametrize(
    "mutation",
    [
        None,
        "wrong_name",
        "wrong_labels",
        "running",
        "missing_exit_time",
        "duplicate",
        "wrong_time",
        "wrong_namespace",
        "wrong_ref",
    ],
)
def test_daemon_terminal_proof_is_owned_and_completed(scope, mutation):
    plan = plan_case(scope)
    name, ref = "aah-" + plan["run_id"], "buildref"
    record = dict(
        Name=name,
        Ref=ref,
        Status="completed",
        StartedAt="2026-10-22T05:11:00+00:00",
        CompletedAt="2026-10-22T05:11:22+00:00",
        Labels=[dict(Name=k, Value=v) for k, v in plan["image_labels"].items()],
    )
    if mutation == "wrong_name":
        record["Name"] = "other-user"
    if mutation == "wrong_labels":
        record["Labels"] = []
    if mutation == "running":
        record["Status"] = "running"
    if mutation == "missing_exit_time":
        record["CompletedAt"] = None
    if mutation == "wrong_time":
        record["StartedAt"] = "2026-10-21T05:11:00+00:00"
    if mutation == "wrong_ref":
        record["Ref"] = "anotherbuild"

    def command(argv, **kw):
        if "ls" in argv:
            assert "--filter" not in argv
            prefix = "foreign/default/" if mutation == "wrong_namespace" else "default/default/"
            raw = json.dumps(dict(name=name, ref=prefix + ref)) + "\n"
            if mutation == "duplicate":
                raw *= 2
        else:
            assert argv[-1] == ref  # inspect requires the bare ID on the selected driver.
            raw = json.dumps(record)
        return dict(returncode=0, stdout=raw.encode(), stderr=b"")

    client = BuildxSessionClient(scope, Path(scope.test_root) / "config", command=command)
    assert bool(client.terminal_history(plan, "2026-10-22T05:10:59+00:00")) == (mutation is None)


def test_audit_tamper_and_missing_events_block_acceptance(tmp_path):
    path = tmp_path / "audit.sqlite"
    append_attempt_audit(path, dict(kind="start"))
    assert verify_attempt_audit(path, 1)["chain_verified"]
    with pytest.raises(ValueError, match="COUNT"):
        verify_attempt_audit(path, 2)
    import sqlite3

    with sqlite3.connect(path) as db:
        db.execute("UPDATE audit SET payload='tampered'")
    with pytest.raises(ValueError, match="CHANGED"):
        verify_attempt_audit(path, 1)


@pytest.mark.parametrize(
    "fault", [None, "session", "observation", "integrity", "cleanup", "audit", "control"]
)
def test_session_executor_qualifies_only_safe_drained_result(scope, tmp_path, monkeypatch, fault):
    from types import SimpleNamespace

    from tests.unit.test_px4_local_runtime_image import local_case

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
    from adaptive_agent_harness.porting import runtime_build_session as module

    # Use the existing runtime qualification fixture; transport and kernel seams are injected.
    _, _, proof, image = local_case.__wrapped__()
    plan = plan_case(scope)
    Path(plan["output_root"]).rmdir()  # execute claims the fresh output exclusively.
    context = Path(scope.context_root)
    context.mkdir()
    (context / "payload").write_text("immutable input")
    inventory = module.runtime_context_inventory(context)
    plan.update(context_sha256=content_hash(inventory), recipe_sha256=proof.recipe_sha256)
    template = proof.model_dump(
        mode="json", exclude={"image_id", "manifest_digest", "schema_version", "created_at"}
    )
    template["context_sha256"] = plan["context_sha256"]
    image["Config"]["Labels"]["org.adaptive-harness.px4.context"] = plan["context_sha256"]
    client = SimpleNamespace(scope=scope, env={}, config_root=tmp_path)
    executor = module.RuntimeBuildSessionExecutor(client, template, (tmp_path,))
    executor.base = dict(verified=True)
    monkeypatch.setattr(
        executor,
        "docker",
        lambda args, **kw: json.dumps([image]).encode() if "inspect" in args else b"",
    )
    job = SimpleNamespace(
        record=dict(Status="completed"),
        error=None,
        process=SimpleNamespace(returncode=0),
        alive=lambda: False,
        terminal=lambda: fault not in {"cleanup", "control"},
    )
    monkeypatch.setattr(module, "BuildxOwnedJob", lambda *a: job)
    monkeypatch.setattr(
        module, "LinuxBuildHostSampler", lambda *a, **kw: SimpleNamespace(sample=lambda: None)
    )
    observation = dict(
        verified=fault != "observation",
        first_failure="HOST_MEMORY_LOW" if fault == "observation" else None,
        observer_stopped=True,
        audit=dict(drained=True, committed=0),
    )
    monitor = SimpleNamespace(
        start=lambda: None, check=lambda: None, finish=lambda deadline: observation
    )
    monkeypatch.setattr(module, "BuildObservation", lambda *a, **kw: monitor)

    def observed(*a, **kw):
        if fault == "session":
            job.record = dict(Status="failed", Error=dict(Message="no active sessions"))
        if fault == "control":
            job.record = None
            job.error = "ValueError:BUILDX_CONTROL_FAILED:unsupported filter"
        return dict(
            status="FAILED" if fault in {"session", "control"} else "COMPLETED",
            cleanup_verified=True,
            first_failure="ENGINE_BUILD_FAILED" if fault == "session" else None,
        )

    monkeypatch.setattr(module, "observe_owned_build", observed)

    class Saved:
        def __init__(self, argv, **kw):
            self.pid = 2147483647
            Path(argv[argv.index("--output") + 1]).write_bytes(b"synthetic OCI export")

        def poll(self):
            return 0

        def wait(self):
            return 0

    monkeypatch.setattr(module.subprocess, "Popen", Saved)

    def verify(*a, **kw):
        if fault == "integrity":
            raise ValueError("PX4_OCI_BLOB_HASH_MISMATCH")
        return dict(files_verified=True)

    monkeypatch.setattr(module, "verify_runtime_image_archive", verify)
    if fault == "audit":
        monkeypatch.setattr(
            module,
            "verify_attempt_audit",
            lambda *a: (_ for _ in ()).throw(ValueError("AUDIT_FAIL")),
        )
    approval = IntegrationApproval(
        action=IntegrationAction.BUILD,
        subject_sha256=content_hash(plan),
        status="APPROVED",
        review_sha256="f" * 64,
        approved_by="MOCK_SESSION_TEST",
        expires_at=scope.expires_at,
    )
    completion, receipt = executor.execute(plan, approval, time.monotonic() + 900)
    data = json.loads(receipt.read_bytes())
    assert (completion.status == "SUCCESS") == (fault is None)
    assert (data["status"] == "RUNTIME_OCI_IMAGE_VERIFIED") == (fault is None)
    if fault == "session":
        assert completion.failure_code == "BUILDKIT_SESSION_UNAVAILABLE"
    if fault in {"cleanup", "observation"}:
        assert not completion.safety_verified or not completion.cleanup_verified
    if fault == "control":
        assert "BUILD_TERMINATION_EVIDENCE_FAILED" in data["first_failure"]["reason"]
    if fault == "integrity":
        assert not completion.integrity_verified


@pytest.mark.parametrize(
    "driver,endpoint,valid",
    [
        ("docker", "default", True),
        ("docker-container", "default", False),
        ("remote", "tcp://elsewhere", False),
        ("docker", "ssh://remote", False),
    ],
)
def test_preflight_never_bootstraps_or_accepts_remote_builder(
    scope, monkeypatch, driver, endpoint, valid
):
    from adaptive_agent_harness.runtime import buildx_session as module

    monkeypatch.setattr(module, "verify_buildx_binary", lambda _: Path(scope.buildx_path))
    calls = []

    def command(argv, **kw):
        calls.append(argv)
        raw = (
            b"github.com/docker/buildx v0.30.1"
            if "version" in argv
            else f"Driver: {driver}\nEndpoint: {endpoint}\nStatus: running\nBuildKit version: v0.26.2\n".encode()
        )
        return dict(returncode=0, stdout=raw, stderr=b"")

    client = BuildxSessionClient(scope, Path(scope.test_root) / "config", command=command)
    if valid:
        assert client.preflight()["driver"] == "docker"
    else:
        with pytest.raises(ValueError, match="LOCAL_DOCKER_DRIVER"):
            client.preflight()
    assert all("--bootstrap" not in args and "create" not in args for args in calls)


def test_audit_writer_closes_each_connection(tmp_path):
    # Repeated sample persistence must not retain a SQLite connection per sample.
    import gc
    import sqlite3

    gc.collect()
    before = sum(isinstance(obj, sqlite3.Connection) for obj in gc.get_objects())
    for i in range(40):
        append_attempt_audit(tmp_path / "audit.sqlite", dict(sequence=i))
    after = sum(isinstance(obj, sqlite3.Connection) for obj in gc.get_objects())
    assert after <= before
    assert verify_attempt_audit(tmp_path / "audit.sqlite", 40)["chain_verified"]
