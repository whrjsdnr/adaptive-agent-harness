"""Fixed parallel fixture entry; CPU affinity applies to all spawned descendants."""

import json
import os
import resource
import runpy
import sys
from pathlib import Path


def main():
    root = Path.cwd()
    config = json.loads((root / "execution.json").read_bytes())
    if (
        set(config) != {"cpu_affinity", "workers"}
        or config["workers"] not in (1, 2, 4)
        or not 1 <= len(config["cpu_affinity"]) <= 4
    ):
        raise ValueError("PARALLEL_ENTRY_SCOPE")
    os.environ.clear()
    os.environ.update(PATH="/usr/bin:/bin", LANG="C", PYTHONHASHSEED="0")
    os.sched_setaffinity(0, config["cpu_affinity"])
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    sys.argv = ["app.py", "--workers", str(config["workers"]), "--rounds", "1000"]
    runpy.run_path(str(root / "app.py"), run_name="__main__")


if __name__ == "__main__":
    main()
