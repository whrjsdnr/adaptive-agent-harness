"""Session policy, crash recovery and bounded retries; no Docker builds or network."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.build_session import DevBuildCompletion, DevBuildSessionScope
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.porting.build_session import (
    BuildSessionAuthority,
    require_local_session_backend,
    run_build_session,
)
from adaptive_agent_harness.porting.px4_runtime_image import (
    pinned_local_base_reference,
    runtime_context_inventory,
)


@pytest.fixture
def case(tmp_path):
    project = tmp_path / "project"
    artifacts = project / "artifacts"
    context = artifacts / "context"
    root = artifacts / "session"
    context.mkdir(parents=True)
    root.mkdir(mode=0o700)
    (context / "payload").write_text("fixed verified payload")
    (context / "Dockerfile.runtime").write_text(
        "FROM aah-px4-installed@sha256:" + "a" * 64 + "\nCOPY payload /payload\n"
    )
    inventory = runtime_context_inventory(context)
    now = datetime.now(UTC)
    scope = DevBuildSessionScope(
        project_root=str(project),
        test_root=str(root),
        context_root=str(context),
        payload_sha256=content_hash(
            {k: v for k, v in inventory.items() if k != "Dockerfile.runtime"}
        ),
        base_image_id="a" * 64,
        bundle_manifest_sha256="b" * 64,
        docker_sha256=hashlib.sha256(Path("/usr/bin/docker").read_bytes()).hexdigest(),
        expires_at=now + timedelta(hours=2),
    )
    approval = IntegrationApproval(
        action=IntegrationAction.SESSION_OPEN,
        subject_sha256=content_hash(scope.model_dump(mode="json")),
        approved_by="EXPLICIT_TEST_OPERATOR",
        status="APPROVED",
        expires_at=scope.expires_at,
    )
    clock = [10.0]
    wall = [now]

    def open_authority(**kw):
        return BuildSessionAuthority(
            scope, approval, mode="DEV_TEST", clock=lambda: clock[0], now=lambda: wall[0], **kw
        )

    def plan():
        inventory = runtime_context_inventory(context)
        run = uuid4()
        return dict(
            kind="PX4_RUNTIME_COPY_ONLY",
            execution_mode="DEV_TEST",
            run_id=str(run),
            output_root=str(root / str(run)),
            context_root=str(context),
            context_sha256=content_hash(inventory),
            recipe_sha256=hashlib.sha256((context / "Dockerfile.runtime").read_bytes()).hexdigest(),
            base_image_id="sha256:" + "a" * 64,
            base_reference="aah-px4-installed@sha256:" + "a" * 64,
            image_labels={
                "org.adaptive-harness.px4.bundle": "b" * 64,
                "org.adaptive-harness.px4.assembly_run": str(run),
            },
            network="none",
            downloads=False,
            max_containers=0,
            max_builds=1,
            build_seconds=600,
            total_seconds=900,
            watchdog_policy_sha256=content_hash(scope.watchdog.model_dump(mode="json")),
        )

    def completion(
        plan, *, code="BUILDKIT_SESSION_UNAVAILABLE", fingerprint="same-error", **changes
    ):
        output = Path(plan["output_root"])
        output.mkdir(mode=0o700)
        receipt = output / "receipt.json"
        receipt.write_text('{"fixture":"model-free","failure":"' + str(code) + '"}')
        values = dict(
            status="FAILED" if code else "SUCCESS",
            failure_code=code,
            error_fingerprint=content_hash(fingerprint) if code else None,
            receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),
            terminated=True,
            cleanup_verified=True,
            evidence_preserved=True,
            safety_verified=True,
            integrity_verified=True,
            ownership_verified=True,
        )
        return DevBuildCompletion(**(values | changes)), receipt

    return scope, approval, open_authority, plan, completion, clock, wall


def test_no_implicit_activation_or_requested_approval(case):
    scope, approval, _, _, _, _, _ = case
    with pytest.raises(ValueError, match="ACTIVATION"):
        BuildSessionAuthority(scope, approval)
    requested = approval.model_copy(update={"status": "REQUESTED"})
    with pytest.raises(ValueError, match="NOT_GRANTED"):
        BuildSessionAuthority(scope, requested, mode="DEV_TEST")
    assert not (Path(scope.test_root) / "build-session.sqlite").exists()


def test_retry_reuses_session_but_binds_each_changed_implementation(case, monkeypatch):
    _, _, open_authority, plan, finish, _, _ = case
    versions = iter(["1" * 64, "2" * 64])
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.build_session.implementation_hash", lambda: next(versions)
    )
    a = open_authority()
    try:
        one = plan()
        grant = a.reserve(one)
        grant.require(IntegrationAction.BUILD, content_hash(one))
        result, receipt = finish(one)
        state = a.settle(UUID(one["run_id"]), result, receipt)
        assert state.halted is None
        two = plan()
        a.reserve(two)
        assert (
            a.store.load().attempts[0].implementation_sha256
            != a.store.load().attempts[1].implementation_sha256
        )
        with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
            grant.require(IntegrationAction.BUILD, content_hash(two))
    finally:
        a.close()


def test_repeated_error_stops_after_second_failure(case):
    _, _, opening, plan, finish, _, _ = case
    a = opening()
    try:
        for _ in range(2):
            p = plan()
            a.reserve(p)
            result, receipt = finish(p)
            state = a.settle(UUID(p["run_id"]), result, receipt)
        assert state.halted == "REPEATED_ERROR"
        with pytest.raises(ValueError, match="HALTED"):
            a.reserve(plan())
        assert len(state.attempts) == 2
    finally:
        a.close()


def test_five_build_cumulative_budget_survives_resume(case):
    _, _, opening, plan, finish, _, _ = case
    for i in range(5):
        a = opening()
        try:
            p = plan()
            a.reserve(p)
            result, receipt = finish(p, fingerprint=str(i))
            a.settle(UUID(p["run_id"]), result, receipt)
        finally:
            a.close()
    a = opening()
    try:
        with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
            a.reserve(plan())
        assert len(a.store.load().attempts) == 5
    finally:
        a.close()


@pytest.mark.parametrize(
    "change",
    [
        dict(cleanup_verified=False),
        dict(safety_verified=False),
        dict(integrity_verified=False),
        dict(ownership_verified=False),
        dict(evidence_preserved=False),
        dict(terminated=False),
        dict(external_work=True),
    ],
)
def test_unsafe_result_never_retries(case, change):
    _, _, opening, plan, finish, _, _ = case
    a = opening()
    try:
        p = plan()
        a.reserve(p)
        result, receipt = finish(p, **change)
        assert (
            a.settle(UUID(p["run_id"]), result, receipt).halted
            == "SAFETY_OR_CLEANUP_OR_EVIDENCE_FAILED"
        )
        with pytest.raises(ValueError, match="HALTED"):
            a.reserve(plan())
    finally:
        a.close()


def test_unsettled_crash_blocks_resume_without_reset(case):
    _, _, opening, plan, _, _, _ = case
    a = opening()
    a.reserve(plan())
    a.close()
    a = opening()
    try:
        with pytest.raises(ValueError, match="UNSETTLED"):
            a.reserve(plan())
        assert len(a.store.load().attempts) == 1
    finally:
        a.close()


def test_session_time_and_boot_are_bounded(case):
    _, _, opening, plan, _, clock, _ = case
    a = opening()
    try:
        clock[0] += 3601
        with pytest.raises(ValueError, match="INSUFFICIENT_TIME"):
            a.reserve(plan())
        clock[0] = 1
        with pytest.raises(ValueError, match="CLOCK_CHANGED"):
            a.reserve(plan())
        assert not a.store.load().attempts
    finally:
        a.close()


def test_expiry_and_scope_changes_require_new_permission(case):
    scope, approval, opening, plan, _, _, wall = case
    a = opening()
    try:
        wall[0] = scope.expires_at
        with pytest.raises(ValueError, match="EXPIRED"):
            a.reserve(plan())
    finally:
        a.close()
    changed = scope.model_copy(update={"max_builds": 4})
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        BuildSessionAuthority(changed, approval, mode="DEV_TEST")


@pytest.mark.parametrize(
    "change",
    [
        dict(network="host"),
        dict(downloads=True),
        dict(max_containers=1),
        dict(build_seconds=601),
        dict(total_seconds=3601),
        dict(kind="EXECUTE_AGENT"),
        dict(base_image_id="sha256:" + "f" * 64),
    ],
)
def test_command_and_resource_scope_are_checked_before_reservation(case, change):
    _, _, opening, plan, _, _, _ = case
    a = opening()
    try:
        with pytest.raises(ValueError, match="SCOPE_EXCEEDED"):
            a.reserve(plan() | change)
        assert not a.store.load().attempts
    finally:
        a.close()


def test_copy_only_recipe_fix_allowed_payload_changes_block(case):
    scope, _, opening, plan, _, _, _ = case
    a = opening()
    recipe = Path(scope.context_root) / "Dockerfile.runtime"
    try:
        recipe.write_text(recipe.read_text() + "ENV FIXED_LOCAL_PATH=/work\n")
        a.reserve(plan())
    finally:
        a.close()


def test_payload_integrity_and_remote_from_cannot_be_repaired_away(case):
    scope, _, opening, plan, _, _, _ = case
    a = opening()
    payload = Path(scope.context_root) / "payload"
    original = payload.read_text()
    try:
        payload.write_text("changed")
        with pytest.raises(ValueError, match="PAYLOAD_CHANGED"):
            a.reserve(plan())
        payload.write_text(original)
        recipe = Path(scope.context_root) / "Dockerfile.runtime"
        recipe.write_text(recipe.read_text() + "FROM\tremote.example/forbidden\n")
        with pytest.raises(ValueError, match="COPY_ONLY"):
            a.reserve(plan())
    finally:
        a.close()


def test_receipt_tampering_blocks_further_execution(case):
    _, _, opening, plan, finish, _, _ = case
    a = opening()
    try:
        p = plan()
        a.reserve(p)
        result, receipt = finish(p)
        a.settle(UUID(p["run_id"]), result, receipt)
        receipt.write_text("tampered")
        with pytest.raises(ValueError, match="PRIOR_RECEIPT_CHANGED"):
            a.reserve(plan())
        assert a.store.load().halted == "PRIOR_RECEIPT_CHANGED"
    finally:
        a.close()


def test_mock_e2e_repairs_once_then_success_preserves_both_receipts(case):
    _, _, opening, plan, finish, _, _ = case
    a = opening()
    calls = []
    repairs = []

    def execute(p, approval, deadline):
        assert deadline > 0
        approval.require(IntegrationAction.BUILD, content_hash(p))
        calls.append(p)
        return finish(p, code="BUILDKIT_SESSION_UNAVAILABLE" if len(calls) == 1 else None)

    try:
        state = run_build_session(a, plan, execute, repairs.append, preflight=lambda: None)
        assert state.halted == "COMPLETED" and len(calls) == 2
        assert repairs == ["BUILDKIT_SESSION_UNAVAILABLE"]
        assert all((Path(p["output_root"]) / "receipt.json").is_file() for p in calls)
        assert a.store.load() == state
    finally:
        a.close()


def test_missing_session_backend_blocks_before_consuming_budget(case):
    _, _, opening, plan, _, _, _ = case
    a = opening()
    try:
        with pytest.raises(ValueError, match="BACKEND_NOT_READY"):
            run_build_session(
                a,
                plan,
                lambda *_: pytest.fail("must not build"),
                lambda _: None,
                preflight=lambda: require_local_session_backend(
                    session_active=False, local_base_verified=True, registry_deny_enforced=False
                ),
            )
        assert not a.store.load().attempts
    finally:
        a.close()


@pytest.mark.parametrize(
    "code",
    [
        "HOST_OOM_DETECTED",
        "HOST_MEMORY_CRITICAL",
        "HOST_OBSERVATION_GAP",
        "ARTIFACT_CHANGED",
        "UNKNOWN_FAILURE",
    ],
)
def test_nonrepairable_codes_halt_even_if_cleanup_succeeded(case, code):
    _, _, opening, plan, finish, _, _ = case
    a = opening()
    try:
        p = plan()
        a.reserve(p)
        result, receipt = finish(p, code=code)
        assert a.settle(UUID(p["run_id"]), result, receipt).halted == "NON_REPAIRABLE_FAILURE"
    finally:
        a.close()


def test_old_build_approval_cannot_open_session(case):
    scope, approval, _, _, _, _, _ = case
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        BuildSessionAuthority(
            scope, approval.model_copy(update={"action": IntegrationAction.BUILD}), mode="DEV_TEST"
        )


def test_concurrent_owner_cannot_reset_ledger(case):
    _, _, opening, plan, _, _, _ = case
    a = opening()
    try:
        a.reserve(plan())
        with pytest.raises(RuntimeError):
            opening()
        assert len(a.store.load().attempts) == 1
    finally:
        a.close()


def test_copy_from_flag_cannot_bypass_using_tabs(case):
    scope, _, opening, plan, _, _, _ = case
    a = opening()
    try:
        recipe = Path(scope.context_root) / "Dockerfile.runtime"
        recipe.write_text(recipe.read_text() + "COPY\t--from=remote.example/forbidden / /\n")
        with pytest.raises(ValueError, match="COPY_SOURCE_DENIED"):
            a.reserve(plan())
        assert not a.store.load().attempts
    finally:
        a.close()


def test_settlement_after_expiry_preserves_evidence_but_cannot_retry(case):
    scope, _, opening, plan, finish, _, wall = case
    a = opening()
    try:
        p = plan()
        a.reserve(p)
        result, receipt = finish(p)
        wall[0] = scope.expires_at + timedelta(seconds=1)
        state = a.settle(UUID(p["run_id"]), result, receipt)
        assert state.attempts[0].completion == result
        with pytest.raises(ValueError, match="EXPIRED"):
            a.reserve(plan())
    finally:
        a.close()


def test_existing_local_tag_plus_digest_keeps_identity(case):
    scope, _, opening, plan, _, _, _ = case
    image_id = "sha256:" + "a" * 64
    image = dict(
        Id=image_id,
        Descriptor={"digest": image_id},
        RepoDigests=["aah-px4-installed@" + image_id],
        RepoTags=["aah-px4-installed:existing-verified"],
    )
    reference = pinned_local_base_reference(image, image_id)
    assert reference == "aah-px4-installed:existing-verified@" + image_id
    a = opening()
    try:
        recipe = Path(scope.context_root) / "Dockerfile.runtime"
        recipe.write_text("FROM " + reference + "\nCOPY payload /payload\n")
        p = plan() | {"base_reference": reference}
        a.reserve(p).require(IntegrationAction.BUILD, content_hash(p))
    finally:
        a.close()


@pytest.mark.parametrize(
    "changed",
    [
        {"Descriptor": {"digest": "sha256:" + "f" * 64}},
        {"RepoTags": []},
        {"RepoTags": ["foreign.example/unsafe:tag"]},
    ],
)
def test_base_selection_never_falls_back_to_other_identity_or_registry(changed):
    image_id = "sha256:" + "a" * 64
    image = dict(
        Id=image_id,
        Descriptor={"digest": image_id},
        RepoDigests=["aah-px4-installed@" + image_id],
        RepoTags=["aah-px4-installed:verified"],
    )
    with pytest.raises(ValueError):
        pinned_local_base_reference(image | changed, image_id)


def test_late_success_is_preserved_but_not_accepted(case):
    _, _, opening, plan, finish, clock, _ = case
    a = opening()
    try:
        p = plan()
        a.reserve(p)
        bound = a.store.load().attempts[-1].deadline_monotonic
        clock[0] = bound + 1
        result, receipt = finish(p, code=None)
        state = a.settle(UUID(p["run_id"]), result, receipt)
        assert state.halted == "SESSION_OR_OPERATION_DEADLINE"
        assert state.attempts[-1].completion == result
    finally:
        a.close()
