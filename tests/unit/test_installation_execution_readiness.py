"""Batch/layout/resource boundaries; unit tests never invoke Docker or uv."""

from pathlib import Path

import pytest
from tests.fixtures.offline_installation_case import fixture_batches, write_batch_wheels
from tests.unit.test_environment_provisioning import environment_case as environment_case
from tests.unit.test_final_installation_policy import install_case as install_case
from tests.unit.test_final_installation_policy import plan as historical_plan
from tests.unit.test_offline_installation_executor import approve
from tests.unit.test_offline_installation_executor import execution_case as execution_case

from adaptive_agent_harness.analyzer.installation_resources import assess_installation_capacity
from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.installation_resources import InstallationHostCapacity
from adaptive_agent_harness.contracts.profiles import HardwareInfo, HostProfile
from adaptive_agent_harness.porting.installation_layout import derive_layouts, validate_batches
from adaptive_agent_harness.runtime.installation_files import (
    console_target,
    destination,
    launcher_body,
    strip_python_header,
    validate_console,
)


@pytest.fixture
def batch_case(install_case):
    managed, inputs, spec, runtime, libraries, sandbox = install_case
    spec = write_batch_wheels(inputs, spec)
    old = historical_plan(
        (managed, inputs, spec, runtime, libraries, sandbox), require_distinct_user_namespace=False
    )
    roots = {w.filename: inputs for w in spec.dependencies.wheels}
    return old, roots, derive_layouts(spec, roots), fixture_batches(old)


def test_39_wheels_two_closed_prefixes_and_bound_layout(batch_case):
    p, roots, layouts, batches = batch_case
    validate_batches(p, layouts, batches)
    assert [len(b.names) for b in batches] == [35, 4]
    assert len(layouts) == 39
    assert layouts[0].console_scripts[0].name == "fixture-command"
    assert any(f.destination == "share/fixture.txt" for f in layouts[0].files)
    from adaptive_agent_harness.porting.offline_installation import (
        SecureOfflineInstallationExecutor,
    )

    secure = SecureOfflineInstallationExecutor().prepare(p, wheel_roots=roots, batches=batches)
    assert len(secure.batches) == 2 and len(secure.layouts) == 39
    assert all(m.readonly for m in secure.mounts)
    assert (
        len([m for m in secure.mounts if m.destination.endswith(("batch-1.lock", "batch-2.lock"))])
        == 2
    )


@pytest.mark.parametrize("change", ["missing", "duplicate", "reverse", "lock", "command", "hash"])
def test_batch_tampering_fails_closed(batch_case, change):
    p, _, layouts, batches = batch_case
    if change == "missing":
        batches = batches[:1]
    elif change == "duplicate":
        batches = (batches[0], batches[1].model_copy(update={"names": batches[0].names}))
    elif change == "reverse":
        batches = (
            batches[1].model_copy(update={"index": 1}),
            batches[0].model_copy(update={"index": 2}),
        )
    elif change == "lock":
        batches = (batches[0].model_copy(update={"requirements_lock": "wrong"}), batches[1])
    elif change == "command":
        batches = (batches[0].model_copy(update={"argv": ("sh",)}), batches[1])
    else:
        layouts = (layouts[0].model_copy(update={"wheel_sha256": "a" * 64}), *layouts[1:])
    with pytest.raises(ValueError):
        validate_batches(p, layouts, batches)


def test_mutated_wheel_prevents_layout_derivation(batch_case):
    p, roots, _, _ = batch_case
    wheel = p.specification.dependencies.wheels[0]
    (roots[wheel.filename] / wheel.filename).write_bytes(b"changed")
    with pytest.raises(ValueError, match="HASH_CHANGED"):
        derive_layouts(p.specification, roots)


@pytest.mark.parametrize(
    "member",
    [
        "../evil",
        "/absolute",
        "x/../evil",
        "x.data/scripts/a",
        "fixture-1.data/data/bin/python",
        "fixture-1.data/scripts/python3",
        "sitecustomize.py",
        "fixture-1.data/purelib/usercustomize.py",
    ],
)
def test_relocation_cannot_escape_or_replace_runtime(member):
    with pytest.raises(ValueError):
        destination(member, "fixture-1", "fixture")


@pytest.mark.parametrize("value", ["os:system('x')", "os;evil:system", "os:system --arg", "../x:y"])
def test_console_entrypoint_is_metadata_not_command(value):
    with pytest.raises(ValueError):
        console_target(value)


def test_static_console_and_shebang_verification_never_imports():
    interpreter = "/private/venv/bin/python"
    body = ("#!" + interpreter + "\n" + launcher_body("does_not_exist", "main")).encode()
    validate_console(body, interpreter, "does_not_exist", "main")
    with pytest.raises(ValueError, match="CHANGED"):
        validate_console(body + b"evil()\n", interpreter, "does_not_exist", "main")
    with pytest.raises(ValueError):
        strip_python_header(b"#!/bin/python\n", interpreter)


def test_relocated_record_cannot_refer_to_other_wheel_or_external_file(tmp_path):
    # Importing trusted driver has no side effects or installed-package imports.
    from adaptive_agent_harness.runtime import installation_driver as driver
    from adaptive_agent_harness.runtime import installation_files

    driver.params = {"output_bytes": 1024**2, "interpreter": "/bare/python"}
    venv = tmp_path / "venv"
    info = venv / "lib/python3.12/site-packages/fixture-1.dist-info"
    info.mkdir(parents=True)
    record = info / "RECORD"
    (venv / "other").write_bytes(b"outside this Wheel")
    record.write_text("../../../other,,\n")
    layout = dict(
        files=[],
        console_scripts=[],
        dist_info=str(info.relative_to(venv)),
        record_destination=str(record.relative_to(venv)),
    )
    with pytest.raises(ValueError):
        driver.verify_installed(venv, {}, [layout], {}, vars(installation_files))


def capacity(total=8 * 1024**3, available=8 * 1024**3, docker=8 * 1024**3, disk=20 * 1024**3):
    host = HostProfile(hardware=HardwareInfo())
    host = host.model_copy(
        update={
            "hardware": host.hardware.model_copy(
                update={
                    "resources": host.hardware.resources.model_copy(
                        update={"ram_bytes": known(total, "fixture", evidence="MEASURED")}
                    )
                }
            )
        }
    )
    return InstallationHostCapacity(
        host=host,
        available_ram_bytes=known(available, "fixture"),
        docker_ram_bytes=known(docker, "fixture"),
        disk_free_bytes=known(disk, "fixture"),
        tmpfs_available=known(True, "fixture"),
        cgroup_memory_unlimited=known(True, "fixture"),
    )


@pytest.mark.parametrize("change", ["total", "available", "docker"])
def test_insufficient_memory_never_authorizes_install(change):
    c = capacity(**{change: 7 * 1024**3})
    assessment = assess_installation_capacity(c, ram_bytes=8 * 1024**3, output_bytes=4 * 1024**3)
    assert assessment.status == "BLOCKED" and assessment.reasons
    assert not assessment.installation_authorized
    assert assessment.persistent_candidate_status == "BLOCKED"


def test_free_disk_does_not_prove_quota_or_uid_access():
    c = capacity()
    a = assess_installation_capacity(c, ram_bytes=8 * 1024**3, output_bytes=4 * 1024**3)
    assert a.status == "CAPACITY_POSSIBLE"
    assert a.persistent_disk_space_sufficient
    assert a.persistent_candidate_status == "BLOCKED"
    assert len(a.persistent_blockers) == 3
    c = c.model_copy(
        update={
            "cgroup_memory_unlimited": known(False, "fixture"),
            "cgroup_memory_limit_bytes": known(1024**3, "fixture"),
        }
    )
    assert (
        assess_installation_capacity(c, ram_bytes=8 * 1024**3, output_bytes=4 * 1024**3).status
        == "BLOCKED"
    )


def test_layout_authority_and_output_permission_failure_roll_back(execution_case):
    e, p, _, roots, fake = execution_case
    p = e.prepare(p.installation, wheel_roots=roots)
    altered = p.model_copy(
        update={"layouts": (p.layouts[0].model_copy(update={"wheel_sha256": "a" * 64}),)}
    )
    with pytest.raises(ValueError, match="LAYOUT_CHANGED"):
        e.execute(altered, approve(altered), wheel_roots=roots)
    assert not fake.calls

    def deny(*args):
        raise PermissionError("must not leak content")

    e._stage = deny
    result = e.execute(p, approve(p), wheel_roots=roots)
    assert result.state == "FAILED" and result.staging_removed
    assert not fake.calls and not Path(p.installation.candidate_root).exists()


def test_prior_batch_mutation_is_not_accepted(tmp_path):
    from adaptive_agent_harness.runtime import installation_driver as driver

    driver.params = {"output_bytes": 1024**2, "interpreter": "/bare/python"}
    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "file").write_bytes(b"before")
    previous = driver.inventory(venv)
    (venv / "file").write_bytes(b"changed")
    with pytest.raises(ValueError, match="PREVIOUS_BATCH_FILE_CHANGED"):
        driver.verify_installed(venv, {}, [], previous, {})


def test_missing_memory_evidence_and_disk_headroom_are_unknown():
    from adaptive_agent_harness.contracts.base import Fact

    c = capacity().model_copy(update={"available_ram_bytes": Fact(), "disk_free_bytes": Fact()})
    a = assess_installation_capacity(c, ram_bytes=8 * 1024**3, output_bytes=4 * 1024**3)
    assert a.status == "UNKNOWN" and a.persistent_disk_space_sufficient is None
    assert not a.installation_authorized


def test_exact_long_path_trampoline_and_tampering():
    interpreter = "/private/venv/bin/python"
    prefix = ("#!/bin/sh\n" + "'''exec' '" + interpreter + '\' "$0" "$@"\n' + "' '''\n").encode()
    validate_console(
        prefix + launcher_body("missing", "main").encode(), interpreter, "missing", "main"
    )
    with pytest.raises(ValueError):
        strip_python_header(prefix.replace(b'"$@"', b'"$@"; evil'), interpreter)


def test_unapproved_pth_in_new_layout_is_still_blocked(install_case):
    from tests.fixtures.offline_installation_case import write_fixture_wheel

    managed, inputs, spec, runtime, libraries, sandbox = install_case
    # Artifact-only audit is distinct from policy acceptance; no exception is created.
    with pytest.raises(ValueError):
        write_fixture_wheel(inputs, spec, extra={"unapproved.pth": b"import arbitrary_code\n"})
    assert not list(managed.iterdir())


def test_porting_manager_preserves_exact_batch_contract(batch_case):
    from adaptive_agent_harness.porting.manager import PortingManager

    p, roots, _, batches = batch_case
    secure = PortingManager().prepare_secure_offline_installation(
        p, wheel_roots=roots, batches=batches
    )
    assert secure.batches == batches and len(secure.layouts) == 39
    assert secure.installation.specification.environment_id == p.specification.environment_id
