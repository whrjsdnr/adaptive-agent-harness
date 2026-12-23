"""Offline PTY rendering/keyboard acceptance; fixed UI commands only, no Runtime.

Pixel fields are PTY metadata, not proof of WSLg font/window geometry. Artifacts
are terminal transcripts and cell captures; no web UI or image generator.
"""

import argparse
import codecs
import fcntl
import hashlib
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time
import unicodedata
from pathlib import Path

APPROVAL_PROBE = r"""
import hashlib
from adaptive_agent_harness.terminal_io import NativeTerminal
from adaptive_agent_harness.premium_console import DashboardConsole, Quit
digest=hashlib.sha256(b"OFFLINE UI PROBE NO EXECUTION AUTHORITY").hexdigest()
with NativeTerminal() as terminal:
    ui=DashboardConsole(terminal)
    ui.screen.title="Approval review · UI probe only"
    ui.show({"purpose":"OFFLINE UI PROBE ONLY; no Agent or Backend dispatch",
             "scope":"denial rendering and scrolling only", "sha256":digest,
             "command":["NOT_EXECUTABLE_UI_PROBE"],"CPU":2,"RAM_bytes":3221225472,
             "PID":128,"Network":"none","Timeout_seconds":30,
             "downloads":0,"installations":0,"protection":"Exact SHA, OOM, Audit, Cleanup",
             "warning":"This is an inert UI fixture, not an execution review"})
    answer=ui.prompt("approve "+digest)
    assert answer=="", "Probe may only deny; no approval or Backend call exists"
    ui.show({"status":"DENIED","backend_dispatches":0,"execution_authority":False})
    try: ui.choose("Control Center",["Exit"])
    except Quit: pass
"""


class Screen:
    def __init__(self, columns: int, rows: int):
        self.columns, self.rows = columns, rows
        self.x = self.y = 0
        self.pending = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")()
        self.grid = [[" " for _ in range(columns)] for _ in range(rows)]
        self.violations = []

    def feed(self, data: bytes):
        self.pending += self.decoder.decode(data)
        while self.pending:
            if self.pending.startswith("\x1b"):
                found = re.match(r"\x1b\[([0-9;?]*)([A-Za-z~])", self.pending)
                if found is None:
                    return
                values, command = found.groups()
                self.pending = self.pending[found.end() :]
                if command == "H":
                    numbers = [int(n) for n in values.split(";") if n]
                    self.y = (numbers[0] if numbers else 1) - 1
                    self.x = (numbers[1] if len(numbers) > 1 else 1) - 1
                elif command == "J" and values == "2":
                    self.grid = [[" " for _ in range(self.columns)] for _ in range(self.rows)]
                continue
            c, self.pending = self.pending[0], self.pending[1:]
            if c in "\r\n":
                if c == "\r":
                    self.x = 0
                else:
                    self.y += 1
                continue
            if unicodedata.category(c).startswith("C"):
                continue
            width = (
                0
                if unicodedata.combining(c)
                else 2
                if unicodedata.east_asian_width(c) in "WF"
                else 1
            )
            if width == 0:
                continue
            if not 0 <= self.y < self.rows or self.x < 0 or self.x + width > self.columns:
                self.violations.append([self.x, self.y, c])
                continue
            self.grid[self.y][self.x] = c
            if width == 2:
                self.grid[self.y][self.x + 1] = ""
            self.x += width

    def text(self):
        return "\n".join("".join(row) for row in self.grid)


class Session:
    def __init__(
        self,
        output: Path,
        *,
        columns: int,
        rows: int,
        pixel_width=0,
        pixel_height=0,
        state=None,
        approval_probe=False,
    ):
        self.output = output
        output.mkdir(mode=0o700)
        self.master, self.slave = pty.openpty()
        self.initial_mode = termios.tcgetattr(self.slave)
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, columns, pixel_width, pixel_height),
        )
        self.screen = Screen(columns, rows)
        self.raw = bytearray()
        self.dimensions = [columns, rows, pixel_width, pixel_height]
        command = [sys.executable, "-m", "adaptive_agent_harness", "tui", "--presentation"]
        if state is not None:
            command += ["--state", str(state.absolute())]
        if approval_probe:
            command = [sys.executable, "-c", APPROVAL_PROBE]
        self.process = subprocess.Popen(
            command,
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
            env={**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"},
        )
        self.command = command
        self.approval_probe = approval_probe
        self.frames = []
        self.quit_sent = False
        self.resize_records = []

    def drain(self, timeout=0.15):
        while select.select([self.master], [], [], timeout)[0]:
            data = os.read(self.master, 65536)
            if not data:
                break
            self.raw.extend(data)
            if len(self.raw) > 16 * 1024**2:
                raise ValueError("UI_CAPTURE_SIZE_LIMIT")
            self.screen.feed(data)
            timeout = 0.05

    def until(self, text: str):
        deadline = time.monotonic() + 15
        while text not in self.screen.text():
            self.drain()
            if self.process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("UI_CAPTURE_EXPECTATION:" + text)
        self.drain()

    def send(self, keys: bytes):
        if keys == b"q":
            self.quit_sent = True
        os.write(self.master, keys)
        self.drain()

    def capture(self, name: str):
        raw = self.screen.text().encode()
        path = self.output / (name + ".txt")
        with path.open("xb") as file:
            file.write(raw)
        self.frames.append(
            {"name": name, "file": str(path), "sha256": hashlib.sha256(raw).hexdigest()}
        )
        assert not self.screen.violations, self.screen.violations[:3]

    def resize(self, columns: int, rows: int):
        self.drain()
        self.resize_records.append(
            {"raw_offset": len(self.raw), "to_columns": columns, "to_rows": rows}
        )
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        self.screen = Screen(columns, rows)

    def close(self, expected_exit=0):
        if self.process.poll() is None and not self.quit_sent:
            self.send(b"q")
        try:
            code = self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            code = self.process.wait(timeout=5)
        self.drain(0.02)
        restored = termios.tcgetattr(self.slave) == self.initial_mode
        os.close(self.master)
        os.close(self.slave)
        with (self.output / "terminal.ansi").open("xb") as file:
            file.write(self.raw)
        result = {
            "scope": "OFFLINE_REAL_PTY_UI_NOT_AGENT_RUNTIME",
            "pid": self.process.pid,
            "exit_code": code,
            "termios_restored": restored,
            "dimensions": self.dimensions,
            "pixel_geometry_verified": False,
            "command": self.command,
            "approval_probe_not_a_runtime_review": self.approval_probe,
            "frames": self.frames,
            "out_of_bounds_writes": self.screen.violations,
            "alternate_screen_closed": b"\x1b[?1049l" in self.raw,
            "cursor_restored": b"\x1b[?25h" in self.raw,
            "transcript_sha256": hashlib.sha256(self.raw).hexdigest(),
            "resize_records": self.resize_records,
        }
        with (self.output / "result.json").open("x") as file:
            json.dump(result, file, indent=2)
        assert (
            code == expected_exit
            and restored
            and result["alternate_screen_closed"]
            and result["cursor_restored"]
        )
        return result


def validate(output: Path, state: Path | None = None):
    output.mkdir(mode=0o700, parents=True)
    results = []
    for name, columns, rows, pixel_width, pixel_height in [
        ("1920x1080-metadata", 192, 54, 1920, 1080),
        ("1366x768-metadata", 136, 38, 1366, 768),
        ("120x35", 120, 35, 0, 0),
        ("80x24", 80, 24, 0, 0),
    ]:
        session = Session(
            output / name,
            columns=columns,
            rows=rows,
            pixel_width=pixel_width,
            pixel_height=pixel_height,
            state=state,
        )
        try:
            session.until("OPERATIONS OVERVIEW")
            session.capture("overview")
            for index, title in enumerate(
                [
                    "PROJECTS",
                    "AGENT & HARNESS",
                    "HARDWARE PROFILE",
                    "HARNESS & ADAPTATION",
                    "SIMULATION & RUNTIME",
                    "BENCHMARK",
                    "ACTIVITY & LOGS",
                    "EVIDENCE",
                    "SECURITY & APPROVAL",
                ],
                1,
            ):
                session.send(str(index).encode())
                session.until(title)
                session.capture(f"section-{index:02}")
            session.send(b"?\x1b[6~")
            session.until("KEYBOARD HELP")
            session.capture("help")
            session.send(b"\x1b")
            session.send(b"/Hardware\r")
            session.until("Search: Hardware")
            session.capture("search")
            session.send(b"\x1b")
            session.send(b"9\r")
            session.until("\uac1c\uc778\uc6a9 CLI")
            session.capture("security-actions")
            session.send(b"\x1b")
            session.send(b"q")
        finally:
            results.append(session.close())
        probe = Session(
            output / (name + "-approval"), columns=columns, rows=rows, approval_probe=True
        )
        try:
            probe.until("EXACT REVIEW SHA-256")
            probe.capture("approval-sha-and-scope")
            probe.send(b"\x1b[6~")
            probe.capture("approval-protection")
            probe.send(b"\r")
            probe.until("DENIED")
            probe.capture("approval-denied")
            probe.send(b"q")
        finally:
            results.append(probe.close())
    # Exercise a recoverable missing-project error and a masked input form.
    session = Session(output / "empty-project-error", columns=80, rows=24)
    try:
        session.until("OPERATIONS OVERVIEW")
        session.send(b"7\r")
        session.send(b"1\r")
        session.until("PROJECT_SELECTION_REQUIRED")
        session.capture("blocked-no-project")
        session.send(b"1\r")
        session.send(b"1\r")
        session.until("AAH \ud504\ub85c\uc81d\ud2b8 \uacbd\ub85c")
        session.send(b"/tmp/aah-private-ui-probe")
        session.capture("masked-project-input")
        assert b"/tmp/aah-private-ui-probe" not in session.raw
        session.send(b"\x1b")
        session.send(b"q")
    finally:
        results.append(session.close())
    session = Session(output / "resize-and-interrupt", columns=120, rows=35, state=state)
    try:
        session.until("OPERATIONS OVERVIEW")
        session.capture("before-resize")
        session.resize(80, 24)
        session.until("OPERATIONS OVERVIEW")
        session.capture("after-resize")
        session.send(b"\x03")
        session.until("Interrupted")
        session.capture("interrupt-without-auto-release")
        session.send(b"q")
    finally:
        results.append(session.close())
    session = Session(output / "sigterm-terminal-restore", columns=80, rows=24)
    try:
        session.until("OPERATIONS OVERVIEW")
        session.capture("before-sigterm")
        session.quit_sent = True
        session.process.terminate()
    finally:
        results.append(session.close(expected_exit=143))
    with (output / "summary.json").open("x") as file:
        json.dump(
            {
                "scope": "TERMINAL_ONLY_OFFLINE_UI",
                "sessions": results,
                "native_WSLg_pixel_window_verified": False,
            },
            file,
            indent=2,
        )
    return results


def validate_actions(output: Path, state: Path | None = None):
    """Open and cancel each existing submenu, without selecting a Backend action."""
    output.mkdir(mode=0o700, parents=True)
    results = []
    markers = [
        "새 프로젝트 생성",
        "등록·분석·Requirement",
        "프로파일 등록",
        "오프라인 자동 준비",
        "현재 실행 준비 상태",
        "프로젝트 Benchmark",
        "작업 진행률·복원",
        "프로젝트 결과·Audit",
        "개인용 CLI",
    ]
    for columns, rows in [(192, 54), (136, 38), (120, 35), (80, 24)]:
        session = Session(output / f"{columns}x{rows}", columns=columns, rows=rows, state=state)
        try:
            session.until("OPERATIONS OVERVIEW")
            for index, marker in enumerate(markers, 1):
                session.send(str(index).encode() + b"\r")
                session.until(marker)
                session.capture(f"actions-{index:02}")
                session.send(b"\x1b")
            session.send(b"q")
        finally:
            results.append(session.close())
    with (output / "summary.json").open("x") as file:
        json.dump(
            {"scope": "OFFLINE_SUBMENU_NAVIGATION_NO_BACKEND_ACTIONS", "sessions": results},
            file,
            indent=2,
        )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument(
        "--only-actions", action="store_true", help="Only open/cancel existing submenus"
    )
    arguments = parser.parse_args()
    (validate_actions if arguments.only_actions else validate)(arguments.output, arguments.state)
