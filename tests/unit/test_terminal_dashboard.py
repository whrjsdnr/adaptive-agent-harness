"""Cell bounds, keyboard UX and approval boundaries; no Runtime execution."""

import json
from pathlib import Path

import pytest
from tests.unit import test_user_incubation as existing

from adaptive_agent_harness.orchestration import user_incubation as workflow
from adaptive_agent_harness.premium_console import Back, DashboardConsole, Quit
from adaptive_agent_harness.terminal_dashboard import (
    SIDEBAR,
    THEME,
    Canvas,
    View,
    cells,
    layout,
    mask,
    render,
    task_lines,
    wrap,
)
from adaptive_agent_harness.terminal_io import KeyBuffer, TerminalExit


class Terminal:
    def __init__(self, keys=(), size=(119, 35)):
        self.keys = iter(keys)
        self.dimensions = size
        self.frames = []

    def size(self):
        return self.dimensions

    def draw(self, frame):
        self.frames.append(frame)

    def key(self):
        return next(self.keys)


@pytest.mark.parametrize("size", [(191, 54), (135, 38), (119, 35), (79, 24)])
@pytest.mark.parametrize("section", range(9))
def test_all_sections_fit_terminal_cells(size, section):
    width, height = size
    snapshot = {"project": "드론 Agent Operations", "tasks": [], "recent": ["UNKNOWN"]}
    frame = render(width, height, snapshot, View(section=section, overview=False))
    assert len(frame.plain()) == height
    assert all(cells(row) == width for row in frame.plain())
    assert "AAH CONTROL CENTER" in frame.plain()[0]
    assert "q Quit" in frame.plain()[-1]
    regions = list(layout(width, height).values())
    for i, a in enumerate(regions):
        assert a.x >= 0 and a.x + a.width <= width
        assert a.y >= 0 and a.y + a.height < height
        for b in regions[i + 1 :]:
            assert (
                a.x + a.width <= b.x
                or b.x + b.width <= a.x
                or a.y + a.height <= b.y
                or b.y + b.height <= a.y
            )
    if width >= 112:
        assert all(cells(f"{i + 1:02}  {label}") <= 22 for i, label in enumerate(SIDEBAR))


def test_exact_palette_and_safe_unicode_wrapping():
    assert set(THEME.values()) == {
        "#0B1220",
        "#172438",
        "#28364B",
        "#52E0BD",
        "#F1F5F9",
        "#9FB1C8",
        "#F0B45A",
        "#F07878",
    }
    assert all(cells(line) <= 5 for line in wrap("드론 Agent e\u0301", 5))
    canvas = Canvas(10, 2)
    canvas.put(0, 0, "한\u0301글")
    assert cells(canvas.plain()[0]) == 10
    canvas.put(1, 1, "\x1b[2J\u202epayload")
    assert "\x1b" not in "".join(canvas.plain())
    assert "\u202e" not in "".join(canvas.plain())
    assert "38;2;" in canvas.ansi() and "48;2;" in canvas.ansi()


def test_fragmented_keys_and_utf8_and_escape():
    keys = KeyBuffer()
    keys.feed(b"\x1b[")
    assert keys.pop() is None
    keys.feed(b"A")
    assert keys.pop() == "UP"
    raw = "드".encode()
    keys.feed(raw[:1])
    assert keys.pop() is None
    keys.feed(raw[1:])
    assert keys.pop() == "드"
    keys.feed(b"\x1b")
    assert keys.pop(escape_expired=True) == "ESC"


def test_bracketed_paste_does_not_submit_or_invoke_menu_actions():
    keys = KeyBuffer()
    keys.feed(b"\x1b[200~q\napprove sha\x1b[201~")
    assert keys.pop() == "PASTE:q approve sha"
    ui = DashboardConsole(Terminal(["PASTE:q", "q"]))
    with pytest.raises(Quit):
        ui.choose("Control Center", ["first"])
    keys.feed(b"\x1b[200~unfinished\x03")
    assert keys.pop() == "INTERRUPT"
    with pytest.raises(ValueError, match="TERMINAL_INPUT_LIMIT"):
        keys.feed(b"a" * 65537)
    assert not keys.pending


@pytest.mark.parametrize("number", range(1, 10))
def test_all_nine_menu_routes_use_original_indices(number):
    ui = DashboardConsole(Terminal([str(number), "ENTER"]))
    assert ui.choose("Control Center", [str(n) for n in range(1, 10)]) == number


def test_arrow_navigation_help_focus_and_search():
    ui = DashboardConsole(Terminal(["DOWN", "ENTER"]))
    assert ui.choose("Control Center", ["one", "two"]) == 2
    ui = DashboardConsole(Terminal(["?", "PGDN", "ESC", "/", "H", "a", "r", "d", "ENTER", "ENTER"]))
    assert ui.choose("Control Center", ["Agent", "Hardware"]) == 2
    assert not ui.screen.help
    assert any(frame.main_scroll_max >= 0 for frame in ui.terminal.frames)
    ui = DashboardConsole(Terminal(["TAB", "TAB", "DOWN", "ESC"]))
    assert ui.choose("Actions", ["one"]) is None
    assert ui.screen.focus == 2


def test_search_matches_visible_english_names_and_empty_results_are_explicit():
    from adaptive_agent_harness.project_console import MENUS

    ui = DashboardConsole(Terminal(["/", "PASTE:Projects", "ENTER", "ENTER"]))
    assert ui.choose("Control Center", list(MENUS)) == 1
    ui = DashboardConsole(Terminal(["/", "PASTE:zzzz", "ENTER", "ENTER", "q"]))
    with pytest.raises(Quit):
        ui.choose("Control Center", list(MENUS))
    assert ui.screen.body["matches"] == 0


def test_long_menu_selection_is_visible_and_review_scroll_is_bounded():
    ui = DashboardConsole(Terminal(["PGDN", "PGDN", "ENTER"], (79, 24)))
    assert ui.choose("Actions", ["A field " + str(i) for i in range(30)]) == 11
    assert any("> 11." in line for line in ui.terminal.frames[-1].plain())
    ui = DashboardConsole(Terminal(["PGDN", "ESC"], (79, 24)))
    ui.show({"purpose": "review", "sha256": "a" * 64, "fields": list(range(90))})
    with pytest.raises(Back):
        ui.prompt("approve " + "a" * 64)
    assert ui.screen.scroll > 0


def test_approval_modal_exposes_complete_sha_on_an_80_column_terminal():
    digest = "abcd" * 16
    view = View(prompt="approve " + digest, body={"purpose": "UI TEST ONLY", "network": "none"})
    frame = render(79, 24, {}, view)
    assert any(digest in line for line in frame.plain())
    assert "Enter alone denies" in "\n".join(frame.plain())
    assert all(cells(row) == 79 for row in frame.plain())


def test_editable_form_keys_are_not_global_shortcuts():
    ui = DashboardConsole(Terminal(["/", "q", "a", "LEFT", "BACKSPACE", "X", "END", "ENTER"]))
    assert ui.prompt("Path") == "/Xa"
    ui = DashboardConsole(Terminal(["PASTE:/tmp/input\nq", "ENTER"]))
    assert "q" in ui.prompt("Path")
    ui = DashboardConsole(Terminal(["ESC"]))
    with pytest.raises(Back):
        ui.prompt("Input")


def test_presentation_masks_all_regions_and_prevents_hidden_approval():
    ui = DashboardConsole(Terminal(), presentation=True)
    ui.snapshot = {
        "project": "alice@example.com /home/alice/private/project",
        "source": "/tmp/private/input",
        "recent": ["token sk-abcdefghijkl12345"],
    }
    ui.screen.body = {
        "path": "/home/alice/private",
        "api_key": "not-for-screen",
        "sha256": "a" * 64,
    }
    ui.draw()
    text = "\n".join(ui.terminal.frames[-1].plain())
    for secret in (
        "alice@example.com",
        "/home/alice",
        "/tmp/private",
        "not-for-screen",
        "sk-abcdefghijkl12345",
    ):
        assert secret not in text
    with pytest.raises(ValueError, match="PRESENTATION_APPROVAL_REQUIRES_PRIVATE_MODE"):
        ui.prompt("approve " + "a" * 64)
    ui.screen.presentation = False
    with pytest.raises(ValueError, match="APPROVAL_REVIEW_CONTAINS_HIDDEN_CONTENT"):
        ui.prompt("approve " + "a" * 64)
    assert (
        mask({"credential_content_approval": {"scope": "exact environment"}})[
            "credential_content_approval"
        ]["scope"]
        == "exact environment"
    )


def test_unknown_progress_never_has_a_percent_or_running_claim():
    lines = task_lines(
        [
            {
                "task_id": "one",
                "label": "Unknown amount",
                "recorded_status": "RUNNING",
                "percent": None,
                "completion_condition": "Receipt verified",
            }
        ],
        23,
    )
    text = "\n".join(line for line, _ in lines)
    assert "Indeterminate" in text and "%" not in text
    assert all(cells(line) <= 23 for line, _ in lines)
    assert "actual liveness" not in text


def test_idle_frames_are_not_repainted():
    ui = DashboardConsole(Terminal())
    ui.draw()
    ui.draw()
    assert len(ui.terminal.frames) == 1
    ui.terminal.dimensions = (79, 24)
    ui.draw()
    assert len(ui.terminal.frames) == 2


def test_latest_workflow_is_visible_first_with_children_and_prior_failures_preserved():
    tasks = [
        {"task_id": "old", "label": "Previous failed workflow", "status": "FAILED"},
        {"task_id": "old-child", "parent_task_id": "old", "label": "Previous failure"},
        {"task_id": "new", "label": "Latest workflow", "status": "BLOCKED"},
        {"task_id": "new-child", "parent_task_id": "new", "label": "Actual backend"},
    ]
    text = "\n".join(line for line, _ in task_lines(tasks, 50))
    assert text.index("Latest workflow") < text.index("Actual backend")
    assert text.index("Actual backend") < text.index("Previous failed workflow")
    assert "Previous failure" in text and "FAILED" in text
    assert tasks[0]["task_id"] == "old"


def test_os_termination_is_not_swallowed_by_ui_error_handling():
    terminal = Terminal(["1", "ENTER"])
    ui = DashboardConsole(terminal)

    def terminated(_):
        raise TerminalExit(143)

    ui.menu = terminated
    with pytest.raises(TerminalExit):
        ui.run()


@pytest.fixture
def project(container_inputs, tmp_path):
    return existing.project.__wrapped__(container_inputs, tmp_path)


def test_dashboard_forms_reuse_real_static_generator(project, monkeypatch):
    path, request, hardware, host = project
    workflow.register_agent(path, request)
    workflow.register_hardware(path, hardware)
    monkeypatch.setattr(workflow, "local_profile", lambda: host)
    source_before = Path(request.source_root, "app.py").read_bytes()
    terminal = Terminal(["ENTER", "ENTER", "0"])
    ui = DashboardConsole(terminal, path)
    ui.onboarding("harness", "generate")
    state = workflow.load_project(path)
    assert Path(state.harness.package_directory, "Dockerfile").is_file()
    assert Path(request.source_root, "app.py").read_bytes() == source_before
    assert state.execution_authority is False
    assert terminal.frames
    assert json.loads(json.dumps(ui.screen.body))["data"]["resources_enforced"] is False
