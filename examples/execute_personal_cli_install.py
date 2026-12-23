"""Execute only a new explicitly approved Personal install; never auto-approve."""

import argparse
import json
from pathlib import Path

from adaptive_agent_harness.porting.personal_install_executor import execute_personal_install


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--approval-sha256", required=True)
    args = parser.parse_args()
    result = execute_personal_install(args.plan, args.approval, args.approval_sha256)
    print(json.dumps(result, indent=2))
    return 0 if result["state"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
