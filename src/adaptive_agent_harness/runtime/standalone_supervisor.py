"""Generated simulation Harness; reuses the original Gazebo/PX4/DDS lifecycle."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path


def main():
    spec = importlib.util.spec_from_file_location(
        "preserved_supervisor", "/opt/harness/simulation_supervisor_base.py"
    )
    base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base)
    binding = json.loads(Path("/opt/harness/agent-binding.json").read_bytes())
    original = base.commands
    base.gazebo_tool = lambda: "/opt/aah-tools/gz"
    os.environ["PATH"] = "/opt/aah-tools:" + os.environ["PATH"]

    def commands(digest):
        if binding["profile_sha256"] != digest:
            raise ValueError("STANDALONE_PROFILE_CHANGED")
        return tuple(
            (
                name,
                ["/usr/bin/python3", "-B", "-u", "/opt/harness/standalone_agent.py"]
                if name == "ros"
                else argv,
            )
            for name, argv in original(digest)
        )

    base.commands = commands
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = base.main()
    if len(captured.getvalue().encode()) > 1024**2:
        raise ValueError("STANDALONE_OUTPUT_LIMIT")
    envelope = json.loads(captured.getvalue())
    if code == 0:
        root = Path("/opt/harness-package")
        config_raw = (root / "harness.yaml").read_bytes()
        package_raw = (root / "manifest.json").read_bytes()
        config = json.loads(config_raw)
        envelope["standalone"] = {
            "harness_id": config["harness_id"],
            "container_argv": config["argv"],
            "specification_file_sha256": hashlib.sha256(config_raw).hexdigest(),
            "package_manifest_sha256": hashlib.sha256(package_raw).hexdigest(),
            "binding_sha256": hashlib.sha256(
                Path("/opt/harness/agent-binding.json").read_bytes()
            ).hexdigest(),
            "agent": json.loads(Path("/work/standalone-agent.json").read_bytes()),
        }
    print(json.dumps(envelope, allow_nan=False), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
