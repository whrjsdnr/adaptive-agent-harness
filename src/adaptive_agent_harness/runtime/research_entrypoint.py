"""Reviewed in-container wrapper; invoked only by an approved OCI execution.

Run with python3 -I -S. This file is copied as a Harness support file. It executes
the unmodified installed console script, rather than replacing Agent logic.
"""

import contextlib
import hashlib
import importlib.metadata
import io
import json
import os
import platform
import resource
import runpy
import sys
import time
from pathlib import Path


class BoundedOutput(io.StringIO):
    def write(self, value):
        if self.tell() + len(value) > 1024**2:
            raise ValueError("RESEARCH_STDOUT_LIMIT")
        return super().write(value)


def save(path: Path, value: dict) -> None:
    raw = (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def verify_environment(root: Path, source: Path, manifest: dict) -> dict:
    if sys.version_info[:2] != (3, 12) or platform.machine() != "x86_64":
        raise ValueError("RESEARCH_PYTHON_OR_ARCH_MISMATCH")
    for relative, expected in manifest["files"].items():
        path = root / relative
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("RESEARCH_OCI_PAYLOAD_MISMATCH")
    for relative, expected in manifest["source_files"].items():
        path = source / relative
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("RESEARCH_OCI_SOURCE_MISMATCH")
    console = root / "research-console.py"
    if hashlib.sha256(console.read_bytes()).hexdigest() != manifest["console_sha256"]:
        raise ValueError("RESEARCH_OCI_CONSOLE_MISMATCH")
    sys.path[:0] = [str(source / "src"), str(root / "python-env")]
    versions = {
        dist.metadata["Name"].lower().replace("_", "-"): dist.version
        for dist in importlib.metadata.distributions(path=[str(root / "python-env")])
    }
    if versions != manifest["required"]:
        raise ValueError("RESEARCH_OCI_VERSIONS_MISMATCH")
    # These imports are deliberately inside the approved namespace, never on
    # the preparation host. Import failure is not an Agent processing failure.
    import langgraph.graph  # noqa: F401
    from autonomous_research_agent.cli.main import app  # noqa: F401
    from autonomous_research_agent.schemas.search import ResearchSearchResult  # noqa: F401

    return {"python": sys.version, "architecture": platform.machine(), "versions": versions}


def main() -> None:
    sys.dont_write_bytecode = True
    root, source = Path("/opt/harness"), Path("/opt/agent")
    manifest = json.loads((root / "research-environment.json").read_bytes())
    environment = verify_environment(root, source, manifest)
    if sys.argv[1:] == ["--probe"]:
        print(json.dumps({"stage": "OCI_IMPORT_PROBE", "environment": environment}))
        return
    if sys.argv[1:]:
        raise ValueError("RESEARCH_UNREVIEWED_ARGUMENTS")
    if Path.cwd() != Path("/work") or any(Path("/work").iterdir()):
        raise ValueError("RESEARCH_PRIVATE_EMPTY_WORK_REQUIRED")
    question = manifest["question"]
    calls = set()

    def observe(frame, event, _argument):
        if event == "call":
            filename = frame.f_code.co_filename
            if filename.startswith(str(source / "src") + "/"):
                calls.add(str(Path(filename).relative_to(source)) + ":" + frame.f_code.co_name)
            elif "/langgraph/" in filename:
                calls.add("langgraph:observed")

    capture = BoundedOutput()
    started = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_SELF)
    original_argv, original_profile = sys.argv, sys.getprofile()
    try:
        sys.argv = ["research", "run", question, "--search-provider", "mock"]
        sys.setprofile(observe)
        with contextlib.redirect_stdout(capture):
            try:
                runpy.run_path(str(root / "research-console.py"), run_name="__main__")
            except SystemExit as exc:
                if exc.code not in (None, 0):
                    raise
    finally:
        sys.setprofile(original_profile)
        sys.argv = original_argv
    from autonomous_research_agent.schemas.search import ResearchSearchResult

    raw = capture.getvalue().encode()
    result = ResearchSearchResult.model_validate_json(raw)
    required_calls = {
        "src/autonomous_research_agent/cli/main.py:run",
        "src/autonomous_research_agent/engine/service.py:search_literature",
        "src/autonomous_research_agent/engine/search.py:run_search",
        "src/autonomous_research_agent/engine/search.py:finalize",
        "langgraph:observed",
    }
    if (
        not required_calls <= calls
        or result.original_question != question
        or result.execution_status not in {"completed", "partial"}
        or result.papers
        or not result.attempts
        or any(attempt.plan.providers != ["mock"] for attempt in result.attempts)
        or result.evidence_verified
        or result.claim_verified
    ):
        raise ValueError("RESEARCH_NATIVE_PROCESSING_PROOF_MISSING")
    after = resource.getrusage(resource.RUSAGE_SELF)
    save(Path("/work/research-result.json"), result.model_dump(mode="json"))
    save(
        Path("/work/aah-execution.json"),
        {
            "stage": "RESEARCH_NATIVE_CLI_FINISHED",
            "environment": environment,
            "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
            "stdout_sha256": hashlib.sha256(raw).hexdigest(),
            "native_calls": sorted(calls),
            "elapsed_seconds": time.monotonic() - started,
            "cpu_seconds_after_import": after.ru_utime
            + after.ru_stime
            - before.ru_utime
            - before.ru_stime,
            "process_lifetime_peak_rss_bytes": after.ru_maxrss * 1024,
            "peak_rss_scope": "Wrapper and Agent in same process; excludes container total",
            "swap_peak_bytes": None,
            "real_retrieval_verified": False,
            "llm_inference_verified": False,
        },
    )
    print(capture.getvalue(), end="", flush=True)
    # The owned controller exports the completed files from private tmpfs before
    # container teardown. This bounded Harness grace is part of the 150s limit;
    # native CLI/LangGraph processing and the original Agent remain unchanged.
    hold_completed_exports()


def hold_completed_exports() -> None:
    time.sleep(10)


if __name__ == "__main__":
    main()
