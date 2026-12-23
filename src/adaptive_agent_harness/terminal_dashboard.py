"""Terminal-only presentation primitives. No Backend calls or execution authority."""

import json
import re
import unicodedata
from dataclasses import dataclass, field

from adaptive_agent_harness.llm.privacy import redact

THEME = {
    "background": "#0B1220",
    "panel": "#172438",
    "border": "#28364B",
    "primary": "#52E0BD",
    "text": "#F1F5F9",
    "secondary": "#9FB1C8",
    "warning": "#F0B45A",
    "error": "#F07878",
}
SECTIONS = (
    "Projects",
    "Agent & Harness",
    "Hardware Profile",
    "Harness & Adaptation",
    "Simulation & Runtime",
    "Benchmark",
    "Activity & Logs",
    "Evidence",
    "Security & Approval",
)
SIDEBAR = (
    "Projects",
    "Agent & Harness",
    "Hardware Profile",
    "Harness / Adapt",
    "Simulation / Run",
    "Benchmark",
    "Activity & Logs",
    "Evidence",
    "Security / Review",
)


def clean(value: object, presentation: bool = False) -> str:
    text = redact(str(value), include_paths=presentation)
    if presentation:
        text = re.sub(
            r"(?:[A-Za-z]:[\\/]|/)(?:[^\s\"'<>:]+[/\\])+[^\s\"'<>:,]*", "[PRIVATE PATH]", text
        )
    return "".join(c for c in text if not unicodedata.category(c).startswith("C") or c == "\n")


def mask(value: object, presentation: bool = False) -> object:
    if isinstance(value, dict):
        return {
            str(k): "[REDACTED]"
            if re.fullmatch(
                r"password|secret|api.?key|access.?token|refresh.?token|authorization|credentials",
                str(k),
                re.I,
            )
            else mask(v, presentation)
            for k, v in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [mask(v, presentation) for v in value]
    return clean(value, presentation) if isinstance(value, str) else value


def cells(text: str) -> int:
    return sum(
        0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text
    )


def fit(text: str, width: int) -> str:
    result, used = "", 0
    for c in text:
        size = cells(c)
        if used + size > width:
            break
        result += c
        used += size
    return result


def wrap(text: str, width: int) -> list[str]:
    """Cell-aware hard wrapping preserves full SHA/argv strings, without ellipses."""
    width = max(2, width)
    output = []
    for source in text.split("\n"):
        line = ""
        for c in source:
            if cells(line + c) > width:
                output.append(line)
                line = ""
            line += c
        output.append(line)
    return output


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int


@dataclass
class Canvas:
    width: int
    height: int
    rows: list = field(init=False)
    main_scroll_max: int = 0
    activity_scroll_max: int = 0

    def __post_init__(self):
        self.rows = [
            [(" ", "text", "background") for _ in range(self.width)] for _ in range(self.height)
        ]

    def put(self, x: int, y: int, text: str, fg="text", bg="background", width=None):
        if not 0 <= y < self.height:
            return
        limit = min(self.width, x + (width if width is not None else self.width))
        for c in clean(text):
            size = cells(c)
            if c == "\n" or x < 0 or x + size > limit:
                break
            if size == 0:
                previous = x - 1
                while previous >= 0 and self.rows[y][previous] is None:
                    previous -= 1
                if previous >= 0:
                    old, a, b = self.rows[y][previous]
                    self.rows[y][previous] = (old + c, a, b)
                continue
            self.rows[y][x] = (c, fg, bg)
            if size == 2:
                self.rows[y][x + 1] = None
            x += size

    def panel(self, r: Rect, title: str, focused=False):
        for y in range(r.y, min(self.height, r.y + r.height)):
            self.put(r.x, y, " " * r.width, bg="panel", width=r.width)
        self.put(r.x + 1, r.y, title, "primary" if focused else "secondary", "panel", r.width - 2)
        if r.height > 1:
            self.put(r.x + 1, r.y + 1, "─" * (r.width - 2), "border", "panel", r.width - 2)

    def plain(self) -> list[str]:
        return ["".join(c[0] for c in row if c is not None) for row in self.rows]

    def ansi(self) -> str:
        output = []
        for y, row in enumerate(self.rows, 1):
            output.append(f"\x1b[{y};1H")
            style = None
            for cell in row:
                if cell is None:
                    continue
                c, fg, bg = cell
                if style != (fg, bg):

                    def rgb(name):
                        h = THEME[name].lstrip("#")
                        return ";".join(str(int(h[i : i + 2], 16)) for i in (0, 2, 4))

                    output.append(f"\x1b[38;2;{rgb(fg)};48;2;{rgb(bg)}m")
                    style = fg, bg
                output.append(c)
        return "".join(output) + "\x1b[0m"


@dataclass
class View:
    section: int = 0
    overview: bool = True
    focus: int = 0
    title: str = "Overview"
    options: list[str] = field(default_factory=list)
    selected: int = 0
    body: object = None
    scroll: int = 0
    activity_scroll: int = 0
    presentation: bool = False
    help: bool = False
    query: str = ""
    prompt: str | None = None
    entry: str = ""
    notice: str = "Checkpoint only · current liveness UNKNOWN"


def layout(width: int, height: int) -> dict[str, Rect]:
    if width < 40 or height < 12:
        return {"main": Rect(0, 2, width, max(2, height - 3))}
    if width < 112:
        return {
            "main": Rect(1, 4, width - 2, height - 11),
            "activity": Rect(1, height - 6, width - 2, 5),
        }
    return {
        "sidebar": Rect(1, 3, 24, height - 4),
        "main": Rect(26, 3, width - 55, height - 4),
        "activity": Rect(width - 28, 3, 27, height - 4),
    }


def preview(snapshot: dict, section: int, overview: bool) -> list[str]:
    summary = [
        "PROJECT SUMMARY",
        snapshot.get("project", "No project selected"),
        "",
        "AGENT                 " + snapshot.get("agent", "UNKNOWN"),
        "HARNESS               " + snapshot.get("harness", "UNKNOWN"),
        "RUNTIME               " + snapshot.get("runtime", "UNKNOWN"),
        snapshot.get("adaptation", "Adaptation evidence UNKNOWN"),
        "",
        "RESOURCE SUMMARY · target declaration",
        *snapshot.get("resources", ["CPU / RAM / Architecture: UNKNOWN"]),
    ]
    compatibility = [
        "COMPATIBILITY · static evidence",
        *[f"{k}: {v}" for k, v in snapshot.get("compatibility", {}).items()],
    ]
    if overview:
        return [
            "OPERATIONS OVERVIEW",
            "",
            *summary,
            "",
            "RECENT ACTIVITY",
            *snapshot.get("recent", ["No recorded activity"]),
            "",
            "Enter opens selected section. No action runs automatically.",
        ]
    if section == 0:
        return [
            "PROJECTS",
            "",
            *summary,
            "",
            "Agent source: " + snapshot.get("source", "UNKNOWN"),
            "Last runtime: UNKNOWN",
            "",
            "Enter to create or select a project",
        ]
    if section in (1, 3):
        return [
            SECTIONS[section].upper(),
            "",
            "Agent: " + snapshot.get("agent", "UNKNOWN"),
            "Harness: " + snapshot.get("harness", "UNKNOWN"),
            "",
            *compatibility,
            "",
            "Dependency status: " + snapshot.get("dependency", "UNKNOWN"),
            snapshot.get("adaptation", "Adaptation evidence UNKNOWN"),
            "Manifest: " + snapshot.get("manifest", "UNKNOWN"),
            "",
            "Static preparation is separate from Runtime success.",
        ]
    if section == 2:
        return [
            "HARDWARE PROFILE",
            "",
            *snapshot.get("resources", ["UNKNOWN"]),
            "",
            "Sensor / ROS 2 / DDS",
            *snapshot.get("sensors", ["UNKNOWN"]),
            "",
            "Device verification: UNKNOWN",
        ]
    if section == 4:
        return [
            "SIMULATION & RUNTIME",
            "",
            "Runtime        UNKNOWN",
            "Gazebo         UNKNOWN",
            "ROS 2          UNKNOWN",
            "",
            "CPU / RAM      UNKNOWN",
            "FPS / Latency  UNKNOWN",
            "Scheduler      recorded checkpoints only",
            "Stop / Cleanup UNKNOWN",
            "",
            "Enter for existing review, execution and Stop actions.",
            "Every Live action requires fresh exact approval.",
        ]
    if section == 5:
        return [
            "BENCHMARK",
            "",
            "Metric          Baseline      Adapted",
            "P50 latency     UNKNOWN       UNKNOWN",
            "P95 latency     UNKNOWN       UNKNOWN",
            "Throughput      UNKNOWN       UNKNOWN",
            "",
            "Optimization    HOLD",
            "",
            "Select an existing measured checkpoint in this section.",
            "No performance values are inferred from a static plan.",
        ]
    if section == 6:
        tasks = [
            item
            for t in snapshot.get("tasks", [])
            for item in (
                str(t.get("label", "Task")),
                str(t.get("recorded_status", "UNKNOWN"))
                + " · "
                + str(t.get("progress", "Indeterminate")),
                "Done when: " + str(t.get("completion_condition", "UNKNOWN")),
                "Error: " + str(t.get("error_code") or "None"),
                "",
            )
        ]
        return [
            "ACTIVITY & LOGS",
            "",
            *tasks,
            *snapshot.get("recent", ["No recorded activity"]),
            "",
            "Tab selects the task panel. ↑↓ scrolls its task tree.",
            "Recorded RUNNING does not establish current liveness.",
        ]
    if section == 7:
        return [
            "EVIDENCE",
            "",
            f"Project artifacts: {snapshot.get('artifact_count', 0)}",
            snapshot.get("adaptation", "Linked adaptation evidence UNKNOWN"),
            "Receipt / Audit: existing project history",
            "Screenshots / Charts: linked evidence only",
            "PPT asset generation: Coming Soon",
            "",
            *snapshot.get("artifacts", []),
            "",
            "Each evidence reference retains its Run ID and SHA.",
        ]
    return [
        "SECURITY & APPROVAL",
        "",
        "Exact SHA + current Revision + valid session",
        "Purpose · command · artifacts · resource limits",
        "Network · timeout · protection · cleanup",
        "",
        "Enter is never automatic approval.",
        "Only approve <exact SHA> grants local consent.",
        "",
        "ARM64       DEFERRED",
        "Phase 6A    BLOCKED / INCONCLUSIVE",
        "Optimization HOLD",
        "",
        "Presentation mode masks sensitive paths and values.",
        "Leave Presentation mode before authorizing an action.",
    ]


def task_lines(tasks: list[dict], width: int) -> list[tuple[str, str]]:
    levels, rows = {}, []
    children, identifiers = {}, {task.get("task_id") for task in tasks}
    for task in tasks:
        children.setdefault(task.get("parent_task_id"), []).append(task)
    roots = [
        task
        for task in tasks
        if not task.get("parent_task_id") or task["parent_task_id"] not in identifiers
    ]
    pending, ordered, visited = list(roots), [], set()
    while pending:
        task = pending.pop()
        identifier = task.get("task_id")
        if identifier in visited:
            continue
        visited.add(identifier)
        ordered.append(task)
        pending.extend(reversed(children.get(identifier, [])))
    # Keep malformed/orphaned stored records visible rather than dropping evidence.
    ordered.extend(task for task in tasks if task.get("task_id") not in visited)
    for task in ordered:
        parent = task.get("parent_task_id")
        depth = levels.get(parent, -1) + 1 if parent else 0
        levels[task.get("task_id")] = depth
        status = task.get("recorded_status", task.get("status", "UNKNOWN"))
        color = "primary" if status == "COMPLETED" else "error" if status == "FAILED" else "warning"
        prefix = "  " * min(depth, 4) + ("└ " if parent else "")
        parts = wrap(prefix + str(task.get("label", "Task")), width)
        if len(parts) > 2:
            parts = [parts[0], fit(parts[1], width - 1) + "…"]
        rows.extend((part, color) for part in parts)
        percent = task.get("percent")
        progress = (
            "Indeterminate" if percent is None else f"{percent:.0f}%  {task.get('progress', '')}"
        )
        rows.extend(
            (part, color) for part in wrap("  " * min(depth, 4) + status + " · " + progress, width)
        )
        if percent is not None:
            count = max(0, min(8, int(percent * 8 / 100)))
            rows.append(("  " * min(depth, 4) + "━" * count + "─" * (8 - count), color))
        if task.get("error_code"):
            rows.extend((p, "error") for p in wrap("Error: " + task["error_code"], width))
        rows.append(("", "secondary"))
    return rows or [("No recorded tasks", "secondary"), ("Runtime metrics UNKNOWN", "warning")]


def render(width: int, height: int, snapshot: dict, view: View) -> Canvas:
    """Pure cell renderer: bounds never depend on terminal pixel/font assumptions."""
    canvas = Canvas(max(1, width), max(1, height))
    snapshot = mask(snapshot, view.presentation)
    regions = layout(width, height)
    approval = re.search(r"approve ([0-9a-f]{64})", view.prompt or "")
    if approval and width >= 40 and height >= 12:
        regions = {"main": Rect(1, 3, width - 2, height - 4)}
    canvas.put(1, 0, "AAH CONTROL CENTER", "primary", width=max(0, width - 2))
    badge = "PRESENTATION" if view.presentation else "CHECKPOINT"
    canvas.put(max(1, width - len(badge) - 2), 0, badge, "warning")
    canvas.put(
        1,
        1,
        clean(snapshot.get("project", "No project selected"), view.presentation),
        "text",
        width=width - 2,
    )
    notice = "Search: " + view.query if view.query else view.notice
    canvas.put(1, 2, clean(notice, view.presentation), "secondary", width=width - 2)
    if "sidebar" in regions:
        side = regions["sidebar"]
        canvas.panel(side, "WORKSPACE", view.focus == 0)
        for i, name in enumerate(SIDEBAR):
            canvas.put(
                side.x + 1,
                side.y + 3 + i * 2,
                f"{i + 1:02}  {name}",
                "primary" if i == view.section else "secondary",
                "panel",
                side.width - 2,
            )
    elif width >= 40 and height >= 12 and regions["main"].y == 4:
        canvas.put(
            1,
            3,
            f"{view.section + 1:02}  {SECTIONS[view.section]}  · Tab: focus",
            "primary",
            width=width - 2,
        )
    main = regions["main"]
    title = (
        "EXPLICIT APPROVAL · Enter alone denies"
        if approval
        else "KEYBOARD HELP"
        if view.help
        else view.title
    )
    canvas.panel(main, clean(title, view.presentation), view.focus == 1)
    if width < 40 or height < 12:
        canvas.put(
            1, 5 if height > 6 else 2, "Resize to at least 40×12", "warning", width=width - 2
        )
        canvas.put(1, height - 1, "q Quit", "secondary", width=width - 2)
        return canvas
    if view.help:
        lines = [
            "↑↓ Move menus / scroll focused panel",
            "Enter Select · Esc Back / cancel",
            "Tab Sidebar → Content → Activity",
            "/ Search current menu",
            "PgUp/PgDn Scroll long details",
            "? Toggle help · q Quit from menus",
            "p Presentation mode · r Refresh",
            "1–9 Select · 0 Back",
            "",
            "Forms: q and / are normal text.",
            "Esc cancels without granting approval.",
            "c Chat · m Existing project menus",
            "Approval binds displayed exact SHA; YES confirms.",
            "Presentation mode cannot authorize Live.",
        ]
    elif view.options:
        lines = []
        for index, option in enumerate(view.options):
            lines.extend(
                wrap(
                    ("> " if index == view.selected else "  ")
                    + f"{index + 1}. "
                    + clean(option, view.presentation),
                    main.width - 4,
                )
            )
        if view.query:
            lines += ["", "Search: " + clean(view.query, view.presentation)]
    elif isinstance(view.body, dict) and "conversation" in view.body:
        lines = [
            "AAH Chat · local rules · no API",
            "",
            "Source: " + clean(view.body.get("source", "UNKNOWN"), view.presentation),
            "",
        ]
        for turn in view.body["conversation"][-8:]:
            lines += ["You: " + clean(turn["user"], view.presentation)]
            answer = turn["assistant"]
            lines += ["AAH: " + answer["status"] + " · static workflow"]
            for tool in answer.get("tools", []):
                lines += ["  " + tool.get("tool", "request") + " · " + tool["status"]]
                if tool.get("reason"):
                    lines += ["  " + tool["reason"]]
            lines += [""]
        lines += ["c Write a request · m Menus · q Quit", "Runtime / FPS / device fit: UNKNOWN"]
    elif view.body is not None:
        lines = json.dumps(
            mask(view.body, view.presentation), ensure_ascii=False, indent=2
        ).splitlines()
    else:
        lines = preview(snapshot, view.section, view.overview)
    if approval:
        lines = ["EXACT REVIEW SHA-256", approval[1], "", *lines]
    wrapped = [
        part for line in lines for part in wrap(clean(line, view.presentation), main.width - 4)
    ]
    available = max(1, main.height - (6 if view.prompt is not None else 3))
    offset = min(view.scroll, max(0, len(wrapped) - available))
    canvas.main_scroll_max = max(0, len(wrapped) - available)
    if view.options and not view.help:
        start = sum(
            len(
                wrap(
                    ("> " if i == view.selected else "  ")
                    + f"{i + 1}. "
                    + clean(option, view.presentation),
                    main.width - 4,
                )
            )
            for i, option in enumerate(view.options[: view.selected])
        )
        if start < offset:
            offset = start
        elif start >= offset + available:
            offset = start - available + 1
    for y, line in enumerate(wrapped[offset : offset + available], main.y + 2):
        fg = (
            "error"
            if any(s in line for s in ("FAILED", "BLOCKED", '"error"'))
            else "primary"
            if line.startswith("> ")
            else "warning"
            if any(s in line for s in ("UNKNOWN", "HOLD", "Indeterminate"))
            else "text"
        )
        canvas.put(main.x + 2, y, line, fg, "panel", main.width - 4)
    if len(wrapped) > available:
        canvas.put(
            main.x + 2,
            main.y + main.height - 1,
            f"{offset + 1}–{min(offset + available, len(wrapped))}/{len(wrapped)} · Tab / PgDn to scroll",
            "secondary",
            "panel",
            main.width - 4,
        )
    if view.prompt is not None:
        y = main.y + main.height - 4
        canvas.put(
            main.x + 2,
            y,
            fit(clean(view.prompt, view.presentation), main.width - 4),
            "primary",
            "panel",
            main.width - 4,
        )
        entry = "*" * len(view.entry) if view.presentation else clean(view.entry)
        while cells(entry) > main.width - 8:
            entry = entry[1:]
        canvas.put(main.x + 2, y + 1, "> " + entry, "text", "panel", main.width - 4)
        canvas.put(
            main.x + 2,
            y + 2,
            "Enter Confirm · Esc Cancel · PgUp/PgDn Review",
            "secondary",
            "panel",
            main.width - 4,
        )
    if "activity" in regions:
        r = regions["activity"]
        canvas.panel(r, "ACTIVITY / TASK TREE", view.focus == 2)
        tasks = task_lines(snapshot.get("tasks", []), r.width - 4)
        if r.height <= 5:
            tasks = [
                (line, "secondary") for line in snapshot.get("recent", ["No recorded activity"])
            ]
        offset = min(view.activity_scroll, max(0, len(tasks) - r.height + 3))
        canvas.activity_scroll_max = max(0, len(tasks) - r.height + 3)
        for y, (line, fg) in enumerate(tasks[offset : offset + r.height - 3], r.y + 2):
            canvas.put(r.x + 2, y, line, fg, "panel", r.width - 4)
    footer = "c Chat m Menus ↑↓ Enter Esc Tab / Find ? Help q Quit p Mode"
    if width >= 112:
        footer += "  p Present  r Refresh"
    canvas.put(1, height - 1, footer, "secondary", width=width - 2)
    return canvas
