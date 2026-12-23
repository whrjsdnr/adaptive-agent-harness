"""Capture actual terminal-only Chat/menu rendering; never starts Agent or Runtime."""

import argparse
import json
from pathlib import Path

from validate_premium_terminal import Session


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    results = []
    for width, height in ((80, 24), (120, 35)):
        session = Session(
            args.output / f"{width}x{height}", columns=width, rows=height, state=args.state
        )
        try:
            session.until("Chat Conversation")
            session.capture("chat-first")
            session.send(b"m")
            for index in range(1, 10):
                session.send(str(index).encode())
                session.capture(f"menu-{index}")
            session.send(b"\x1b")
            session.until("Chat Conversation")
            session.send(b"c")
            session.until("Chat ·")
            session.capture("chat-input")
            session.send(b"\x1b")
            session.capture("cancel-no-grant")
            results.append(session.close())
        except BaseException:
            session.close()
            raise
    (args.output / "summary.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
