"""Export bounded reviewed source candidates; no installation/build/Agent execution."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.readiness import deployment_audit
from adaptive_agent_harness.storage.baseline import create_private_output


def main(repository: Path, output: Path) -> None:
    repository = repository.absolute()
    output = output.absolute()
    create_private_output(output.parent, output)  # Existing private parent only.

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.fsmonitor=false", *args], cwd=repository, timeout=30
        )

    tracked = set(git("ls-files", "-z").decode().split("\0")) - {""}
    candidates = set(
        git("ls-files", "--others", "--exclude-standard", "-z").decode().split("\0")
    ) - {""}
    selected = sorted(
        p
        for p in tracked | candidates
        if p.startswith(("src/", "tests/", "docs/", "examples/"))
        or p
        in (
            "pyproject.toml",
            "uv.lock",
            "requirements-build.lock",
            "README.md",
            "AGENTS.md",
            ".gitignore",
            ".dockerignore",
            ".python-version",
            "LICENSE",
            "aah",
        )
    )
    manifests = {}
    for name, paths in [
        ("worktree", selected),
        ("head", git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()),
    ]:
        destination = output / name
        destination.mkdir(mode=0o700)
        manifest = {}
        for relative in paths:
            if relative not in selected or ".." in Path(relative).parts:
                continue
            if name == "worktree":
                raw, _ = read_regular(repository, relative, 16 * 1024**2, reject_hardlinks=True)
            else:
                raw = git("show", "HEAD:" + relative)
            path = destination / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(raw)
            manifest[relative] = hashlib.sha256(raw).hexdigest()
        manifests[name] = manifest
    report = {
        "head": git("rev-parse", "HEAD").decode().strip(),
        "origin_main_cached": git("rev-parse", "origin/main").decode().strip(),
        "snapshots": manifests,
        "head_analysis": deployment_audit(output / "head"),
        "worktree_analysis": deployment_audit(output / "worktree"),
        "commit_candidates_for_review_only": [
            p for p in selected if manifests["head"].get(p) != manifests["worktree"].get(p)
        ],
        "clean_install": "NOT_TESTED",
        "build": "NOT_TESTED",
        "no_commit_or_push": True,
        "note": "Source export is not an installed wheel. Review all pre-existing changes before any staging.",
    }
    (output / "distribution-report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    main(args.repository, args.output)
