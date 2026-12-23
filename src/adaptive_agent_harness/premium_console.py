"""Full-screen adapter for the existing ProjectConsole actions and approval prompts."""

import io
import json
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from adaptive_agent_harness.orchestration import user_incubation as workflow
from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory, task_progress
from adaptive_agent_harness.project_console import MENUS, ProjectConsole, failure_code
from adaptive_agent_harness.terminal_dashboard import SECTIONS, SIDEBAR, View, clean, mask, render
from adaptive_agent_harness.terminal_io import NativeTerminal, TerminalExit


class Back(Exception):
    pass


class Quit(Exception):
    pass


class DashboardConsole(ProjectConsole):
    def __init__(self, terminal, state: Path | None = None, *, presentation=False, remember=False):
        self.terminal = terminal
        self.screen = View(presentation=presentation)
        self.snapshot = {}
        self.events = []
        self.frame = None
        self.last_render_key = None
        super().__init__(state, ask=self.prompt, write=self.note, remember=remember)
        if self.selection_notice:
            self.screen.notice = self.selection_notice
        self.refresh()
        self.chat_home()

    def chat_home(self):
        from adaptive_agent_harness.llm.project_chat import ProjectChat

        self.screen.title = "Chat Conversation"
        self.screen.overview = False
        self.screen.body = (
            ProjectChat(self.state_path).conversation()
            if self.state_path
            else {
                "welcome": "AAH Chat · local rules · no API",
                "next": "m Project menus · c Chat · q Quit",
                "execution_authority": False,
            }
        )

    def chat_turn(self):
        from adaptive_agent_harness.llm.project_chat import ProjectChat

        if self.state_path is None:
            self.projects()
        if self.state_path is None:
            return
        chat = ProjectChat(self.state_path)
        if not chat.load().source_root:
            detected = Path.cwd() / "AI_DRONE_TEAM_HANDOFF_V2/01_SOURCE/project"
            registered = self.project().agent
            if registered:
                detected = Path(registered.source_root)
            if detected.is_dir():
                choice = self.choose(
                    "Agent Source",
                    ["Use detected source · " + str(detected), "Choose another directory"],
                )
                if choice is None:
                    return
                source = str(detected) if choice == 1 else self.prompt("Agent source directory")
            else:
                source = self.prompt("Agent source directory · local path selection")
            if not source:
                return
            chat.bind_source(Path(source).expanduser())
        self.chat_home()
        message = self.prompt("Chat · 자연어로 요청하세요")
        if not message.strip():
            return

        def confirm(review):
            if self.screen.presentation:
                raise ValueError("PRESENTATION_APPROVAL_REQUIRES_PRIVATE_MODE")
            self.show(review)
            return self.prompt("approve " + review["sha256"]) == "approve " + review["sha256"]

        self.show(
            {
                "stage": "Static source preflight",
                "progress": "INDETERMINATE",
                "execution_authority": False,
            }
        )
        self.show(chat.turn(message, confirm, progress=self.show))
        self.chat_home()
        self.refresh()

    def refresh(self) -> None:
        snapshot = {
            "project": "No project selected",
            "compatibility": {
                name: "UNKNOWN"
                for name in (
                    "CORE_FIT",
                    "DATA_FIT",
                    "ABI_FIT",
                    "RESOURCE_FIT",
                    "RUNTIME_FIT",
                    "PORTABILITY_FIT",
                )
            },
        }
        if self.state_path is not None:
            try:
                state = self.project()
                snapshot.update(
                    project=state.objective,
                    agent="Registered · STATIC" if state.agent else "Not registered",
                    source=state.agent.source_root if state.agent else "UNKNOWN",
                    harness="Generated · STATIC" if state.harness else "Not generated",
                    manifest=state.harness.package_directory if state.harness else "UNKNOWN",
                    artifact_count=len(state.artifacts),
                    artifacts=list(state.artifacts)[-8:],
                )
                from adaptive_agent_harness.llm.project_chat import ProjectChat

                context = ProjectChat(self.state_path).load()
                if context.source_root and not state.agent:
                    snapshot.update(agent="Analyzed · STATIC ONLY", source=context.source_root)
                if state.hardware:
                    hw = state.hardware.target.hardware
                    snapshot["resources"] = [
                        f"Architecture  {hw.platform.architecture.value or 'UNKNOWN'}",
                        f"CPU cores     {hw.resources.cpu_cores.value or 'UNKNOWN'}",
                        f"RAM bytes     {hw.resources.ram_bytes.value or 'UNKNOWN'}",
                    ]
                    snapshot["sensors"] = [
                        *state.hardware.sensors,
                        "ROS 2  " + str(state.hardware.ros_distribution.value or "UNKNOWN"),
                    ]
                if state.adaptation_plan_path:
                    edge = workflow.load_adaptation_plan(state)
                    snapshot["compatibility"] = {k: v.verdict for k, v in edge.dimensions.items()}
                    snapshot["dependency"] = edge.generation + " · static plan"
                tasks = task_progress(TaskHistory(self.state_path).load())
                snapshot["tasks"] = tasks
                snapshot["recent"] = [
                    f"{t['recorded_status']} · {t['label']}" for t in tasks[-4:]
                ] or ["No recorded activity"]
                linked = self.linked_evidence()
                if linked:
                    snapshot["linked_evidence"] = linked
                    adaptation = linked.get("adaptation")
                    if adaptation:
                        snapshot["adaptation"] = (
                            f"OFFLINE {adaptation['cycles']} cycles · {adaptation['candidates']} candidates"
                            f" · {adaptation['adopted_offline']} adopted · {adaptation['hold']} HOLD"
                        )
                    if linked.get("harness") and state.harness is None:
                        snapshot["harness"] = "Saved specification · REVIEW_REQUIRED"
                        snapshot["manifest"] = linked["harness"]["specification_sha256"]
                    if linked.get("runtime_result"):
                        snapshot["runtime"] = (
                            "Payload "
                            + linked["runtime_result"].get("status", "UNKNOWN")
                            + " · Agent Runtime UNKNOWN"
                        )
                    if linked.get("io_adaptation"):
                        data = linked["io_adaptation"]
                        storage = data["storage"]["identity"]
                        snapshot.setdefault("resources", [])[:] += [
                            "Storage "
                            + str(storage.get("filesystem", "UNKNOWN"))
                            + " · "
                            + str(storage.get("block_device", "UNKNOWN")),
                            f"I/O {data['candidate_count']} candidates · OFFLINE · approval required",
                        ]
            except (OSError, ValueError, RuntimeError) as error:
                self.screen.notice = failure_code(error) + " · checkpoint unavailable; no resume"
        self.snapshot = snapshot

    def draw(self) -> None:
        width, height = self.terminal.size()
        s = self.screen
        key = (
            width,
            height,
            s.section,
            s.overview,
            s.focus,
            s.title,
            tuple(s.options),
            s.selected,
            id(s.body),
            s.scroll,
            s.activity_scroll,
            s.presentation,
            s.help,
            s.query,
            s.prompt,
            s.entry,
            s.notice,
            id(self.snapshot),
        )
        if key == self.last_render_key:
            return
        self.frame = render(width, height, self.snapshot, self.screen)
        self.terminal.draw(self.frame)
        self.last_render_key = key

    def show(self, value: object) -> None:
        self.screen.body = value
        self.screen.options = []
        self.screen.scroll = 0
        self.events = [*self.events[-31:], value]
        self.refresh()
        self.draw()

    def note(self, value: object) -> None:
        self.show({"message": str(value)})

    def scrolled(self, key: str) -> bool:
        if key in {"TAB", "BACKTAB"}:
            self.screen.focus = (self.screen.focus + (1 if key == "TAB" else -1)) % 3
            return True
        step = {"UP": -1, "DOWN": 1, "PGUP": -8, "PGDN": 8}.get(key)
        if step is not None and self.screen.focus != 0:
            attribute = "activity_scroll" if self.screen.focus == 2 else "scroll"
            limit = getattr(
                self.frame,
                "activity_scroll_max" if self.screen.focus == 2 else "main_scroll_max",
                0,
            )
            setattr(
                self.screen, attribute, max(0, min(limit, getattr(self.screen, attribute) + step))
            )
            return True
        return False

    def choose(self, title: str, labels: list[str]) -> int | None:
        root = title == "Control Center"
        query, selected = "", self.screen.section if root else 0
        self.screen.title = (
            (
                "Chat Conversation"
                if isinstance(self.screen.body, dict)
                and ("conversation" in self.screen.body or "welcome" in self.screen.body)
                else "Overview"
                if self.screen.overview
                else SECTIONS[self.screen.section]
            )
            if root
            else title
        )
        if not root:
            self.screen.focus = 0
            self.screen.scroll = 0
        while True:
            candidates = [
                (i, label)
                for i, label in enumerate(labels)
                if query.casefold() in label.casefold()
                or (
                    root
                    and i < len(SECTIONS)
                    and any(
                        query.casefold() in alias.casefold() for alias in (SECTIONS[i], SIDEBAR[i])
                    )
                )
            ]
            selected = max(0, min(selected, len(candidates) - 1))
            if root and query and candidates:
                self.screen.section = candidates[selected][0]
                self.screen.title = SECTIONS[self.screen.section]
                self.screen.overview, self.screen.body = False, None
            elif root and query:
                self.screen.title = "No matching menu"
                self.screen.body = {
                    "query": query,
                    "matches": 0,
                    "next": "Esc to clear or / to search again",
                }
            self.screen.options = (
                [] if root else [v for _, v in candidates] or ["No matching action"]
            )
            self.screen.selected, self.screen.query = selected, query
            self.draw()
            size = self.terminal.size()
            key = self.terminal.key()
            if not key:
                if self.terminal.size() != size:
                    self.draw()
                continue
            if key in {"EOF", "q"}:
                raise Quit()
            if key == "INTERRUPT":
                raise KeyboardInterrupt()
            if key == "ESC":
                if self.screen.help:
                    self.screen.help = False
                    self.screen.focus, self.screen.scroll = 0, 0
                elif root:
                    self.screen.body, self.screen.overview, self.screen.scroll = None, True, 0
                    self.chat_home()
                    self.screen.focus = 0
                    query, self.screen.query = "", ""
                else:
                    self.screen.options = []
                    return None
            elif key == "0":
                return None
            elif key == "?":
                self.screen.help = not self.screen.help
                self.screen.focus = 1 if self.screen.help else 0
            elif key == "p":
                self.screen.presentation = not self.screen.presentation
            elif root and key == "c":
                self.chat_turn()
            elif root and key == "m":
                self.screen.body = None
                self.screen.overview = False
                self.screen.title = SECTIONS[self.screen.section]
            elif key == "r":
                self.refresh()
            elif key == "/":
                query = self.prompt("Search menu / 메뉴 검색", search=True)
                selected = 0
            elif self.scrolled(key):
                continue
            elif key in {"UP", "DOWN", "PGUP", "PGDN"}:
                selected = (selected + {"UP": -1, "DOWN": 1, "PGUP": -5, "PGDN": 5}[key]) % max(
                    1, len(candidates)
                )
                if root and candidates:
                    self.screen.section = candidates[selected][0]
                    self.screen.title = SECTIONS[self.screen.section]
                    self.screen.overview, self.screen.body, self.screen.scroll = False, None, 0
            elif key.isdecimal() and len(key) == 1 and 1 <= int(key) <= len(candidates):
                selected = int(key) - 1
                if root:
                    self.screen.section = candidates[selected][0]
                    self.screen.title = SECTIONS[self.screen.section]
                    self.screen.overview, self.screen.body = False, None
                    self.screen.scroll = 0
            elif key == "ENTER" and candidates and not self.screen.help:
                if self.screen.focus == 2:
                    continue
                self.screen.options, self.screen.query = [], ""
                return candidates[selected][0] + 1

    def prompt(self, label: str, *, search=False, _reviewed=False) -> str:
        if "approve " in label and self.screen.presentation:
            raise ValueError("PRESENTATION_APPROVAL_REQUIRES_PRIVATE_MODE")
        if "approve " in label and any(
            token in json.dumps(mask(self.screen.body))
            for token in ("[REDACTED]", "[CONTENT_WITHHELD]")
        ):
            raise ValueError("APPROVAL_REVIEW_CONTAINS_HIDDEN_CONTENT")
        approval = re.search(r"approve ([0-9a-f]{64})", label)
        if approval and not _reviewed:
            answer = self.prompt(
                "approve " + approval[1] + " · YES / Enter cancels", _reviewed=True
            )
            return "approve " + approval[1] if answer == "YES" else answer
        old_options = self.screen.options
        self.screen.options = []
        self.screen.prompt, self.screen.entry = label, ""
        self.screen.focus = 1
        buffer, cursor = "", 0
        try:
            while True:
                self.screen.entry = buffer[:cursor] + "▏" + buffer[cursor:]
                self.draw()
                key = self.terminal.key()
                if key in {"EOF", "ESC"}:
                    if search:
                        return ""
                    raise Back()
                if key == "INTERRUPT":
                    raise KeyboardInterrupt()
                if key == "ENTER":
                    return buffer
                if key in {"PGUP", "PGDN", "UP", "DOWN", "TAB", "BACKTAB"}:
                    self.scrolled(key)
                elif key == "LEFT":
                    cursor = max(0, cursor - 1)
                elif key == "RIGHT":
                    cursor = min(len(buffer), cursor + 1)
                elif key == "HOME":
                    cursor = 0
                elif key == "END":
                    cursor = len(buffer)
                elif key == "BACKSPACE" and cursor:
                    buffer, cursor = buffer[: cursor - 1] + buffer[cursor:], cursor - 1
                elif key == "DELETE":
                    buffer = buffer[:cursor] + buffer[cursor + 1 :]
                elif key == "CLEAR":
                    buffer, cursor = "", 0
                elif key.startswith("PASTE:") or (len(key) == 1 and key.isprintable()):
                    text = clean(key[6:] if key.startswith("PASTE:") else key)
                    if len(buffer) + len(text) <= 4096:
                        buffer, cursor = (
                            buffer[:cursor] + text + buffer[cursor:],
                            cursor + len(text),
                        )
        finally:
            self.screen.prompt, self.screen.entry = None, ""
            self.screen.options = old_options
            self.screen.focus = 0

    def run(self) -> int:
        if self.remember and self.state_path is None:
            try:
                self.select_existing_project()
                self.refresh()
                self.chat_home()
            except (Back, Quit, EOFError):
                return 0
        while True:
            try:
                selected = self.choose("Control Center", list(MENUS))
                if selected is None:
                    return 0
                self.screen.section = selected - 1
                self.screen.overview = False
                self.screen.title = SECTIONS[selected - 1]
                capture = io.StringIO()
                try:
                    with redirect_stdout(capture), redirect_stderr(capture):
                        self.menu(selected)
                finally:
                    if capture.getvalue():
                        self.note(capture.getvalue())
                self.refresh()
            except (Quit, EOFError):
                return 0
            except TerminalExit:
                raise
            except Back:
                self.screen.notice = "Input cancelled · no automatic approval or retry"
            except KeyboardInterrupt:
                self.screen.notice = (
                    "Interrupted · verify Backend Receipt / Cleanup; no inferred resource release"
                )
            except (Exception, SystemExit) as error:
                self.screen.options = []
                self.show(
                    {"status": "BLOCKED", "error": failure_code(error), "automatic_retry": False}
                )


def run_dashboard(state: Path | None = None, *, presentation=False) -> int:
    with NativeTerminal() as terminal:
        return DashboardConsole(terminal, state, presentation=presentation, remember=True).run()
