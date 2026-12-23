"""Static planning tests; no network, Docker, uv, startup hooks or package imports."""

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_environment_provisioning import environment_case as environment_case
from tests.unit.test_final_installation_policy import install_case as install_case
from tests.unit.test_final_installation_policy import plan as old_plan

from adaptive_agent_harness.contracts import ResourceLimits
from adaptive_agent_harness.contracts.base import Fact, content_hash, known
from adaptive_agent_harness.contracts.environment import DependencyResolution, WheelArtifact
from adaptive_agent_harness.contracts.installation import StartupDiagnosticBinding
from adaptive_agent_harness.contracts.installation_review import CredentialApprovalCandidate
from adaptive_agent_harness.contracts.wheel_policy import CredentialContentReview
from adaptive_agent_harness.porting.dependencies import inspect_wheel
from adaptive_agent_harness.porting.installation_review import InstallationReviewPlanner
from adaptive_agent_harness.porting.wheel_policy import credential_matches, credential_scanner_hash


def sha(b):
    return hashlib.sha256(b).hexdigest()


def wheel(root, name, requires=(), *, body=b"# inert fixture\n", hook=False):
    filename = name.replace("-", "_") + "-1.0-py3-none-any.whl"
    meta = (
        f"Name: {name}\nVersion: 1.0\nRequires-Python: >=3.12\n"
        + "".join(f"Requires-Dist: {r}\n" for r in requires)
    ).encode()
    base = name.replace("-", "_")
    with zipfile.ZipFile(root / filename, "w") as z:
        z.writestr(base + "/__init__.py", body)
        z.writestr(base + "-1.0.dist-info/METADATA", meta)
        z.writestr(base + "-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        if hook:
            z.writestr("inert.pth", "import never_execute_fixture\n")
    raw = (root / filename).read_bytes()
    return WheelArtifact(
        name=name,
        version="1.0",
        filename=filename,
        size_bytes=len(raw),
        sha256=sha(raw),
        metadata_sha256=sha(meta),
    )


@pytest.fixture
def reviewed_graph(install_case):
    managed, inputs, spec, runtime, libraries, sandbox = install_case
    # A startup-hook distribution is required by middle, which is required by app.
    pins = (
        wheel(inputs, "base"),
        wheel(inputs, "hook", ("base>=1",), hook=True),
        wheel(inputs, "middle", ("hook>=1",)),
        wheel(inputs, "app", ("middle>=1",)),
        wheel(inputs, "unrelated", ("base>=1",)),
    )
    spec = spec.model_copy(update={"dependencies": DependencyResolution(wheels=pins)})
    plan = old_plan(
        (managed, inputs, spec, runtime, libraries, sandbox), require_distinct_user_namespace=False
    )
    roots = {w.filename: inputs for w in pins}
    planner = InstallationReviewPlanner()
    reviews, status, reasons, graph = planner.wheels(spec, roots)
    assert status == "SATISFIABLE" and not reasons
    return planner, plan, reviews, graph


def test_all_wheels_in_prefix_closed_batches_and_fixed_commands(reviewed_graph):
    planner, plan, reviews, graph = reviewed_graph
    batches = planner.batches(plan, reviews, graph)
    assert set(batches[0].names) == {"base", "unrelated"}
    assert set(batches[1].names) == {"hook", "middle", "app"}
    assert sum(len(b.names) for b in batches) == len(plan.specification.dependencies.wheels)
    for b in batches:
        assert not b.execution_authorized
        assert all(
            f in b.argv
            for f in ["--offline", "--no-index", "--no-build", "--require-hashes", "--no-deps"]
        )
        assert all(n + "==1.0 --hash=sha256:" in b.requirements_lock for n in b.names)


@pytest.mark.parametrize("change", ["graph", "missing", "hash"])
def test_batch_omission_or_tampering_rejected(reviewed_graph, change):
    planner, plan, reviews, graph = reviewed_graph
    if change == "graph":
        graph = graph | {"app": ()}
    elif change == "missing":
        reviews = reviews[:-1]
    else:
        r = reviews[0]
        reviews = (
            r.model_copy(update={"wheel": r.wheel.model_copy(update={"sha256": "a" * 64})}),
            *reviews[1:],
        )
    with pytest.raises(ValueError):
        planner.batches(plan, reviews, graph)


def test_cycle_not_split_across_dependency_prefixes(install_case):
    managed, inputs, spec, runtime, libraries, sandbox = install_case
    pins = (wheel(inputs, "left", ("right",)), wheel(inputs, "right", ("left",)))
    spec = spec.model_copy(update={"dependencies": DependencyResolution(wheels=pins)})
    p = old_plan(
        (managed, inputs, spec, runtime, libraries, sandbox), require_distinct_user_namespace=False
    )
    planner = InstallationReviewPlanner()
    rows, status, _, graph = planner.wheels(spec, {w.filename: inputs for w in pins})
    assert status == "SATISFIABLE"
    assert len(planner.batches(p, rows, graph)) == 1


@pytest.mark.parametrize(
    "requirement,status",
    [
        ("base>=2", "CONFLICT"),
        ('absent; sys_platform == "linux"', "CONFLICT"),
        ('absent; sys_platform == "win32"', "SATISFIABLE"),
        ('absent; extra == "unused"', "SATISFIABLE"),
    ],
)
def test_actual_metadata_bounds_and_markers(install_case, requirement, status):
    _, inputs, spec, *_ = install_case
    pins = (wheel(inputs, "base"), wheel(inputs, "app", (requirement,)))
    spec = spec.model_copy(update={"dependencies": DependencyResolution(wheels=pins)})
    assert InstallationReviewPlanner().wheels(spec, {w.filename: inputs for w in pins})[1] == status


def test_selected_extra_is_not_dropped(install_case):
    _, inputs, spec, *_ = install_case
    pins = (wheel(inputs, "app", ('absent; extra == "enabled"',)),)
    spec = spec.model_copy(
        update={
            "dependencies": DependencyResolution(wheels=pins, selected_extras={"app": ("enabled",)})
        }
    )
    assert (
        InstallationReviewPlanner().wheels(spec, {w.filename: inputs for w in pins})[1]
        == "CONFLICT"
    )


def test_declared_capacity_is_estimate_and_unknowns_stay_null(reviewed_graph):
    planner, _, rows, _ = reviewed_graph
    capacity = planner.capacity(
        rows,
        fixture_scaffold_bytes=known(123, "inert fixture inventory", evidence="MEASURED"),
        original_output_bytes=1,
    )
    assert not capacity.original_output_sufficient
    assert capacity.proposed_tmpfs_bytes >= capacity.estimated_minimum_output_bytes
    assert capacity.minimum_installer_ram_budget_bytes == 2 * capacity.proposed_tmpfs_bytes
    assert not capacity.guaranteed_sufficient
    assert (
        capacity.installed_soc_bytes.value is None
        and capacity.installer_peak_ram_bytes.value is None
    )
    unknown = planner.capacity(rows, fixture_scaffold_bytes=Fact[int](), original_output_bytes=1)
    assert unknown.fixture_scaffold_bytes.value is None


def test_installer_memory_separate_from_agent_and_legacy_hash_preserved(install_case):
    p = old_plan(install_case, require_distinct_user_namespace=False)
    assert "installer_resource_limits" not in p.model_dump(mode="json")
    before = p.specification.model_dump_json()
    proposed = ResourceLimits(cpu_cores=p.sandbox.cpu_cores, ram_bytes=8 * 1024**3)
    raw = p.model_dump(mode="json")
    raw["installer_resource_limits"] = proposed.model_dump(mode="json")
    raw["sandbox"]["ram_bytes"] = 8 * 1024**3
    new = type(p).model_validate(raw)
    assert new.specification.model_dump_json() == before
    assert new.specification.resource_limits.ram_bytes != new.sandbox.ram_bytes
    assert content_hash(new.model_dump(mode="json")) != content_hash(p.model_dump(mode="json"))
    raw.pop("installer_resource_limits")
    with pytest.raises(ValidationError):
        type(p).model_validate(raw)


@pytest.fixture
def credential_review_case(install_case):
    _, inputs, spec, *_ = install_case
    body = ("fixture_html = 'sk-" + "f" * 28 + "'\n").encode()
    w = wheel(inputs, "render", body=body)
    spec = spec.model_copy(update={"dependencies": DependencyResolution(wheels=(w,))})
    review = CredentialContentReview(
        distribution=w.name,
        version=w.version,
        wheel_sha256=w.sha256,
        member="render/__init__.py",
        member_sha256=sha(body),
        scanner_sha256=credential_scanner_hash(),
        matches=credential_matches(body),
        classification="FALSE_POSITIVE",
        rationale="Inert synthetic rendering string",
        evidence_reference="fixture:review",
    )
    return spec, inputs, review


def test_candidate_is_not_an_approval(credential_review_case):
    spec, inputs, r = credential_review_case
    c = InstallationReviewPlanner().credential_candidate(
        spec, r, wheel_root=inputs, installation_context_sha256="a" * 64
    )
    assert isinstance(c, CredentialApprovalCandidate) and not c.installation_authorized
    assert c.review_sha256 == content_hash(r.model_dump(mode="json"))
    with pytest.raises(ValueError):
        inspect_wheel(inputs, spec.dependencies.wheels[0].filename, credential_reviews=(r,))
    changed = spec.model_copy(update={"target_sha256": "b" * 64})
    c2 = InstallationReviewPlanner().credential_candidate(
        changed, r, wheel_root=inputs, installation_context_sha256="c" * 64
    )
    assert (
        c.environment_sha256 != c2.environment_sha256
        and c.installation_context_sha256 != c2.installation_context_sha256
    )


@pytest.mark.parametrize(
    "mutation", ["UNKNOWN", "CONFIRMED_SECRET", "hash", "rule", "scanner", "wheel"]
)
def test_credential_candidate_exact_bindings(credential_review_case, mutation):
    spec, inputs, r = credential_review_case
    if mutation in ("UNKNOWN", "CONFIRMED_SECRET"):
        r = r.model_copy(update={"classification": mutation})
    elif mutation == "hash":
        r = r.model_copy(update={"member_sha256": "b" * 64})
    elif mutation == "scanner":
        r = r.model_copy(update={"scanner_sha256": "b" * 64})
    elif mutation == "rule":
        r = r.model_copy(
            update={
                "matches": (r.matches[0].model_copy(update={"rule_id": "credential-pattern-0"}),)
            }
        )
    else:
        (inputs / spec.dependencies.wheels[0].filename).write_bytes(b"tampered")
    with pytest.raises(ValueError):
        InstallationReviewPlanner().credential_candidate(
            spec, r, wheel_root=inputs, installation_context_sha256="a" * 64
        )


def test_past_pth_pass_never_authorizes_final_startup(install_case, tmp_path, monkeypatch):
    p = old_plan(install_case, require_distinct_user_namespace=False)
    files = {}
    for name in ("review", "receipt", "report"):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps({"fixture": name}))
        files[str(path)] = sha(path.read_bytes())
    hashes = list(files.values())
    d = StartupDiagnosticBinding(
        review_sha256=hashes[0],
        receipt_sha256=hashes[1],
        report_sha256=hashes[2],
        runtime_sha256="c" * 64,
        runtime_manifest_sha256=p.runtime_manifest_sha256,
        libraries_manifest_sha256=p.libraries_manifest_sha256,
        wheel_sha256=p.specification.dependencies.wheels[0].sha256,
        pth_sha256="b" * 64,
        image_id=p.sandbox.image_id,
        evidence_files=files,
        user_namespace="SHARED",
    )
    monkeypatch.setattr(
        "adaptive_agent_harness.porting.wheel_policy.bind_startup_diagnostic",
        lambda *args, **kwargs: d,
    )
    planner = InstallationReviewPlanner()
    c = planner.pth_candidate(p, d, installation_context_sha256="a" * 64)
    assert c.matching_input_hashes and not c.installation_authorized and c.context_differences
    assert c.applicable_scope == "HISTORICAL_EXPLICIT_SITE_ADDSITEDIR_ONLY"
    Path(next(iter(files))).write_text("tampered receipt")
    with pytest.raises(ValueError, match="EVIDENCE_CHANGED"):
        planner.pth_candidate(p, d, installation_context_sha256="a" * 64)
