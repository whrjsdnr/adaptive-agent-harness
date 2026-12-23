"""Owned terminal session, UTF-8 keys and bracketed paste; no external commands."""

import os
import select
import signal
import sys
import termios
import tty

from adaptive_agent_harness.terminal_dashboard import Canvas

KEYS = {
    b"\x1b[A": "UP",
    b"\x1b[B": "DOWN",
    b"\x1b[C": "RIGHT",
    b"\x1b[D": "LEFT",
    b"\x1bOA": "UP",
    b"\x1bOB": "DOWN",
    b"\x1bOC": "RIGHT",
    b"\x1bOD": "LEFT",
    b"\x1b[5~": "PGUP",
    b"\x1b[6~": "PGDN",
    b"\x1b[H": "HOME",
    b"\x1b[F": "END",
    b"\x1b[3~": "DELETE",
    b"\x1b[Z": "BACKTAB",
}


class TerminalExit(SystemExit):
    """OS termination must restore terminal mode, not become an argparse error."""


class KeyBuffer:
    def __init__(self):
        self.pending = bytearray()

    def feed(self, data: bytes) -> None:
        if len(self.pending) + len(data) > 65536:
            self.pending.clear()
            raise ValueError("TERMINAL_INPUT_LIMIT")
        self.pending.extend(data)

    def pop(self, *, escape_expired=False) -> str | None:
        data = bytes(self.pending)
        if not data:
            return None
        start, end = b"\x1b[200~", b"\x1b[201~"
        if data.startswith(start):
            if b"\x03" in data:
                self.pending.clear()
                return "INTERRUPT"
            stop = data.find(end)
            if stop == -1:
                return None
            value = data[len(start) : stop].decode("utf-8", errors="replace")
            del self.pending[: stop + len(end)]
            return "PASTE:" + value.replace("\r", " ").replace("\n", " ")
        for sequence, key in KEYS.items():
            if data.startswith(sequence):
                del self.pending[: len(sequence)]
                return key
        if data[0] == 27:
            if not escape_expired and any(s.startswith(data) for s in (*KEYS, start)):
                return None
            del self.pending[:1]
            return "ESC"
        special = {
            3: "INTERRUPT",
            4: "EOF",
            9: "TAB",
            10: "ENTER",
            13: "ENTER",
            21: "CLEAR",
            127: "BACKSPACE",
            8: "BACKSPACE",
        }
        if data[0] in special:
            del self.pending[:1]
            return special[data[0]]
        size = 1 if data[0] < 128 else 2 if data[0] < 224 else 3 if data[0] < 240 else 4
        if len(data) < size:
            return None
        del self.pending[:size]
        return data[:size].decode("utf-8", errors="replace")


class NativeTerminal:
    def __init__(self):
        self.input_fd, self.output_fd = sys.stdin.fileno(), sys.stdout.fileno()
        self.keys = KeyBuffer()
        self.saved = None
        self.old_term = None

    def write(self, text: str) -> None:
        data = text.encode("utf-8")
        while data:
            data = data[os.write(self.output_fd, data) :]

    def __enter__(self):
        self.saved = termios.tcgetattr(self.input_fd)
        self.old_term = signal.getsignal(signal.SIGTERM)
        try:
            tty.setraw(self.input_fd)

            def terminated(signum, frame):
                raise TerminalExit(128 + signum)

            signal.signal(signal.SIGTERM, terminated)
            self.write("\x1b[?1049h\x1b[?25l\x1b[?2004h\x1b[2J")
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self.saved is not None:
                termios.tcsetattr(self.input_fd, termios.TCSANOW, self.saved)
        finally:
            if self.old_term is not None:
                signal.signal(signal.SIGTERM, self.old_term)
            self.write("\x1b[0m\x1b[?2004l\x1b[?25h\x1b[?1049l")

    def size(self) -> tuple[int, int]:
        size = os.get_terminal_size(self.output_fd)
        # Avoid writing the physical bottom-right cell and terminal auto-wrap.
        return max(1, size.columns - 1), max(1, size.lines)

    def draw(self, canvas: Canvas) -> None:
        self.write(canvas.ansi())

    def key(self, timeout=0.2) -> str:
        key = self.keys.pop()
        if key is not None:
            return key
        wait = 0.04 if self.keys.pending.startswith(b"\x1b") else timeout
        if select.select([self.input_fd], [], [], wait)[0]:
            data = os.read(self.input_fd, 4096)
            if not data:
                return "EOF"
            self.keys.feed(data)
            return self.keys.pop() or ""
        return self.keys.pop(escape_expired=True) or ""
