"""Inert temporary Wheels only; never installs or imports supplied Agent packages."""

import base64
import hashlib
import io
import json
import os
import stat
import zipfile
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.vision_packaging import (
    inspect_wheel_runtime_payload,
    materialize_wheel_runtime_payload,
    plan_wheel_runtime_payload,
    verify_wheel_runtime_payload,
    wheel_runtime_payload_subject,
)
from adaptive_agent_harness.porting.vision_results import collect_integration_snapshot


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def bundle(tmp_path):
    bodies = {
        "demo/__init__.py": b"VALUE=42\n",
        "demo/tests/test_demo.py": b"assert True\n",
        "demo-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n",
        "demo-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
        "demo-1.0.dist-info/licenses/LICENSE": b"Example license\n",
    }
    record = "".join(
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b'=').decode()},{len(b)}\n"
        for n, b in bodies.items()
    )
    bodies["demo-1.0.dist-info/RECORD"] = (record + "demo-1.0.dist-info/RECORD,,\n").encode()
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for n, b in bodies.items():
            info = zipfile.ZipInfo(n)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, b)
    wheel = tmp_path / "demo-1.0-py3-none-any.whl"
    wheel.write_bytes(raw.getvalue())
    artifact = dict(
        name="demo",
        version="1.0",
        filename=wheel.name,
        sha256=sha(raw.getvalue()),
        size_bytes=len(raw.getvalue()),
        origin="LOCK",
    )
    sources = [dict(artifact=artifact, path=str(wheel))]
    members = [
        dict(package="demo", path=n, sha256=sha(b), bytes=len(b), mode=stat.S_IFREG | 0o644)
        for n, b in bodies.items()
    ]
    exclusions = [dict(package="demo", path="demo/tests/test_demo.py", reason="TESTS")]
    plan = plan_wheel_runtime_payload(sources, members, exclusions, environment_sha256="a" * 64)
    os.chmod(tmp_path, 0o700)
    return tmp_path / "payload", plan, sources, members, exclusions


def test_materialize_and_independent_disk_verification(bundle):
    output, plan, *_ = bundle
    observations = []
    receipt = materialize_wheel_runtime_payload(
        output,
        plan,
        authorize=lambda d: d == wheel_runtime_payload_subject(plan, output),
        observe=lambda *args: observations.append(args),
    )
    assert not (output / "demo/tests/test_demo.py").exists()
    assert (output / "demo-1.0.dist-info/licenses/LICENSE").read_bytes() == b"Example license\n"
    assert receipt["source_members_verified"] == 6
    verified = verify_wheel_runtime_payload(output, plan, receipt, observe=lambda *_: None)
    assert verified == dict(files_verified=5, integrity_verified=True, runtime_verified=False)
    assert observations and receipt["execution_authority"] is False
    with pytest.raises(FileExistsError):
        materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: True, observe=lambda *_: None
        )
    assert not (output / "demo/__pycache__").exists()


def test_no_authority_no_output(bundle):
    output, plan, *_ = bundle
    with pytest.raises(ValueError, match="AUTHORIZATION"):
        materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: False, observe=lambda *_: None
        )
    assert not output.exists()


def test_read_only_preflight_verifies_excluded_members_without_placement(bundle):
    output, plan, sources, *_ = bundle
    wheel = Path(sources[0]["path"])
    before = (wheel.stat(), sha(wheel.read_bytes()))
    calls = []
    result = inspect_wheel_runtime_payload(plan, observe=lambda *args: calls.append(args))
    assert result["source_members_verified"] == 6
    assert result["source_integrity_verified"]
    assert result["payload_unique_files"] == 5
    assert not result["materialized"] and not result["execution_authority"]
    assert not result["runtime_verified"] and not result["exceptions_active"]
    assert result["content_blockers"] == []
    assert not output.exists() and calls
    assert before[1] == sha(wheel.read_bytes())
    assert before[0].st_mtime_ns == wheel.stat().st_mtime_ns


def test_read_only_preflight_never_approves_content_blockers(bundle, monkeypatch):
    from adaptive_agent_harness.porting import vision_packaging as packaging

    output, plan, *_ = bundle
    original = packaging.authorize_packaging_content

    def block(path, *args, **kwargs):
        if path == "demo/__init__.py":
            raise ValueError("SYNTHETIC_DEFAULT_POLICY_REJECTION")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(packaging, "authorize_packaging_content", block)
    result = inspect_wheel_runtime_payload(plan, observe=lambda *_: None)
    assert result["source_members_verified"] == 6
    assert not result["content_policy_clear"] and not result["exceptions_active"]
    assert result["content_blockers"][0]["status"] == "BLOCKED_APPROVAL_REQUIRED"
    assert result["content_blockers"][0]["path"] == "demo/__init__.py"
    assert not output.exists()


def test_planning_observation_is_hash_neutral_and_protection_prevents_placement(bundle):
    output, plan, sources, members, exclusions = bundle
    observations = []
    rebuilt = plan_wheel_runtime_payload(
        list(plan["sources"].values()),
        members,
        exclusions,
        environment_sha256="a" * 64,
        observe=lambda *args: observations.append(args),
    )
    assert rebuilt == plan and observations

    def stop(kind, _):
        if kind == "PAYLOAD_PLAN_STRUCTURE_START":
            raise ValueError("SYNTHETIC_OBSERVATION_PROTECTION")

    with pytest.raises(ValueError, match="OBSERVATION_PROTECTION"):
        materialize_wheel_runtime_payload(output, plan, authorize=lambda _: True, observe=stop)
    assert not output.exists()


@pytest.mark.parametrize("fault", ["excluded_record", "zip_mode", "duplicate_entry"])
def test_preflight_archive_defects_abort_without_output(bundle, fault):
    output, _, sources, _, exclusions = bundle
    wheel = Path(sources[0]["path"])
    with zipfile.ZipFile(wheel) as archive:
        bodies = {i.filename: archive.read(i) for i in archive.infolist()}
    if fault == "excluded_record":
        bodies["demo/tests/test_demo.py"] = b"changed excluded bytes\n"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, body in bodies.items():
            info = zipfile.ZipInfo(name)
            mode = 0o600 if fault == "zip_mode" and name == "demo/__init__.py" else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, body)
        if fault == "duplicate_entry":
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr("demo/__init__.py", bodies["demo/__init__.py"])
    sources[0]["artifact"].update(sha256=sha(wheel.read_bytes()), size_bytes=wheel.stat().st_size)
    members = [
        dict(package="demo", path=n, sha256=sha(b), bytes=len(b), mode=stat.S_IFREG | 0o644)
        for n, b in bodies.items()
    ]
    plan = plan_wheel_runtime_payload(sources, members, exclusions, environment_sha256="a" * 64)
    expected = {
        "excluded_record": "RECORD_HASH",
        "zip_mode": "MEMBER_IDENTITY",
        "duplicate_entry": "ARCHIVE_MEMBER_SET",
    }[fault]
    with pytest.raises(ValueError, match=expected):
        inspect_wheel_runtime_payload(plan, observe=lambda *_: None)
    assert not output.exists()


@pytest.mark.parametrize("fault", [None, "nested_hash", "ambiguous_outer"])
def test_vendored_record_is_authenticated_by_outer_wheel(bundle, fault):
    output, _, sources, _, _ = bundle
    wheel = Path(sources[0]["path"])
    outer = "demo-1.0.dist-info/RECORD"
    nested = "demo/_vendor/dependency-2.0.dist-info/RECORD"
    with zipfile.ZipFile(wheel) as archive:
        bodies = {i.filename: archive.read(i) for i in archive.infolist()}
    bodies.pop(outer)
    bodies[nested] = b"vendored/file.py,,\n"
    if fault == "ambiguous_outer":
        bodies["other-1.0.dist-info/RECORD"] = b""
    entries = []
    for name, body in bodies.items():
        digest = hashlib.sha256(b"wrong" if fault == "nested_hash" and name == nested else body)
        encoded = base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode()
        entries.append(f"{name},sha256={encoded},{len(body)}\n")
    bodies[outer] = ("".join(entries) + f"{outer},,\n").encode()
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, body in bodies.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, body)
    sources[0]["artifact"].update(sha256=sha(wheel.read_bytes()), size_bytes=wheel.stat().st_size)
    members = [
        dict(package="demo", path=n, sha256=sha(b), bytes=len(b), mode=stat.S_IFREG | 0o644)
        for n, b in bodies.items()
    ]
    plan = plan_wheel_runtime_payload(sources, members, [], environment_sha256="a" * 64)
    if fault:
        with pytest.raises(
            ValueError, match="RECORD_HASH" if fault == "nested_hash" else "RECORD$"
        ):
            inspect_wheel_runtime_payload(plan, observe=lambda *_: None)
        assert not output.exists()
        with pytest.raises(
            ValueError, match="RECORD_HASH" if fault == "nested_hash" else "RECORD$"
        ):
            materialize_wheel_runtime_payload(
                output, plan, authorize=lambda _: True, observe=lambda *_: None
            )
    else:
        diagnosis = inspect_wheel_runtime_payload(plan, observe=lambda *_: None)
        assert diagnosis["source_members_verified"] == len(bodies)
        assert not output.exists()
        receipt = materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: True, observe=lambda *_: None
        )
        assert receipt["source_members_verified"] == len(bodies)
        assert (output / nested).read_bytes() == bodies[nested]
        assert verify_wheel_runtime_payload(output, plan, receipt, observe=lambda *_: None)[
            "integrity_verified"
        ]


@pytest.mark.parametrize(
    "fault",
    ["plan", "wheel", "member", "record", "symlink", "hardlink", "mode", "extra", "missing"],
)
def test_integrity_and_failed_partial_tree_are_not_success(bundle, fault):
    output, plan, *_ = bundle
    if fault == "plan":
        plan["members"][0]["path"] = "../escape"
        with pytest.raises(ValueError, match="PLAN_CHANGED"):
            materialize_wheel_runtime_payload(
                output, plan, authorize=lambda _: True, observe=lambda *_: None
            )
        assert not output.exists()
        return
    if fault == "wheel":
        with open(next(iter(plan["sources"].values()))["path"], "ab") as f:
            f.write(b"changed")
        with pytest.raises(ValueError, match="WHEEL_IDENTITY"):
            materialize_wheel_runtime_payload(
                output, plan, authorize=lambda _: True, observe=lambda *_: None
            )
        assert output.exists()
        return
    receipt = materialize_wheel_runtime_payload(
        output, plan, authorize=lambda _: True, observe=lambda *_: None
    )
    path = output / "demo/__init__.py"
    os.chmod(path, 0o600)
    if fault in {"member", "record"}:
        path.write_bytes(b"CHANGED!\n")
        os.chmod(path, 0o444)
    if fault == "symlink":
        path.unlink()
        path.symlink_to("/etc/passwd")
    if fault == "hardlink":
        os.link(path, output / "link")
    if fault == "extra":
        (output / "extra").write_bytes(b"x")
    if fault == "missing":
        path.unlink()
    with pytest.raises(ValueError, match="RUNTIME_PAYLOAD"):
        verify_wheel_runtime_payload(output, plan, receipt, observe=lambda *_: None)


@pytest.mark.parametrize(
    "path",
    [
        "../escape",
        "/absolute",
        "demo/../../a",
        "demo//a",
        "demo/./a",
        "demo/evil\\x",
        "demo\x00/a",
        "demo-1.data/scripts/x",
    ],
)
def test_archive_path_rejected(bundle, path):
    _, _, sources, members, exclusions = bundle
    members[0] = {**members[0], "path": path}
    with pytest.raises(ValueError, match="PATH|MAPPING"):
        plan_wheel_runtime_payload(sources, members, exclusions, environment_sha256="a" * 64)


def test_collisions_links_permissions_and_license_exclusion(bundle):
    _, _, sources, members, exclusions = bundle
    for bad in [
        {**members[0], "mode": stat.S_IFLNK | 0o777},
        {**members[0], "mode": stat.S_IFREG | 0o4755},
    ]:
        with pytest.raises(ValueError, match="MEMBER_IDENTITY"):
            plan_wheel_runtime_payload(
                sources, [bad, *members[1:]], exclusions, environment_sha256="a" * 64
            )
    with pytest.raises(ValueError, match="LICENSE_EXCLUSION"):
        plan_wheel_runtime_payload(
            sources,
            members,
            [dict(package="demo", path="demo-1.0.dist-info/licenses/LICENSE", reason="TESTS")],
            environment_sha256="a" * 64,
        )
    with pytest.raises(ValueError, match="MEMBER_IDENTITY"):
        plan_wheel_runtime_payload(
            sources, members + [members[0]], exclusions, environment_sha256="a" * 64
        )


def test_self_hashed_invalid_plan_does_not_bypass_structural_validation(bundle):
    output, plan, *_ = bundle
    plan["members"][0]["path"] = "../escape"
    plan["plan_sha256"] = content_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
    with pytest.raises(ValueError, match="PATH"):
        materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: True, observe=lambda *_: None
        )
    assert not output.exists()


@pytest.fixture
def snapshot(tmp_path):
    data = dict(
        mode="OFFLINE_DEMO",
        frames=120,
        channels=[dict(number=1, analysis_completed=3)],
        analyzer_error=None,
        store_error=None,
        agent_event_errors=[],
        incident_agent=dict(audit_status="OK"),
        automation=dict(report_status="OK", error=None),
        actual_socket_creation_allowed=False,
        flight_commands_sent=0,
        auto_track=False,
        auto_patrol=False,
    )

    def write(**change):
        (tmp_path / "result.json").write_text(json.dumps({**data, **change}))
        return tmp_path

    return write


def test_ui_frames_are_not_inference_or_e2e_proof(snapshot):
    result = collect_integration_snapshot(snapshot(), exit_code=0)
    assert result["outcome"] == "SCHEMA_VALIDATED_NOT_LIVE_PROOF"
    assert (
        result["analysis_completed_by_channel"] == [3]
        and not result["real_model_inference_verified"]
    )
    assert result["inference_fps"] is None
    assert (
        collect_integration_snapshot(
            snapshot(channels=[dict(number=1, analysis_completed=0)]), exit_code=0
        )["outcome"]
        == "PARTIAL"
    )
    assert (
        collect_integration_snapshot(snapshot(), exit_code=-15, interrupted=True)["outcome"]
        == "INTERRUPTED"
    )
    assert (
        collect_integration_snapshot(snapshot(analyzer_error="model failed"), exit_code=1)[
            "outcome"
        ]
        == "FAILED"
    )


@pytest.mark.parametrize(
    "change",
    [
        dict(frames=True),
        dict(channels=[]),
        dict(channels=[dict(number=1, analysis_completed=True)]),
        dict(actual_socket_creation_allowed=True),
        dict(flight_commands_sent=1),
        dict(auto_track=True),
    ],
)
def test_output_schema_and_offline_safety(snapshot, change):
    with pytest.raises(ValueError, match="INTEGRATION_RESULT"):
        collect_integration_snapshot(snapshot(**change), exit_code=0)


def test_nonidentical_shared_files_are_not_silently_overwritten(bundle):
    _, _, sources, members, exclusions = bundle
    second = json.loads(json.dumps(sources[0]))
    second["artifact"]["name"] = "other"
    second["artifact"]["filename"] = "other-1.0-py3-none-any.whl"
    second["path"] = str(
        __import__("pathlib").Path(second["path"]).with_name(second["artifact"]["filename"])
    )
    shared = {**members[0], "package": "other"}
    with pytest.raises(ValueError, match="FILE_COLLISION"):
        plan_wheel_runtime_payload(
            [*sources, second], [*members, shared], exclusions, environment_sha256="a" * 64
        )
    p = plan_wheel_runtime_payload(
        [*sources, second],
        [*members, shared],
        exclusions,
        environment_sha256="a" * 64,
        allow_identical_shared_files=True,
    )
    assert p["shared_files"]["demo/__init__.py"] == ["demo", "other"]
    assert p["payload_unique_files"] == 5
    with pytest.raises(ValueError, match="FILE_COLLISION"):
        plan_wheel_runtime_payload(
            [*sources, second],
            [*members, {**shared, "sha256": "0" * 64}],
            exclusions,
            environment_sha256="a" * 64,
            allow_identical_shared_files=True,
        )


def test_data_scheme_is_explicitly_inert_and_never_installs_scripts(bundle):
    _, _, sources, members, exclusions = bundle
    added = {**members[0], "path": "demo-1.0.data/scripts/demo"}
    p = plan_wheel_runtime_payload(
        sources,
        [*members, added],
        exclusions,
        environment_sha256="a" * 64,
        wheel_data_policy="RETAIN_INERT_ORIGINAL_PATHS",
    )
    assert p["wheel_scripts_installed_or_rewritten"] is False
    assert p["members"][-1]["path"] == added["path"]


def test_declared_metadata_and_changed_record_never_replace_original_hashes(bundle):
    output, plan, sources, members, exclusions = bundle
    from pathlib import Path

    path = Path(sources[0]["path"])
    with zipfile.ZipFile(path) as archive:
        contents = {i.filename: (i, archive.read(i)) for i in archive.infolist()}
    info, _ = contents["demo/__init__.py"]
    contents["demo/__init__.py"] = (info, b"VALUE=43\n")
    with zipfile.ZipFile(path, "w") as archive:
        for info, body in contents.values():
            archive.writestr(info, body)
    sources[0]["artifact"]["sha256"] = sha(path.read_bytes())
    sources[0]["artifact"]["size_bytes"] = path.stat().st_size
    members[0]["sha256"] = sha(b"VALUE=43\n")
    changed = plan_wheel_runtime_payload(sources, members, exclusions, environment_sha256="a" * 64)
    with pytest.raises(ValueError, match="RECORD_HASH"):
        materialize_wheel_runtime_payload(
            output, changed, authorize=lambda _: True, observe=lambda *_: None
        )
    assert output.exists()  # failed private tree remains diagnostic evidence, never resumed


def test_stored_integration_result_uses_existing_project_receipt_audit_and_sqlite(tmp_path):
    from pathlib import Path

    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.contracts.harness import BaseImage
    from adaptive_agent_harness.contracts.user_incubation import AgentRegistrationInput
    from adaptive_agent_harness.orchestration.user_incubation import (
        collect_vision_output,
        create_project,
        load_project,
        register_agent,
    )
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    project = tmp_path / "repo"
    project.mkdir()
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "tools/integration/__main__.py"
    entry.parent.mkdir(parents=True)
    entry.write_text("def main(): pass\n")
    state = create_project(
        project,
        project / "artifacts/workspace",
        "Synthetic output contract test; no Agent execution",
    )
    register_agent(
        state,
        AgentRegistrationInput(
            kind="PYTHON",
            source_root=str(source),
            entrypoint="tools/integration/__main__.py",
            argv=("python", "-m", "tools.integration"),
            image=BaseImage(reference="sha256:" + "1" * 64),
            input_transport="FILE_CLI",
            output_transport="FILES",
            source_complete=known(True, "owned fixture"),
        ),
    )
    run = state.parent / "execution/run1"
    run.mkdir(parents=True)
    data = dict(
        mode="OFFLINE_DEMO",
        frames=120,
        channels=[dict(number=1, analysis_completed=2)],
        analyzer_error=None,
        store_error=None,
        agent_event_errors=[],
        incident_agent=dict(audit_status="OK"),
        automation=dict(report_status="OK", error=None),
        actual_socket_creation_allowed=False,
        flight_commands_sent=0,
        auto_track=False,
        auto_patrol=False,
    )
    (run / "result.json").write_text(json.dumps(data))
    result = collect_vision_output(
        state,
        run,
        expected_video_sha256="a" * 64,
        expected_frames=120,
        output_contract="INTEGRATION_JSON_V1",
        exit_code=0,
    )
    payload = json.loads(Path(result.vision_output_validation_path).read_text())
    assert (
        payload["outcome"] == "SCHEMA_VALIDATED_NOT_LIVE_PROOF" and not payload["runtime_verified"]
    )
    assert payload["input_bytes_verified_by_collector"] is False
    with SQLiteHarnessStateStore(state, read_only=True) as store:
        restored = store.load()
    assert restored.vision_output_validation_path == result.vision_output_validation_path
    assert load_project(state).reports.audit[-1].kind == "RESPONSE"
    assert (
        json.loads(Path(load_project(state).reports.audit[-1].artifact_reference).read_text())[
            "operation"
        ]
        == "VALIDATE_VISION_OUTPUT"
    )
    with pytest.raises(ValueError, match="OWNED_OUTPUT"):
        collect_vision_output(
            state,
            source,
            expected_video_sha256="a" * 64,
            expected_frames=120,
            output_contract="INTEGRATION_JSON_V1",
            exit_code=0,
        )


def test_guest_integration_branch_reuses_measured_child_without_launching_any_process(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from scripts import vision_standalone_guest as guest

    from adaptive_agent_harness.runtime.child_measurement import MeasuredChild

    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "outputs"
    (out / "run1").mkdir(parents=True)
    calls = []

    class Child:
        pid = 2147483647
        returncode = 0
        measurement = {"scope": "SYNTHETIC_UNIT_TEST_NOT_MEASURED"}

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            return self.returncode

    def create(plan, **kwargs):
        calls.append((plan, kwargs))
        assert kwargs["start_new_session"] is True
        return Child()

    monkeypatch.setattr(MeasuredChild, "from_agent_plan", create)
    monkeypatch.setattr(
        guest,
        "Path",
        lambda p: (
            work
            if p == "/work/agent.log"
            else out
            if p == "/opt/drone/project/diagnostics/integration_ui"
            else Path(p)
        ),
    )
    # /work/agent.log is a file, not the work directory.
    monkeypatch.setattr(
        guest,
        "Path",
        lambda p: (
            work / "agent.log"
            if p == "/work/agent.log"
            else out
            if p == "/opt/drone/project/diagnostics/integration_ui"
            else Path(p)
        ),
    )

    def no_group(pid, signum):
        assert pid == Child.pid
        raise ProcessLookupError

    monkeypatch.setattr(guest.os, "killpg", no_group)
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.vision_results.collect_integration_snapshot",
        lambda root, **kwargs: {
            "outcome": "SCHEMA_VALIDATED_NOT_LIVE_PROOF",
            "runtime_verified": False,
        },
    )
    plan = {
        "agent_argv": ["python", "-m", "tools.integration"],
        "output_contract": "INTEGRATION_JSON_V1",
        "agent_cwd": "/opt/drone/project",
        "integration_results_root": "/opt/drone/project/diagnostics/integration_ui",
    }
    result = guest.agent(plan)
    assert calls[0][1]["cwd"] == "/opt/drone/project"
    assert result["real_model_inference_verified"] is False
    assert result["collector"]["runtime_verified"] is False
    assert result["final_host_acceptance"].startswith("PENDING_")
