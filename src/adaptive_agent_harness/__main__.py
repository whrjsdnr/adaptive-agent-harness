"""Local management CLI; importing this module does not open a database."""

from adaptive_agent_harness.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
