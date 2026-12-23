"""User TUI selection references. Existing project databases are only read, never copied."""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.user_incubation import load_project
from adaptive_agent_harness.storage.baseline import publish_private_json


def selection_directory() -> Path:
    root = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("TUI_CONFIG_ABSOLUTE_PATH_REQUIRED")
    path = root / "adaptive-agent-harness" / "tui"
    no_symlink_ancestors(path)
    return path


def repository_workspace() -> Path | None:
    root = Path(__file__).resolve().parents[3]
    if (root / "pyproject.toml").is_file() and (root / "src/adaptive_agent_harness").is_dir():
        return root
    return None


def selected_project() -> Path | None:
    root = selection_directory()
    if not root.exists():
        return None
    files = sorted(root.glob("selection-*.json"))
    if not files:
        return None
    import json

    raw, _ = read_regular(root, files[-1].name, 16384, reject_hardlinks=True)
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or value.get("protocol") != "TUI_PROJECT_SELECTION_REFERENCE_V1"
        or not isinstance(value.get("state_path"), str)
        or not isinstance(value.get("workspace_root"), str)
        or value.get("execution_authority") is not False
    ):
        raise ValueError("TUI_SELECTION_REFERENCE_INVALID")
    path = Path(value["state_path"])
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("TUI_SELECTION_REFERENCE_PATH")
    state = load_project(path)
    if str(state.project_root) != value["workspace_root"]:
        raise ValueError("TUI_SELECTION_WORKSPACE_CHANGED")
    return path


def remember_project(path: Path) -> None:
    path = path.absolute()
    state = load_project(path)
    root = selection_directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now(UTC)
    # Append a new reference through the existing exclusive/atomic JSON store.
    # Neither previous preferences nor project checkpoints are overwritten.
    publish_private_json(
        root / ("selection-" + now.strftime("%Y%m%dT%H%M%S%f") + "-" + uuid4().hex + ".json"),
        {
            "protocol": "TUI_PROJECT_SELECTION_REFERENCE_V1",
            "recorded_at": now.isoformat(),
            "state_path": str(path),
            "workspace_root": str(state.project_root),
            "execution_authority": False,
        },
    )


def project_candidates(
    *, include_repository: bool, extra_roots: tuple[Path, ...] = ()
) -> tuple[Path, ...]:
    roots = [Path.cwd(), *extra_roots]
    if include_repository:
        repo = repository_workspace()
        if repo:
            roots.append(repo)
        try:
            saved = selected_project()
        except (OSError, ValueError, RuntimeError):
            saved = None  # Never repair a missing/changed saved database to make it readable.
        if saved:
            roots.append(Path(load_project(saved).project_root))
    paths = set()
    for root in roots:
        no_symlink_ancestors(root.absolute())
        paths.update(p.absolute() for p in (root / "artifacts").glob("tui-*/state.sqlite"))
    return tuple(sorted(paths))[:64]
