"""Offline signed-release, freshness and bounded index fixtures; no downloads."""

import gzip
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.apt_repository import DevTestReleaseFreshnessException
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.apt_repository import (
    claim_devtest_release_exception,
    verify_upstream_packages_index,
    verify_upstream_release,
)


@pytest.fixture
def metadata(tmp_path, monkeypatch):
    raw = (
        b"Package: ros-jazzy-ros-gz-bridge\nVersion: 1.0-fixture\nArchitecture: amd64\n"
        b"Filename: pool/main/r/bridge/bridge.deb\nSize: 123\nSHA256: "
        + b"a"
        * 64
        + b"\nDepends: ros-jazzy-sensor-msgs, vendor (>= 1)\nPre-Depends: libc6\n"
        b"Conflicts: old-bridge\nBreaks: older-bridge\n\n"
    )
    signed, key, index = [tmp_path / n for n in ["InRelease", "key.gpg", "Packages.gz"]]
    signed.write_bytes(
        b"-----BEGIN PGP SIGNED MESSAGE-----\nfixture\n-----END PGP SIGNATURE-----\n"
    )
    key.write_bytes(b"fixture key")
    instant = datetime.now(UTC).replace(microsecond=0)
    state = dict(
        raw=raw,
        compressed=gzip.compress(raw),
        date=instant,
        expiry=instant + timedelta(days=1),
        suite="noble",
        component="main",
        arch="amd64",
        signer="A" * 40,
        digest="8",
        extra_status="",
        duplicate=False,
        signature_error=False,
    )

    def gpgv(argv, **kwargs):
        assert argv[0] == "/usr/bin/gpgv" and "--homedir" in argv and kwargs["check"]
        if state["signature_error"]:
            raise subprocess.CalledProcessError(1, argv, stderr=b"BADSIG")
        release = f"Suite: {state['suite']}\nCodename: noble\nComponents: {state['component']}\nArchitectures: {state['arch']}\n"
        if state["date"] is not None:
            release += f"Date: {format_datetime(state['date'])}\n"
        if state["expiry"] is not None:
            release += f"Valid-Until: {format_datetime(state['expiry'])}\n"
        release += "SHA256:\n"
        for path, data in [
            ("main/binary-amd64/Packages", state["raw"]),
            ("main/binary-amd64/Packages.gz", state["compressed"]),
        ]:
            release += f" {hashlib.sha256(data).hexdigest()} {len(data)} {path}\n"
        if state["duplicate"]:
            release += f" {hashlib.sha256(state['raw']).hexdigest()} {len(state['raw'])} main/binary-amd64/Packages\n"
        status = f"[GNUPG:] VALIDSIG {state['signer']} 2026-10-27 1793088000 0 4 0 1 {state['digest']} 01 {state['signer']}\n{state['extra_status']}"
        return subprocess.CompletedProcess(argv, 0, release.encode(), status.encode())

    monkeypatch.setattr("adaptive_agent_harness.porting.apt_repository.subprocess.run", gpgv)
    index.write_bytes(state["compressed"])
    args = dict(
        keyring_sha256=hashlib.sha256(key.read_bytes()).hexdigest(),
        fingerprint="A" * 40,
        now=instant,
    )
    return signed, index, key, args, state


def test_verified_gzip_index_is_not_transitive_closure(metadata):
    signed, index, key, args, state = metadata
    result = verify_upstream_packages_index(
        signed, index, key, index_relative="main/binary-amd64/Packages.gz", **args
    )
    assert result["packages_index_verified"]
    assert result["release_proof"]["signature_verified"]
    assert result["decoded_bytes"] == len(state["raw"])
    row = result["bridge_candidates"][0]
    assert row["version"] == "1.0-fixture" and row["sha256"] == "a" * 64
    assert row["Pre-Depends"] == "libc6" and row["Conflicts"] == "old-bridge"
    assert (
        not result["dependency_closure_verified"] and not result["version_automatically_selected"]
    )
    assert not result["runtime_installed_state_verified"] and not result["execution_authority"]


def test_plain_index_is_also_bound_to_signed_hash(metadata):
    signed, index, key, args, state = metadata
    index.write_bytes(state["raw"])
    result = verify_upstream_packages_index(
        signed, index, key, index_relative="main/binary-amd64/Packages", **args
    )
    assert result["packages_index_verified"]


def test_no_signed_expiry_only_bounds_age_not_replay(metadata):
    signed, _, key, args, state = metadata
    state["expiry"] = None
    result = verify_upstream_release(signed, key, **args)
    assert result["freshness"] == "BOUNDED_AGE_NO_SIGNED_EXPIRY"
    assert result["valid_until"] is None
    assert not result["newest_state_proven"] and not result["replay_within_window_excluded"]


@pytest.mark.parametrize(
    "change",
    [
        "signer",
        "weak_digest",
        "bad_status",
        "signature_error",
        "old",
        "future",
        "date_missing",
        "expired",
        "suite",
        "component",
        "architecture",
        "duplicate_hash",
        "key",
        "format",
    ],
)
def test_signature_platform_or_replay_failure_stops_release(metadata, change):
    signed, _, key, args, state = metadata
    if change == "signer":
        state["signer"] = "B" * 40
    elif change == "weak_digest":
        state["digest"] = "2"
    elif change == "bad_status":
        state["extra_status"] = "[GNUPG:] EXPKEYSIG bad\n"
    elif change == "signature_error":
        state["signature_error"] = True
    elif change == "old":
        state["date"] -= timedelta(days=8)
    elif change == "future":
        state["date"] += timedelta(minutes=10)
    elif change == "date_missing":
        state["date"] = None
    elif change == "expired":
        state["expiry"] = args["now"] - timedelta(seconds=1)
    elif change == "suite":
        state["suite"] = "jammy"
    elif change == "component":
        state["component"] = "universe"
    elif change == "architecture":
        state["arch"] = "arm64"
    elif change == "duplicate_hash":
        state["duplicate"] = True
    elif change == "key":
        key.write_bytes(b"replaced")
    elif change == "format":
        signed.write_bytes(b"arbitrary OpenPGP compressed message")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        verify_upstream_release(signed, key, **args)


def test_prior_accepted_date_prevents_rollback(metadata):
    signed, _, key, args, state = metadata
    with pytest.raises(ValueError, match="UPSTREAM_RELEASE_ROLLBACK"):
        verify_upstream_release(
            signed, key, previous_release_date=state["date"] + timedelta(seconds=1), **args
        )


@pytest.mark.parametrize(
    "change",
    [
        "index_bytes",
        "gzip_truncated",
        "bomb",
        "decoded_mismatch",
        "row_path",
        "row_arch",
        "index_path",
    ],
)
def test_index_tamper_bomb_or_bad_row_is_not_lock_evidence(metadata, change):
    signed, index, key, args, state = metadata
    relative = "main/binary-amd64/Packages.gz"
    options = {}
    if change == "index_bytes":
        index.write_bytes(b"changed")
    elif change == "gzip_truncated":
        state["compressed"] = state["compressed"][:-8]
        index.write_bytes(state["compressed"])
    elif change == "bomb":
        options["maximum_decoded_bytes"] = 64
    elif change == "decoded_mismatch":
        state["raw"] += b"# changed signed plain checksum\n"
    elif change in {"row_path", "row_arch"}:
        state["raw"] = (
            state["raw"].replace(b"pool/main/r/bridge/bridge.deb", b"pool/../escape.deb")
            if change == "row_path"
            else state["raw"].replace(b"Architecture: amd64", b"Architecture: arm64")
        )
        state["compressed"] = gzip.compress(state["raw"])
        index.write_bytes(state["compressed"])
    elif change == "index_path":
        relative = "../Packages.gz"
    with pytest.raises(ValueError):
        verify_upstream_packages_index(
            signed, index, key, index_relative=relative, **options, **args
        )


def historical_policy(metadata, tmp_path):
    signed, _, key, args, state = metadata
    state["date"] = args["now"] - timedelta(days=21)
    state["expiry"] = None
    output = tmp_path / "artifacts" / "one-metadata-request"
    output.mkdir(parents=True, mode=0o700)
    policy = DevTestReleaseFreshnessException(
        session_id=uuid4(),
        run_id=uuid4(),
        output_root=str(output),
        release_sha256=hashlib.sha256(signed.read_bytes()).hexdigest(),
        release_date=state["date"],
        keyring_sha256=hashlib.sha256(key.read_bytes()).hexdigest(),
        signing_fingerprint="A" * 40,
        valid_from=args["now"] - timedelta(seconds=1),
        expires_at=args["now"] + timedelta(hours=1),
    )
    approval = IntegrationApproval(
        action="INVOKE_TOOL",
        subject_sha256=content_hash(policy.model_dump(mode="json")),
        approved_by="OFFLINE_TEST_FIXTURE",
        status="APPROVED",
        review_sha256="b" * 64,
        expires_at=policy.expires_at,
    )
    context = dict(
        execution_mode="DEV_TEST",
        dev_test_exception=policy,
        exception_approval=approval,
        session_id=policy.session_id,
        run_id=policy.run_id,
        review_sha256="b" * 64,
    )
    return policy, approval, context


def test_21_day_release_stays_blocked_without_explicit_exception(metadata):
    signed, _, key, args, state = metadata
    state["date"] -= timedelta(days=21)
    state["expiry"] = None
    with pytest.raises(ValueError, match="UPSTREAM_RELEASE_DATE_OUTSIDE_WINDOW"):
        verify_upstream_release(signed, key, **args)


def test_approved_historical_exception_does_not_become_freshness_or_closure(metadata, tmp_path):
    signed, index, key, args, _ = metadata
    _, _, context = historical_policy(metadata, tmp_path)
    result = verify_upstream_packages_index(
        signed, index, key, index_relative="main/binary-amd64/Packages.gz", **args, **context
    )
    proof = result["release_proof"]
    assert proof["freshness"] == "PINNED_HISTORICAL_DEV_TEST_EXCEPTION"
    assert proof["historical_snapshot_accepted"] and not proof["freshness_proven"]
    assert not proof["newest_state_proven"] and not proof["replay_within_window_excluded"]
    assert proof["one_time_packages_claim_required"] and not result["dependency_closure_verified"]


@pytest.mark.parametrize(
    "change",
    [
        "managed",
        "requested",
        "run",
        "session",
        "review",
        "expired_approval",
        "expired_policy",
        "release_digest",
        "release_date",
        "expired_release",
        "signature_error",
        "key",
        "rollback",
    ],
)
def test_exception_never_bypasses_other_protections(metadata, tmp_path, change):
    signed, _, key, args, state = metadata
    policy, approval, context = historical_policy(metadata, tmp_path)
    if change == "managed":
        context["execution_mode"] = "MANAGED"
    elif change == "requested":
        context["exception_approval"] = approval.model_copy(update={"status": "REQUESTED"})
    elif change == "run":
        context["run_id"] = uuid4()
    elif change == "session":
        context["session_id"] = uuid4()
    elif change == "review":
        context["review_sha256"] = "c" * 64
    elif change == "expired_approval":
        context["exception_approval"] = approval.model_copy(update={"expires_at": args["now"]})
    elif change == "expired_policy":
        args["now"] = policy.expires_at
    elif change == "release_digest":
        signed.write_bytes(signed.read_bytes() + b"\n")
    elif change == "release_date":
        context["dev_test_exception"] = policy.model_copy(
            update={"release_date": policy.release_date + timedelta(seconds=1)}
        )
        context["exception_approval"] = approval.model_copy(
            update={
                "subject_sha256": content_hash(
                    context["dev_test_exception"].model_dump(mode="json")
                )
            }
        )
    elif change == "expired_release":
        state["expiry"] = args["now"] - timedelta(seconds=1)
    elif change == "signature_error":
        state["signature_error"] = True
    elif change == "key":
        key.write_bytes(b"wrong public key")
    elif change == "rollback":
        context["previous_release_date"] = state["date"] + timedelta(seconds=1)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        verify_upstream_release(signed, key, **args, **context)


def test_historical_exception_claim_is_durable_once_across_reuse(metadata, tmp_path):
    signed, _, key, args, _ = metadata
    policy, approval, context = historical_policy(metadata, tmp_path)
    proof = verify_upstream_release(signed, key, **args, **context)
    claim_args = {
        k: v for k, v in context.items() if k not in {"dev_test_exception", "exception_approval"}
    }
    claim = claim_devtest_release_exception(
        policy, approval, release_proof=proof, now=args["now"], **claim_args
    )
    path = tmp_path / "artifacts/one-metadata-request/freshness-exception-used.json"
    original = path.read_bytes()
    assert claim["packages_requests_consumed"] == 1
    with pytest.raises(FileExistsError):
        claim_devtest_release_exception(
            policy, approval, release_proof=proof, now=args["now"], **claim_args
        )
    assert path.read_bytes() == original


def test_fsync_failure_does_not_reset_exception_claim(metadata, tmp_path, monkeypatch):
    signed, _, key, args, _ = metadata
    policy, approval, context = historical_policy(metadata, tmp_path)
    proof = verify_upstream_release(signed, key, **args, **context)
    claim_args = {
        k: v for k, v in context.items() if k not in {"dev_test_exception", "exception_approval"}
    }

    def fail_fsync(fd):
        raise OSError("fixture fsync failure")

    with monkeypatch.context() as scoped:
        scoped.setattr("adaptive_agent_harness.porting.apt_repository.os.fsync", fail_fsync)
        with pytest.raises(OSError, match="fixture fsync failure"):
            claim_devtest_release_exception(
                policy, approval, release_proof=proof, now=args["now"], **claim_args
            )
    with pytest.raises(FileExistsError):
        claim_devtest_release_exception(
            policy, approval, release_proof=proof, now=args["now"], **claim_args
        )


def test_managed_age_limit_cannot_be_changed_to_thirty_days(metadata):
    signed, _, key, args, _ = metadata
    with pytest.raises(ValueError, match="UPSTREAM_RELEASE_POLICY_INVALID"):
        verify_upstream_release(signed, key, maximum_age_seconds=30 * 86400, **args)


@pytest.fixture
def packages_session(metadata, tmp_path, monkeypatch):
    """Real SQLite/Receipt/restore, fixture signature and injected no-network transport."""
    from adaptive_agent_harness.contracts.apt_repository import ROSPackagesSession
    from adaptive_agent_harness.porting.ros_metadata_session import restore_packages_session
    from adaptive_agent_harness.runtime.managed import implementation_hash

    signed, _, key, args, state = metadata
    policy, _, _ = historical_policy(metadata, tmp_path)
    policy = policy.model_copy(update={"output_root": str(tmp_path / "artifacts/session")})
    scope = ROSPackagesSession(
        policy=policy,
        inrelease_path=str(signed),
        keyring_path=str(key),
        index_sha256=hashlib.sha256(state["compressed"]).hexdigest(),
        index_size_bytes=len(state["compressed"]),
        implementation_sha256=implementation_hash(),
        curl_sha256=hashlib.sha256(
            __import__("pathlib").Path("/usr/bin/curl").read_bytes()
        ).hexdigest(),
        bound_files={str(signed): policy.release_sha256, str(key): policy.keyring_sha256},
    )
    review = tmp_path / "review.json"
    review.write_text(
        json.dumps(
            {
                "scope": scope.model_dump(mode="json"),
                "scope_sha256": content_hash(scope.model_dump(mode="json")),
            }
        )
    )
    digest = hashlib.sha256(review.read_bytes()).hexdigest()
    subject = content_hash(scope.model_dump(mode="json"))
    grants = [
        IntegrationApproval(
            action=action,
            subject_sha256=sha,
            status="APPROVED",
            approved_by="OFFLINE_TEST_FIXTURE",
            expires_at=policy.expires_at,
            review_sha256=digest,
        )
        for action, sha in [
            ("SESSION_OPEN", subject),
            ("INVOKE_TOOL", subject),
            ("INVOKE_TOOL", content_hash(policy.model_dump(mode="json"))),
            ("TERMINATE_AGENT", subject),
        ]
    ]
    calls = []

    def transport(scope, fd, timeout):
        calls.append(scope.url)
        os.write(fd, state["compressed"])
        return dict(exit_code=0, http_status="200", effective_url=scope.url)

    def restore(root):
        return {**restore_packages_session(root), "independent_process": False}

    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "CURL_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    return (
        dict(
            review_path=review,
            review_sha256=digest,
            grants=grants,
            transport=transport,
            restore=restore,
        ),
        scope,
        calls,
    )


def test_packages_executor_consumes_once_restores_and_blocks_restart(packages_session):
    from pathlib import Path

    from adaptive_agent_harness.porting.ros_metadata_session import execute_packages_session

    options, scope, calls = packages_session
    result = execute_packages_session(**options)
    assert result["status"] == "COMPLETED" and len(calls) == 1
    assert result["requests_reserved"] == result["http_dispatches"] == 1
    assert result["restore"]["verified"] and not result["restore"]["independent_process"]
    assert result["audit"]["events"] == 5 and result["checkpoint"]["verified"]
    assert result["verdicts"]["ROS_PACKAGES_INDEX_VERIFIED"]
    assert not result["verdicts"]["ROS_GZ_BRIDGE_DEPENDENCIES_LOCKED"]
    assert result["bridge_candidates"][0]["Depends"]
    root = Path(scope.policy.output_root)
    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    with pytest.raises(FileExistsError):
        execute_packages_session(**options)
    assert len(calls) == 1
    assert before == {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


@pytest.mark.parametrize("failure", ["http", "hash", "timeout"])
def test_packages_executor_failed_dispatch_stays_consumed(packages_session, failure):
    from pathlib import Path

    from adaptive_agent_harness.porting.ros_metadata_session import execute_packages_session

    options, scope, calls = packages_session

    def fail(scope, fd, timeout):
        calls.append(scope.url)
        if failure == "timeout":
            raise subprocess.TimeoutExpired("fixture transport", timeout)
        os.write(fd, b"corrupt fixture")
        return dict(
            exit_code=22 if failure == "http" else 0,
            http_status="404" if failure == "http" else "200",
            effective_url=scope.url,
        )

    options["transport"] = fail
    result = execute_packages_session(**options)
    assert result["status"] == "HALTED" and result["first_failure"]
    assert not result["verdicts"]["ROS_PACKAGES_INDEX_VERIFIED"]
    assert result["requests_reserved"] == result["http_dispatches"] == 1
    assert Path(scope.policy.output_root, "freshness-exception-used.json").exists()
    assert result["restore"]["verified"]
    with pytest.raises(FileExistsError):
        execute_packages_session(**options)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "failure", ["review", "requested", "expiry", "session", "key", "release", "implementation"]
)
def test_packages_executor_preflight_blocks_without_request(
    packages_session, metadata, failure, monkeypatch
):
    from adaptive_agent_harness.porting.ros_metadata_session import execute_packages_session

    options, scope, calls = packages_session
    if failure == "review":
        options["review_sha256"] = "f" * 64
    elif failure in {"requested", "expiry", "session"}:
        update = (
            {"status": "REQUESTED"}
            if failure == "requested"
            else {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
            if failure == "expiry"
            else {"subject_sha256": "f" * 64}
        )
        options["grants"][0] = options["grants"][0].model_copy(update=update)
    elif failure in {"key", "release"}:
        metadata[2 if failure == "key" else 0].write_bytes(b"changed")
    else:
        monkeypatch.setattr(
            "adaptive_agent_harness.porting.ros_metadata_session.implementation_hash",
            lambda: "f" * 64,
        )
    with pytest.raises(ValueError):
        execute_packages_session(**options)
    assert not calls


def test_packages_executor_date_mismatch_no_claim(packages_session, metadata):
    from pathlib import Path

    from adaptive_agent_harness.porting.ros_metadata_session import execute_packages_session

    options, scope, calls = packages_session
    metadata[4]["date"] += timedelta(seconds=1)
    result = execute_packages_session(**options)
    assert result["status"] == "HALTED"
    assert "PIN_MISMATCH" in result["first_failure"]["message"]
    assert not calls and result["requests_reserved"] == 0
    assert not Path(scope.policy.output_root, "freshness-exception-used.json").exists()


@pytest.mark.parametrize("failure", ["audit", "checkpoint", "restore", "receipt", "ledger"])
def test_packages_executor_durability_failure_never_verified(
    packages_session, failure, monkeypatch
):
    from adaptive_agent_harness.porting.ros_metadata_session import execute_packages_session
    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit

    options, _, calls = packages_session
    if failure == "audit":

        class Broken(PersistentAttemptAudit):
            def __call__(self, events):
                raise OSError("fixture Critical Audit failure")

        options["audit_factory"] = Broken
    elif failure == "checkpoint":

        class BrokenCheckpoint(PersistentAttemptAudit):
            def finish_storage(self):
                super().finish_storage()
                raise OSError("fixture checkpoint failure")

        options["audit_factory"] = BrokenCheckpoint
    elif failure == "restore":
        options["restore"] = lambda root: {"verified": False}
    else:
        original = os.open

        def fail_save(path, *args, **kwargs):
            if str(path).endswith(f"/{failure}.json"):
                raise OSError("fixture Receipt/Ledger failure")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(os, "open", fail_save)
    result = execute_packages_session(**options)
    assert result["status"] == "HALTED"
    assert not result["verdicts"]["ROS_PACKAGES_INDEX_VERIFIED"]
    if failure == "audit":
        assert not calls


@pytest.mark.parametrize(
    "file",
    [
        "receipt.json",
        "ledger.json",
        "freshness-exception-used.json",
        "audit.sqlite3",
        "grants.json",
    ],
)
def test_packages_restore_rejects_evidence_tampering(packages_session, file):
    import sqlite3
    from pathlib import Path

    from adaptive_agent_harness.porting.ros_metadata_session import (
        execute_packages_session,
        restore_packages_session,
    )

    options, scope, _ = packages_session
    assert execute_packages_session(**options)["status"] == "COMPLETED"
    path = Path(scope.policy.output_root, file)
    if file == "audit.sqlite3":
        with sqlite3.connect(path) as db:
            db.execute("UPDATE audit SET digest = 'changed' WHERE seq=1")
    elif file == "grants.json":
        data = json.loads(path.read_text())
        data[0]["subject_sha256"] = "f" * 64
        path.write_text(json.dumps(data))
    else:
        data = json.loads(path.read_text())
        data["run_id"] = str(uuid4())
        path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        restore_packages_session(path.parent)


def test_consumption_audit_failure_prevents_dispatch_but_never_refunds(packages_session):
    from adaptive_agent_harness.porting.ros_metadata_session import execute_packages_session
    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit

    options, _, calls = packages_session

    class FailConsumption(PersistentAttemptAudit):
        def __call__(self, events):
            if events[0]["kind"] == "EXCEPTION_CONSUMED":
                raise OSError("fixture consumption Audit failure")
            return super().__call__(events)

    options["audit_factory"] = FailConsumption
    result = execute_packages_session(**options)
    assert result["status"] == "HALTED" and not calls
    assert result["requests_reserved"] == 1 and result["http_dispatches"] == 0
    with pytest.raises(FileExistsError):
        execute_packages_session(**options)


def test_index_inventory_keeps_transitive_alternatives_unresolved(metadata):
    signed, index, key, args, state = metadata
    state["raw"] += (
        b"Package: vendor\nVersion: 1\nArchitecture: amd64\nDepends: transitive (>= 2) | virtual-provider\n\n"
        b"Package: transitive\nVersion: 1\nArchitecture: amd64\nDepends: absent-ubuntu-package\n\n"
    )
    state["compressed"] = gzip.compress(state["raw"])
    index.write_bytes(state["compressed"])
    result = verify_upstream_packages_index(
        signed, index, key, index_relative="main/binary-amd64/Packages.gz", **args
    )
    analysis = result["dependency_analysis"]
    assert {row["Package"] for row in analysis["reachable_records"]} == {
        "ros-jazzy-ros-gz-bridge",
        "vendor",
        "transitive",
    }
    assert "virtual-provider" in analysis["unresolved_package_names"]
    assert "absent-ubuntu-package" in analysis["unresolved_package_names"]
    assert (
        not analysis["version_constraints_resolved"] and not analysis["dependency_closure_verified"]
    )
    assert not analysis["installed_state_compared"]
