"""Pinned static platform evidence never executes or patches an Agent."""

import pytest

from adaptive_agent_harness.analyzer.agent import AgentAnalyzer, AnalysisError


def test_cpu_entrypoint_and_mps_module_are_separate(tmp_path):
    (tmp_path / "app.py").write_text(
        'raise RuntimeError("never execute")\n'
        'parser.add_argument("--device", default="cpu")\n'
        '# model.predict(device="mps")\n'
    )
    (tmp_path / "gui.py").write_text(
        'model.predict(device="mps")\nimport AppKit\npath="/Users/private/model.pt"\n'
    )
    analyzer = AgentAnalyzer()
    agent = analyzer.analyze(tmp_path)
    report = analyzer.inspect_platform_constraints(agent, target_os="linux")
    assert {r["rule"] for r in report["findings"]} == {
        "MPS_DEVICE_LITERAL",
        "DARWIN_IMPORT",
        "MACOS_ABSOLUTE_PATH",
    }
    assert all(r["file"] == "gui.py" for r in report["findings"])
    assert report["cpu_cli_declarations"] == [{"file": "app.py", "line": 2, "device": "cpu"}]
    assert not report["runtime_verified"] and not report["execution_authority"]
    assert "/Users/private" not in str(report)
    assert not analyzer.inspect_platform_constraints(agent, target_os="darwin")["findings"]


@pytest.mark.parametrize("replacement", ["changed", "symlink"])
def test_source_change_or_link_rejected(tmp_path, replacement):
    path = tmp_path / "main.py"
    path.write_text('print("original")')
    analyzer = AgentAnalyzer()
    agent = analyzer.analyze(tmp_path)
    if replacement == "changed":
        path.write_text('print("changed")')
    else:
        path.rename(tmp_path / "original.py")
        path.symlink_to(tmp_path / "original.py")
    with pytest.raises((ValueError, AnalysisError)):
        analyzer.inspect_platform_constraints(agent, target_os="linux")


@pytest.mark.parametrize(
    "source", ['print("small")', "import cv2\ncv2.createBackgroundSubtractorMOG2()"]
)
def test_no_markers_is_not_runtime_compatibility(tmp_path, source):
    (tmp_path / "main.py").write_text(source)
    analyzer = AgentAnalyzer()
    report = analyzer.inspect_platform_constraints(analyzer.analyze(tmp_path), target_os="linux")
    assert report["findings"] == []
    assert report["classification"] == "BLOCKED_UNKNOWN"
    assert report["runtime_verified"] is False
