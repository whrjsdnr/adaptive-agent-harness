"""Source bootstrap review writer; never executes the proposed installation commands."""

import argparse
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.personal_cli_installation import (
    PersonalInstallRequest,
    PersonalInstallReview,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.personal_cli_installation import prepare_personal_install


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--review-dir", type=Path, required=True)
    args = parser.parse_args()
    path = args.request.absolute()
    raw, _ = read_regular(path.parent, path.name, 1048576, reject_hardlinks=True)
    request = PersonalInstallRequest.model_validate_json(raw)
    root = args.review_dir.absolute()
    no_symlink_ancestors(root)
    root.resolve(strict=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("REVIEW_DIRECTORY_MUST_BE_PRIVATE")
    if request.requirements_path != str(root / "requirements.lock"):
        raise ValueError("REVIEW_LOCK_PATH_MISMATCH")
    for name in ("plan.json", "review.json", "requirements.lock"):
        if (root / name).exists() or (root / name).is_symlink():
            raise ValueError("REVIEW_OUTPUT_COLLISION")
    plan = prepare_personal_install(request)
    review = PersonalInstallReview(
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    for name, body in (
        ("plan.json", plan.model_dump_json(indent=2)),
        ("review.json", review.model_dump_json(indent=2)),
        ("requirements.lock", plan.requirements_lock),
    ):
        with (root / name).open("x") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(body + "\n" if name != "requirements.lock" else body)
    print("REVIEW_REQUIRED: no installation performed; venv is not a sandbox.")


if __name__ == "__main__":
    main()
