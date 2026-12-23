"""Publisher spelling changes do not bypass real dependency or archive differences."""

import json

import pytest
from scripts import drone_wheel_review as dr


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ('sphinx_rtd_theme; extra == "dev"', "sphinx-rtd-theme ; extra == 'dev'"),
        (
            'colorama; os_name == "nt" and extra == "dev"',
            "colorama ; (os_name == 'nt') and extra == 'dev'",
        ),
        (
            'pkg[b_a]>=1,<2; python_version < "3.13" and os_name == "nt"',
            'PKG[b-a]<2,>=1; (os_name == "nt" and python_version < "3.13")',
        ),
        (
            'pkg; os_name == "nt" or (extra == "a" and extra == "b")',
            'pkg; (extra == "b" and extra == "a") or os_name == "nt"',
        ),
    ],
)
def test_equivalent_requirements(left, right):
    assert dr.requirement_key(left) == dr.requirement_key(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("pkg>=1", "pkg>=2"),
        ("pkg[x]", "pkg[y]"),
        ('pkg; os_name == "nt" and extra == "dev"', 'pkg; os_name == "nt" or extra == "dev"'),
        (
            'pkg; (os_name == "nt" or extra == "a") and extra == "b"',
            'pkg; os_name == "nt" or (extra == "a" and extra == "b")',
        ),
        ("pkg @ https://example.invalid/a", "pkg @ https://example.invalid/b"),
    ],
)
def test_actual_changes_remain_different(left, right):
    assert dr.requirement_key(left) != dr.requirement_key(right)


def test_real_graph_change_is_blocked_and_never_adds_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "PRIOR", tmp_path)
    (tmp_path / "all-candidates.json").write_text(
        json.dumps(
            {
                "packages": [
                    {"name": "tiny", "requires_dist": ["dependency<2"], "requires_python": ">=3.9"}
                ]
            }
        )
    )
    report = {
        "artifact": {"name": "tiny"},
        "requirements": ["dependency>=2"],
        "requires_python": ">=3.9",
        "policy_findings": [],
        "static_artifact_verified": True,
    }
    with pytest.raises(ValueError, match="GRAPH_CHANGED"):
        dr.verify_publisher_binding(report)
    dr.verify_publisher_binding(report, diagnostic_only=True)
    assert report["policy_findings"] == ["PUBLISHER_METADATA_GRAPH_DIFFERENCE"]
    assert not report["static_artifact_verified"]
    assert not report["publisher_metadata_comparison"]["installation_authorized"]
    assert report["requirements"] == ["dependency>=2"]
