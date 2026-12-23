"""Private, bounded Choice evidence independent of runtime safety acceptance."""

import hashlib
import json
import os
import stat
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular


def preserve_choice(executor, request, approval, report, status, identity):
    raw = report.get("worker_output")
    if (raw is None and not report.get("worker_output_produced")) or identity is None:
        return None
    states = ["RESULT_PRODUCED"]
    summary = {
        "request_sha256": request.digest,
        "approval_id": str(approval.approval_id),
        "approval_sha256": content_hash(approval.model_dump(mode="json")),
        "input_sha256": request.context.digest,
        "model_sha256": request.plan.model.weights_sha256,
        "model_manifest_sha256": content_hash(
            [f.model_dump(mode="json") for f in request.plan.model_files]
        ),
        "candidate_set_sha256": request.context.scoring.candidate_set_sha256,
        "execution_authority": False,
    }
    # Invalid/untrusted output never contributes candidate values or raw text.
    try:
        if len(json.dumps(raw, allow_nan=False).encode()) > request.plan.max_output_bytes:
            raise ValueError("WORKER_OUTPUT_LIMIT")
        result = executor.output_type.model_validate(raw)
        executor.validate_output(request, result)
        states.append("RESULT_VALIDATED")
        summary["probabilities"] = [
            p.model_dump(mode="json") for p in result.choice_signal.probabilities
        ]
        summary["initialization_ms"] = result.initialization_ms
        summary["inference_ms"] = result.inference_ms
        summary["cpu_seconds"] = result.cpu_seconds
    except (ValueError, TypeError):
        pass
    safe = status == "SUCCESS" and states[-1] == "RESULT_VALIDATED"
    states.append("SAFETY_VERIFIED" if safe else "RESULT_QUARANTINED")
    summary["states"] = states
    data = (json.dumps(summary, allow_nan=False, sort_keys=True) + "\n").encode()
    if len(data) > 16384:
        raise ValueError("PERSONAL_RESULT_SUMMARY_LIMIT")
    root = Path(request.output_root)
    no_symlink_ancestors(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            (info.st_dev, info.st_ino) != identity
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("PERSONAL_RESULT_DIRECTORY_CHANGED")
        out = os.open(
            "choice-result-summary.json",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=fd,
        )
        with os.fdopen(out, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("PERSONAL_RESULT_FILE_INVALID")
        actual, _ = read_regular(
            root,
            "choice-result-summary.json",
            16384,
            reject_hardlinks=True,
            expected_owner=os.getuid(),
        )
        if actual != data:
            raise ValueError("PERSONAL_RESULT_CHANGED")
        os.fsync(fd)
    finally:
        os.close(fd)
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "states": [*states, "RESULT_ACCEPTED"] if safe else states,
    }
