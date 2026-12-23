"""Synthetic byte files only. Real source payloads are never materialized here."""

import base64
import hashlib
import json
import os
import stat
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.vision_packaging import (
    materialize_wheel_runtime_payload,
    plan_wheel_runtime_payload,
    verify_wheel_runtime_payload,
    wheel_runtime_payload_subject,
)
from adaptive_agent_harness.porting.wheel_checkpoint import (
    WheelPayloadRecovery,
    inspect_resume_source,
    verify_payload_checkpoints,
    verify_resume_source,
)


def run(output, plan, **kwargs):
    return materialize_wheel_runtime_payload(
        output, plan, authorize=lambda _: True, observe=lambda *_: None, **kwargs
    )


def new_output(root, name="new"):
    directory = root / name
    directory.mkdir(mode=0o700)
    return directory / "payload"


def test_subset_resume_accounts_for_every_original_file_without_copying_excluded_data(bundle):
    old, plan, *_ = bundle
    # The original payload retained tests; the new plan excludes tests under the
    # unchanged planner policy. This does not authorize dropping runtime code.
    target_name = "demo/tests/test_demo.py"
    original = plan_wheel_runtime_payload(
        list(plan["sources"].values()),
        [{**row, "mode": row["source_mode"]} for row in plan["members"]],
        [],
        environment_sha256="e" * 64,
        wheel_data_policy=plan["wheel_data_policy"],
        allow_identical_shared_files=plan["allow_identical_shared_files"],
    )
    run(old, original)
    reduced = plan
    with pytest.raises(ValueError):
        inspect_resume_source(old, reduced, observe=lambda *_: None)
    contract = inspect_resume_source(
        old, reduced, validation_plan=original, observe=lambda *_: None
    )
    assert contract["preserved_outside_target_files"] == 1
    assert target_name not in contract["files"] and len(contract["files"]) == 5
    verify_resume_source(contract, reduced, observe=lambda *_: None)
    destination = new_output(old.parent, "subset")
    recovery = WheelPayloadRecovery(destination, reduced, resume=contract, checkpoint_every=2)
    result = run(destination, reduced, recovery=recovery)
    assert result["recovery"]["reused_verified_copies"] == 5
    assert (old / target_name).read_bytes() == b"assert True\n"
    assert not (destination / target_name).exists()
    # Even data outside the target must remain consistent with the original plan.
    (old / target_name).chmod(0o600)
    (old / target_name).write_bytes(b"changed")
    with pytest.raises(ValueError):
        verify_resume_source(contract, reduced, observe=lambda *_: None)


def test_resume_copies_complete_files_and_rebuilds_partial_without_source_mutation(bundle):
    old, plan, *_ = bundle
    run(old, plan)
    partial = old / "demo/__init__.py"
    partial.chmod(0o600)
    partial.write_bytes(b"VA")
    contract = inspect_resume_source(old, plan, observe=lambda *_: None)
    assert sum(r["disposition"] == "REUSE_VERIFIED_COPY" for r in contract["files"].values()) == 4
    output = new_output(old.parent)
    recovery = WheelPayloadRecovery(output, plan, resume=contract, checkpoint_every=2)
    receipt = run(output, plan, recovery=recovery)
    assert receipt["recovery"]["reused_verified_copies"] == 4
    assert verify_wheel_runtime_payload(output, plan, receipt, observe=lambda *_: None)[
        "integrity_verified"
    ]
    assert partial.read_bytes() == b"VA" and partial.stat().st_mode & 0o777 == 0o600
    assert (output / "demo/__init__.py").read_bytes() == b"VALUE=42\n"
    assert (output / "demo-1.0.dist-info/METADATA").stat().st_ino != (
        old / "demo-1.0.dist-info/METADATA"
    ).stat().st_ino
    assert all(p.stat().st_nlink == 1 for p in output.rglob("*") if p.is_file())
    verify_resume_source(contract, plan, observe=lambda *_: None)
    proof = verify_payload_checkpoints(recovery.directory, plan)
    assert proof["durable_completed_files"] == 5 and not proof["journal_incomplete_tail"]
    assert not proof["whole_payload_integrity_verified"]


@pytest.mark.parametrize("phase", ["FILE_FSYNC", "PUBLISH_DIRECTORY_FSYNC"])
def test_interrupted_publication_is_resumable_only_into_new_output(bundle, phase):
    old, plan, *_ = bundle
    recovery = WheelPayloadRecovery(old, plan, checkpoint_every=1)

    def stop(kind, _):
        if kind == phase:
            raise ValueError("SYNTHETIC_INTERRUPTION")

    with pytest.raises(ValueError, match="SYNTHETIC_INTERRUPTION"):
        materialize_wheel_runtime_payload(
            old, plan, authorize=lambda _: True, observe=stop, recovery=recovery
        )
    assert recovery.stream.closed
    assert len([p for p in old.rglob("*") if p.is_file()]) == (0 if phase == "FILE_FSYNC" else 1)
    assert not list(old.rglob("pending-*"))
    contract = inspect_resume_source(old, plan, observe=lambda *_: None)
    output = new_output(old.parent)
    receipt = run(output, plan, recovery=WheelPayloadRecovery(output, plan, resume=contract))
    assert (
        verify_wheel_runtime_payload(output, plan, receipt, observe=lambda *_: None)[
            "files_verified"
        ]
        == 5
    )
    with pytest.raises(FileExistsError):
        run(old, plan, recovery=WheelPayloadRecovery(old, plan))


def test_old_subject_never_authorizes_resume_or_checkpoint_changes(bundle):
    output, plan, *_ = bundle
    subject = wheel_runtime_payload_subject(plan, output)
    with pytest.raises(ValueError, match="AUTHORIZATION"):
        materialize_wheel_runtime_payload(
            output,
            plan,
            authorize=lambda actual: actual == subject,
            observe=lambda *_: None,
            recovery=WheelPayloadRecovery(output, plan),
        )
    assert not output.exists() and not (output.parent / "payload-checkpoints").exists()


@pytest.mark.parametrize("fault", ["file", "mode", "contract", "extra", "hardlink"])
def test_resume_pins_cannot_be_changed_or_silently_fall_back_to_wheel(bundle, fault):
    old, plan, *_ = bundle
    run(old, plan)
    contract = inspect_resume_source(old, plan, observe=lambda *_: None)
    target = old / "demo/__init__.py"
    if fault == "file":
        target.chmod(0o600)
        target.write_bytes(b"tampered")
    elif fault == "mode":
        target.chmod(0o600)
    elif fault == "contract":
        contract["files"]["demo/__init__.py"]["sha256"] = "0" * 64
    elif fault == "extra":
        (old / "unexpected").write_bytes(b"x")
    else:
        os.link(target, old.parent / "outside-hardlink")
    output = new_output(old.parent)
    with pytest.raises(ValueError, match="RESUME"):
        run(output, plan, recovery=WheelPayloadRecovery(output, plan, resume=contract))
    assert not list(output.rglob("*.py"))


@pytest.mark.parametrize("fault", ["journal", "ack"])
def test_checkpoint_tamper_never_becomes_progress_or_whole_payload_success(bundle, fault):
    output, plan, *_ = bundle
    recovery = WheelPayloadRecovery(output, plan, checkpoint_every=2)
    run(output, plan, recovery=recovery)
    if fault == "journal":
        p = recovery.directory / "completed.jsonl"
        raw = p.read_bytes()
        p.write_bytes(raw.replace(b"demo/__init__.py", b"demo/__alter__.py"))
    else:
        p = next(recovery.directory.glob("checkpoint-*.json"))
        p.chmod(0o600)
        d = json.loads(p.read_text())
        d["chain_tail"] = "0" * 64
        p.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="CHECKPOINT"):
        verify_payload_checkpoints(recovery.directory, plan)


def test_checkpoint_ignores_incomplete_tail_but_does_not_ack_it(bundle):
    output, plan, *_ = bundle
    recovery = WheelPayloadRecovery(output, plan, checkpoint_every=2)
    run(output, plan, recovery=recovery)
    with (recovery.directory / "completed.jsonl").open("ab") as stream:
        stream.write(b'{"incomplete":')
    proof = verify_payload_checkpoints(recovery.directory, plan)
    assert proof["journal_incomplete_tail"] and proof["durable_completed_files"] == 5
    assert not proof["whole_payload_integrity_verified"]


def test_resume_contract_is_canonical_and_binds_target_plan(bundle):
    output, plan, *_ = bundle
    run(output, plan)
    contract = inspect_resume_source(output, plan, observe=lambda *_: None)
    assert (
        content_hash({k: v for k, v in contract.items() if k != "resume_sha256"})
        == contract["resume_sha256"]
    )
    assert not contract["source_mutation_allowed"] and not contract["runtime_authorized"]
    before = hashlib.sha256((output / "demo/__init__.py").read_bytes()).hexdigest()
    verify_resume_source(contract, plan, observe=lambda *_: None)
    assert hashlib.sha256((output / "demo/__init__.py").read_bytes()).hexdigest() == before


@pytest.mark.parametrize("kind", ["native_large_nested", "restricted_content"])
def test_generic_resume_native_large_nested_and_fresh_content_grant(bundle, kind):
    from pathlib import Path

    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.porting.wheel_policy import (
        InertPayloadContentGate,
        credential_scanner_hash,
    )

    old, _, sources, _, _ = bundle
    wheel = Path(sources[0]["path"])
    with zipfile.ZipFile(wheel) as z:
        bodies = {i.filename: z.read(i) for i in z.infolist()}
    record = "demo-1.0.dist-info/RECORD"
    bodies.pop(record)
    if kind == "native_large_nested":
        header = bytearray(64)
        header[:7] = b"\x7fELF\x02\x01\x01"
        header[18:20] = (62).to_bytes(2, "little")
        bodies["demo/native.so"] = bytes(header) + b"\0" * (4 * 1024**2)
        bodies["demo/vendor/inner-2.dist-info/RECORD"] = b"inner/module.py,,\n"
    else:
        bodies["demo/public.pem"] = (
            b"-----BEGIN CERTIFICATE-----\nMAMCAQE=\n-----END CERTIFICATE-----\n"
        )
    csv = []
    for n, b in bodies.items():
        encoded = base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b"=").decode()
        csv.append(f"{n},sha256={encoded},{len(b)}\n")
    bodies[record] = ("".join(csv) + f"{record},,\n").encode()
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in bodies.items():
            info = zipfile.ZipInfo(n)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            z.writestr(info, b)
    sources[0]["artifact"].update(
        sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(), size_bytes=wheel.stat().st_size
    )
    members = [
        dict(
            package="demo",
            path=n,
            bytes=len(b),
            sha256=hashlib.sha256(b).hexdigest(),
            mode=stat.S_IFREG | 0o644,
        )
        for n, b in bodies.items()
    ]
    plan = plan_wheel_runtime_payload(sources, members, [], environment_sha256="a" * 64)

    def gate(plan):
        body = bodies["demo/public.pem"]
        contract = dict(
            protocol="EXACT_INERT_PAYLOAD_CONTENT_V1",
            plan_sha256=plan["plan_sha256"],
            environment_sha256=plan["environment_sha256"],
            scanner_sha256=credential_scanner_hash(),
            runtime_authorized=False,
            files=[
                dict(
                    package="demo",
                    version="1.0",
                    wheel_sha256=sources[0]["artifact"]["sha256"],
                    path="demo/public.pem",
                    sha256=hashlib.sha256(body).hexdigest(),
                    bytes=len(body),
                    source_mode=stat.S_IFREG | 0o644,
                    classification="PUBLIC_CA_BUNDLE",
                    certificate_blocks=1,
                )
            ],
        )
        grant = IntegrationApproval(
            action="INVOKE_TOOL",
            subject_sha256=content_hash(contract),
            approved_by="SYNTHETIC_FIXTURE_ONLY",
            review_sha256="b" * 64,
            status="APPROVED",
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
        return InertPayloadContentGate(contract, grant, review_sha256="b" * 64)

    options = {"inert_content_gate": gate(plan)} if kind == "restricted_content" else {}
    run(old, plan, **options)
    resume = inspect_resume_source(old, plan, observe=lambda *_: None)
    output = new_output(old.parent)
    receipt = run(
        output, plan, recovery=WheelPayloadRecovery(output, plan, resume=resume), **options
    )
    assert receipt["recovery"]["reused_verified_copies"] == len(bodies)
    assert verify_wheel_runtime_payload(output, plan, receipt, observe=lambda *_: None)[
        "files_verified"
    ] == len(bodies)
    if kind == "restricted_content":
        changed = plan_wheel_runtime_payload(sources, members, [], environment_sha256="c" * 64)
        with pytest.raises(ValueError):
            run(
                new_output(old.parent, "changed-environment"),
                changed,
                inert_content_gate=gate(plan),
            )
