"""Bounded source observations shared by Harness/Porting/optimization consumers.

Do not execute/import Agent code, read environment values or contact endpoints.
The legacy data analyzer supplies file observations; runtime necessity stays unknown.
"""

import ast
import hashlib
import os
import tomllib
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from adaptive_agent_harness.contracts import AgentProfile
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.data import safe_relative
from adaptive_agent_harness.contracts.requirements import (
    RequirementAnalysis,
    RequirementEvidence,
    SourceLocation,
)
from adaptive_agent_harness.contracts.requirements import (
    RequirementType as T,
)
from adaptive_agent_harness.data.local import regular_file, strict_json

from .data import AgentDataRequirementAnalyzer


class AgentRequirementAnalyzer:
    def __init__(
        self,
        *,
        max_files: int = 2000,
        max_file_bytes: int = 2_000_000,
        max_requirements: int = 10000,
    ):
        if min(max_files, max_file_bytes, max_requirements) <= 0:
            raise ValueError("POSITIVE_REQUIREMENT_LIMITS_REQUIRED")
        self.max_files, self.max_file_bytes = max_files, max_file_bytes
        self.max_requirements = min(max_requirements, 10000)

    def analyze(
        self, agent: AgentProfile, *, configuration_files: tuple[str, ...] = ()
    ) -> RequirementAnalysis:
        if not isinstance(configuration_files, tuple) or any(
            not isinstance(file, str) for file in configuration_files
        ):
            raise ValueError("INVALID_CONFIGURATION_FILE_INPUT")
        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        root = Path(agent.source.root)
        files = dict(agent.source.file_hashes)
        seen = set()
        items = {}
        profile_hash = content_hash(agent.model_dump(mode="json", exclude={"requirement_analysis"}))

        def read(name, expected=None):
            safe_relative(name)
            if name not in seen and len(seen) >= self.max_files:
                raise ValueError("REQUIREMENT_FILE_LIMIT")
            with regular_file(root, name) as stream:
                before = os.fstat(stream.fileno())
                if before.st_nlink != 1:
                    raise ValueError("REQUIREMENT_HARDLINK_DENIED")
                data = stream.read(self.max_file_bytes + 1)
                after = os.fstat(stream.fileno())
            if len(data) > self.max_file_bytes:
                raise ValueError("REQUIREMENT_FILE_SIZE_LIMIT")
            if (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("REQUIREMENT_SOURCE_CHANGED")
            digest = hashlib.sha256(data).hexdigest()
            expected = expected or files.get(name)
            if expected is not None and digest != expected:
                raise ValueError("REQUIREMENT_SOURCE_CHANGED")
            seen.add(name)
            files[name] = digest
            return data

        # Revalidate every legacy analyzed byte, not only Python source.
        for name, digest in agent.source.file_hashes.items():
            read(name, digest)

        def add(
            kind,
            name=None,
            value=None,
            *,
            file=None,
            line=None,
            column=None,
            selector=None,
            status="STATIC_OBSERVED",
            reason=None,
        ):
            location = (
                SourceLocation(line=line, column=column, selector=selector)
                if file is not None
                else None
            )
            evidence = (
                "UNVERIFIED"
                if status == "UNKNOWN"
                else "DECLARED"
                if status == "DECLARED"
                else "STATIC"
            )
            reason = reason or (
                "NO_STATIC_EVIDENCE"
                if status == "UNKNOWN"
                else "DECLARATION"
                if status == "DECLARED"
                else "RUNTIME_MEANING_UNCONFIRMED"
                if status == "INFERRED"
                else "SYNTAX_OBSERVED"
            )
            values = dict(
                requirement_type=kind,
                source_file=file,
                source_location=location,
                source_sha256=files.get(file),
                evidence_type=evidence,
                confidence="UNKNOWN"
                if status == "UNKNOWN"
                else "MEDIUM"
                if status == "INFERRED"
                else "HIGH",
                verification_status=status,
                name=name,
                value=value,
                reason=reason,
            )
            key = content_hash(
                {
                    "profile": profile_hash,
                    **{
                        k: v.model_dump(mode="json") if isinstance(v, SourceLocation) else v
                        for k, v in values.items()
                    },
                }
            )
            try:
                item = RequirementEvidence(requirement_id=uuid5(NAMESPACE_URL, key), **values)
            except ValidationError:
                # Never copy unsafe literals/source text into diagnostics.
                if name is None and value is None:
                    raise
                add(
                    kind,
                    file=file,
                    line=line,
                    column=column,
                    selector=selector,
                    status="UNKNOWN",
                    reason="SENSITIVE_REFERENCE_OMITTED",
                )
                return
            items[str(item.requirement_id)] = item
            if len(items) > self.max_requirements:
                raise ValueError("REQUIREMENT_COUNT_LIMIT")

        def legacy_source(source):
            file, _, position = source.partition(":")
            if file not in files:
                return dict(status="DECLARED")
            return dict(
                file=file,
                **(
                    {"line": int(position)}
                    if position.isdigit()
                    else {"selector": position or "file"}
                ),
            )

        if agent.requirements.python_specifier.value is not None:
            fact = agent.requirements.python_specifier
            where = (
                legacy_source(fact.source)
                if fact.evidence.value == "STATIC"
                else dict(status="DECLARED")
            )
            add(T.RUNTIME, "python", fact.value, **where)
        for entry in agent.entrypoints:
            add(T.ENTRYPOINT, entry.kind, entry.value, **legacy_source(entry.source))
        for dependency in agent.dependencies:
            add(
                T.DEPENDENCY,
                dependency.name,
                dependency.specifier or None,
                **legacy_source(dependency.source),
            )
        for variable in agent.environment_variables:
            add(T.ENVIRONMENT, variable.name, **legacy_source(variable.source))
        for unknown in agent.unknowns:
            prefix = "Dynamic environment variable name: "
            if unknown.startswith(prefix):
                location = unknown.removeprefix(prefix)
                file, _, line = location.rpartition(":")
                if file in files and line.isdigit():
                    add(
                        T.ENVIRONMENT,
                        file=file,
                        line=int(line),
                        status="UNKNOWN",
                        reason="DYNAMIC_OR_UNSUPPORTED",
                    )
        for interface in agent.configuration_interfaces:
            add(T.CONFIGURATION, interface.name, **legacy_source(interface.source))
        for kind, field in (
            (T.CPU, "min_cpu_cores"),
            (T.MEMORY, "min_ram_bytes"),
            (T.GPU, "gpu_required"),
            (T.GPU, "cuda_required"),
        ):
            fact = getattr(agent.requirements, field)
            if fact.value is not None:
                add(kind, field, str(fact.value), status="DECLARED")

        data = AgentDataRequirementAnalyzer().analyze(agent)
        for observation in data.observations:
            file, _, position = observation.location.rpartition(":")
            if file not in files or not position.isdigit():
                continue
            where = dict(file=file, line=int(position))
            if observation.kind in ("READ", "WRITE"):
                add(T.FILESYSTEM, observation.kind, observation.name, status="INFERRED", **where)
                add(
                    T.DATA_INPUT if observation.kind == "READ" else T.DATA_OUTPUT,
                    observation.kind,
                    observation.name,
                    status="INFERRED",
                    **where,
                )
            elif observation.kind == "DYNAMIC_PATH":
                add(
                    T.FILESYSTEM,
                    file=file,
                    line=int(position),
                    status="UNKNOWN",
                    reason="DYNAMIC_OR_UNSUPPORTED",
                )

        for file in agent.python_files:
            try:
                tree = ast.parse(read(file, agent.source.file_hashes.get(file)), filename=file)
            except (SyntaxError, RecursionError):
                continue
            self._python(tree, file, add)

        candidates = set(configuration_files)
        if len(candidates) > 32:
            raise ValueError("CONFIGURATION_FILE_COUNT_LIMIT")
        # Conventional names are candidates, not proof of a required configuration.
        for name in ("config.json", "settings.json", "config.toml", "settings.toml"):
            if (root / name).exists() or (root / name).is_symlink():
                candidates.add(name)
        for file in sorted(candidates):
            suffix = Path(file).suffix.lower()
            if suffix not in {".json", ".toml", ".ini", ".cfg", ".yaml", ".yml"}:
                raise ValueError("UNSUPPORTED_CONFIGURATION_FILE")
            body = read(file)
            try:
                if suffix == ".json":
                    config = strict_json(body.decode("utf-8-sig"))
                elif suffix == ".toml":
                    config = tomllib.loads(body.decode("utf-8-sig"))
                else:
                    raise ValueError("UNSUPPORTED_CONFIG_FORMAT")
            except (ValueError, UnicodeError, RecursionError):
                add(
                    T.CONFIGURATION,
                    file=file,
                    line=1,
                    status="UNKNOWN",
                    reason="DYNAMIC_OR_UNSUPPORTED",
                )
                continue
            add(
                T.CONFIGURATION,
                "configuration-file-candidate",
                file=file,
                line=1,
                status="INFERRED",
            )
            self._configuration(config, file, add)
        for kind in T:
            if not any(item.requirement_type == kind for item in items.values()):
                add(kind, status="UNKNOWN")
        return RequirementAnalysis(
            agent_id=agent.agent_id,
            agent_source_sha256=agent.source.content_sha256,
            profile_sha256=profile_hash,
            analyzed_files=files,
            requirements=tuple(sorted(items.values(), key=lambda item: str(item.requirement_id))),
            data_requirement_sha256=content_hash(data.model_dump(mode="json")),
        )

    @staticmethod
    def _python(tree: ast.AST, file: str, add) -> None:
        aliases = {}
        # Imported names with any visible assignment/parameter re-binding are ambiguous.
        rebound = {
            n.id
            for n in ast.walk(tree)
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))
        }
        rebound |= {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)}
        rebound |= {
            n.name
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        rebound |= {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ExceptHandler) and node.name
        }
        bindings = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    local = alias.asname or (
                        alias.name if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
                    )
                    target = (
                        (node.module or "") + "." + alias.name
                        if isinstance(node, ast.ImportFrom)
                        else alias.name
                    )
                    bindings.setdefault(local, set()).add(target)
        rebound |= {name for name, targets in bindings.items() if len(targets) > 1}
        wildcard_import = any(
            isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)
            for node in ast.walk(tree)
        )
        if wildcard_import:
            rebound.update(bindings)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".")[0]
                    if local not in rebound:
                        aliases[local] = alias.name if alias.asname else local
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    if (alias.asname or alias.name) not in rebound:
                        aliases[alias.asname or alias.name] = node.module + "." + alias.name

        def symbol(node):
            if isinstance(node, ast.Name):
                return aliases.get(node.id, "")
            if isinstance(node, ast.Attribute):
                parent = symbol(node.value)
                return parent + "." + node.attr if parent else ""
            return ""

        apis = {
            "requests.get",
            "requests.post",
            "requests.put",
            "requests.delete",
            "requests.request",
            "httpx.get",
            "httpx.post",
            "urllib.request.urlopen",
            "urllib.request.Request",
        }
        models = {
            "joblib.load",
            "pickle.load",
            "torch.load",
            "torch.jit.load",
            "onnxruntime.InferenceSession",
            "lightgbm.Booster",
        }
        tasks = {
            "threading.Thread",
            "multiprocessing.Process",
            "asyncio.create_task",
            "asyncio.ensure_future",
            "concurrent.futures.ThreadPoolExecutor",
            "concurrent.futures.ProcessPoolExecutor",
        }
        tools = {"subprocess.run", "subprocess.Popen", "subprocess.call", "os.system", "os.execv"}
        for node in ast.walk(tree):
            where = dict(
                file=file, line=getattr(node, "lineno", 1), column=getattr(node, "col_offset", 0)
            )
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    name = node.module if isinstance(node, ast.ImportFrom) else alias.name
                    if name:
                        add(T.DEPENDENCY, name, status="INFERRED", **where)
            if isinstance(node, ast.While):
                add(T.PERSISTENCE, "while-loop", status="INFERRED", **where)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in node.decorator_list:
                    decorated = symbol(
                        decorator.func if isinstance(decorator, ast.Call) else decorator
                    )
                    if decorated and decorated.split(".")[-1] in ("tool", "function_tool"):
                        add(T.TOOL, decorated, file=file, line=decorator.lineno, status="INFERRED")
            if not isinstance(node, ast.Call):
                continue
            name = symbol(node.func)
            if any(keyword.arg == "tools" for keyword in node.keywords):
                add(T.TOOL, "tools-argument-marker", status="INFERRED", **where)
            if isinstance(node.func, ast.Attribute) and node.func.attr in (
                "run_forever",
                "serve_forever",
            ):
                add(T.PERSISTENCE, "service-loop-marker", status="INFERRED", **where)
            if name in (
                "pandas.read_csv",
                "pandas.read_json",
                "numpy.load",
                "numpy.loadtxt",
                "numpy.genfromtxt",
            ):
                argument = (
                    node.args[0]
                    if node.args
                    else next(
                        (
                            k.value
                            for k in node.keywords
                            if k.arg in ("filepath_or_buffer", "file", "fname")
                        ),
                        None,
                    )
                )
                value = None
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    try:
                        value = safe_relative(argument.value)
                    except ValueError:
                        pass
                add(T.DATA_INPUT, name, value, status="INFERRED", **where)
                add(T.FILESYSTEM, "READ", value, status="INFERRED", **where)
            if name in apis:
                add(T.EXTERNAL_API, name, **where)
                add(T.NETWORK, "API-call-site", status="INFERRED", **where)
            if name in models:
                argument = (
                    node.args[0]
                    if node.args
                    else next(
                        (
                            k.value
                            for k in node.keywords
                            if k.arg in ("model_file", "path", "filename", "model_path")
                        ),
                        None,
                    )
                )
                value = None
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    try:
                        value = safe_relative(argument.value)
                    except ValueError:
                        pass
                add(T.MODEL_ARTIFACT, name, value, status="INFERRED", **where)
            if name in tasks:
                add(T.BACKGROUND_TASK, name, status="INFERRED", **where)
            if name in tools:
                add(T.TOOL, name, **where)
            if name.startswith(("socket.", "grpc.")):
                add(T.EXTERNAL_SERVICE, name, status="INFERRED", **where)
                add(T.NETWORK, "service-call-site", status="INFERRED", **where)
            if name.startswith(("torch.cuda.", "tensorflow.config.")):
                add(T.GPU, name, status="INFERRED", **where)
            if name.startswith("logging.") or name == "print":
                add(T.LOG_OUTPUT, name, status="INFERRED", **where)
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "print"
                and "print" not in rebound
            ):
                add(T.LOG_OUTPUT, "print", status="INFERRED", **where)
            if isinstance(node.func, ast.Attribute) and node.func.attr in (
                "bind_tools",
                "tool_calls",
                "invoke_tool",
                "call_tool",
            ):
                add(T.TOOL, "tool-interface-marker", status="INFERRED", **where)

    @staticmethod
    def _configuration(config, file, add) -> None:
        keys = {
            "data_source": T.DATA_INPUT,
            "input_path": T.DATA_INPUT,
            "output_path": T.DATA_OUTPUT,
            "pipeline": T.DATA_PIPELINE,
            "endpoint": T.EXTERNAL_API,
            "base_url": T.EXTERNAL_API,
            "service": T.EXTERNAL_SERVICE,
            "tools": T.TOOL,
            "model_path": T.MODEL_ARTIFACT,
            "model_file": T.MODEL_ARTIFACT,
            "log_file": T.LOG_OUTPUT,
            "cpu_cores": T.CPU,
            "ram_bytes": T.MEMORY,
            "gpu": T.GPU,
            "background": T.BACKGROUND_TASK,
            "daemon": T.PERSISTENCE,
        }
        pending = [(config, "root")]
        count = 0
        while pending:
            value, location = pending.pop()
            count += 1
            if count > 10000:
                raise ValueError("CONFIGURATION_NODE_LIMIT")
            if isinstance(value, dict):
                for index, (key, child) in enumerate(value.items()):
                    position = location + f".entry[{index}]"
                    # Structural indexes identify locations without exposing arbitrary keys.
                    if key in keys:
                        add(
                            keys[key],
                            "configuration-key:" + key,
                            file=file,
                            selector=position,
                            status="INFERRED",
                        )
                    if isinstance(child, (dict, list)):
                        pending.append((child, position + ".value"))
            elif isinstance(value, list):
                pending.extend(
                    (v, location + f"[{index}]")
                    for index, v in enumerate(value)
                    if isinstance(v, (dict, list))
                )
