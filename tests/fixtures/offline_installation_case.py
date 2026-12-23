"""Inert installation payload; importing it is deliberately an error."""

import base64
import csv
import hashlib
import io
import zipfile
from pathlib import Path

from adaptive_agent_harness.contracts.environment import DependencyResolution
from adaptive_agent_harness.porting.dependencies import inspect_wheel


def write_fixture_wheel(inputs, spec, *, extra=None, invalid_record=False):
    filename = spec.dependencies.wheels[0].filename
    files = {
        "fixture_dependency/__init__.py": b'raise RuntimeError("INSTALLATION MUST NOT IMPORT ME")\n',
        "fixture_dependency-1.0.dist-info/METADATA": (
            b"Metadata-Version: 2.1\nName: fixture-dependency\nVersion: 1.0\nRequires-Python: >=3.12\n"
        ),
        "fixture_dependency-1.0.dist-info/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: handwritten-test-fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    if extra:
        files.update(extra)
    record = "fixture_dependency-1.0.dist-info/RECORD"
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    for path, body in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
        writer.writerow((path, "sha256=" + digest, str(len(body))))
    writer.writerow((record, "", ""))
    files[record] = b"not,a,valid,record\n" if invalid_record else output.getvalue().encode()
    # Only test fixture files are replaced; no acquired wheel is opened for writing.
    with zipfile.ZipFile(inputs / filename, "w") as archive:
        for path, body in files.items():
            archive.writestr(path, body)
    wheel = inspect_wheel(inputs, filename).artifact
    return spec.model_copy(update={"dependencies": DependencyResolution(wheels=(wheel,))})


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_batch_wheels(inputs, spec, *, count=39, invalid_last=False):
    """39 tiny inert packages, not SOC dependencies. Chain enforces prefix closure."""
    wheels = []
    for index in range(count):
        name = f"batch_fixture_{index:03d}"
        info = name + "-1.0.dist-info"
        data = name + "-1.0.data"
        files = {
            name + "/__init__.py": b'raise RuntimeError("MUST NEVER IMPORT OR EXECUTE FIXTURE")\n',
            info + "/METADATA": (
                f"Metadata-Version: 2.1\nName: {name.replace('_', '-')}\nVersion: 1.0\nRequires-Python: >=3.12\n"
                + (f"Requires-Dist: batch-fixture-{index - 1:03d}==1.0\n" if index else "")
            ).encode(),
            info + "/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        }
        if index == 0:
            files.update(
                {
                    data + "/data/share/fixture.txt": b"inert data\n",
                    data + "/purelib/relocated_fixture.txt": b"purelib\n",
                    data + "/platlib/relocated_platform.txt": b"platlib\n",
                    data + "/headers/fixture.h": b"/* inert */\n",
                    data
                    + "/scripts/fixture-script": b'#!python\nraise RuntimeError("NEVER EXECUTE SCRIPT")\n',
                    info
                    + "/entry_points.txt": f"[console_scripts]\nfixture-command = {name}:main\n".encode(),
                }
            )
        record = info + "/RECORD"
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for path, body in files.items():
            digest = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
            writer.writerow((path, "sha256=" + digest, len(body)))
        writer.writerow((record, "", ""))
        files[record] = (
            b"bad,record,row,extra\n"
            if invalid_last and index == count - 1
            else output.getvalue().encode()
        )
        filename = name + "-1.0-py3-none-any.whl"
        with zipfile.ZipFile(inputs / filename, "w") as archive:
            for path, body in files.items():
                archive.writestr(path, body)
        wheels.append(inspect_wheel(inputs, filename).artifact)
    return spec.model_copy(update={"dependencies": DependencyResolution(wheels=tuple(wheels))})


def fixture_batches(plan, split=35):
    from adaptive_agent_harness.contracts.installation_review import InstallationBatch

    wheels = plan.specification.dependencies.wheels
    result = []
    for index, group in enumerate((wheels[:split], wheels[split:]), 1):
        if not group:
            continue
        argv = list(plan.commands[1].argv)
        argv[-1] = str(Path(plan.candidate_root) / "readonly" / f"batch-{index}.lock")
        result.append(
            InstallationBatch(
                index=index,
                names=tuple(w.name for w in group),
                argv=tuple(argv),
                requirements_lock="".join(
                    f"{w.name}=={w.version} --hash=sha256:{w.sha256}\n" for w in group
                ),
            )
        )
    return tuple(result)
