"""Shared stdlib-only PEP 427 mapping and static uv-launcher verification.

No installed code or entry point is imported/executed. Unknown layouts fail closed.
"""

import ast
import re
from pathlib import PurePosixPath

SITE = "lib/python3.12/site-packages"


def relative(value):
    p = PurePosixPath(value)
    if (
        not value
        or p.is_absolute()
        or any(x in ("", ".", "..") for x in value.split("/"))
        or "\\" in value
        or "\x00" in value
    ):
        raise ValueError("INSTALL_LAYOUT_ESCAPE")
    return p


def destination(member, stem, distribution):
    parts = relative(member).parts
    if parts[0].endswith(".data"):
        if parts[0] != stem + ".data" or len(parts) < 3:
            raise ValueError("INSTALL_DATA_IDENTITY_MISMATCH")
        kind, tail = parts[1], "/".join(parts[2:])
        if kind in ("purelib", "platlib"):
            path = SITE + "/" + tail
        elif kind == "data":
            if parts[2] in ("bin", "lib", "lib64", "include", "pyvenv.cfg", ".lock"):
                raise ValueError("INSTALL_DATA_RESERVED_DESTINATION")
            path = tail
        elif kind == "headers":
            path = "include/site/python3.12/" + distribution + "/" + tail
        elif kind == "scripts":
            if len(parts) != 3:
                raise ValueError("NESTED_DATA_SCRIPT_NOT_SUPPORTED")
            path = "bin/" + tail
        else:
            raise ValueError("UNSUPPORTED_INSTALL_DATA_SCHEME")
    else:
        path = SITE + "/" + member
    p = relative(path)
    if any(x.lower().split(".")[0] in ("sitecustomize", "usercustomize") for x in p.parts):
        raise ValueError("INSTALL_STARTUP_MODULE_DENIED")
    if p.parts[0] == "bin" and (
        p.name.startswith(("python", "activate")) or p.name in ("_virtualenv.py",)
    ):
        raise ValueError("INSTALL_RESERVED_SCRIPT")
    return path


def console_target(value):
    # Legacy extras are declaration metadata, never arbitrary executable arguments.
    match = re.fullmatch(
        r"\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*(?:\[[A-Za-z0-9_, .-]+\])?\s*",
        value,
        flags=re.ASCII,
    )
    if not match:
        raise ValueError("UNSAFE_CONSOLE_ENTRYPOINT")
    return match.groups()


def launcher_body(module, attribute):
    root = attribute.split(".")[0]
    return f"""# -*- coding: utf-8 -*-
import sys
from {module} import {root}
if __name__ == "__main__":
    if sys.argv[0].endswith("-script.pyw"):
        sys.argv[0] = sys.argv[0][:-11]
    elif sys.argv[0].endswith(".exe"):
        sys.argv[0] = sys.argv[0][:-4]
    sys.exit({attribute}())
"""


def strip_python_header(body, interpreter):
    direct = ("#!" + interpreter + "\n").encode()
    if body.startswith(direct):
        return body[len(direct) :]
    # Pinned uv always quotes even shell-safe paths. No arbitrary shell is accepted.
    quoted = "'" + interpreter.replace("'", "'\"'\"'") + "'"
    trampoline = ("#!/bin/sh\n" + "'''exec' " + quoted + ' "$0" "$@"\n' + "' '''\n").encode()
    if body.startswith(trampoline):
        return body[len(trampoline) :]
    raise ValueError("UNREVIEWED_SCRIPT_INTERPRETER")


def validate_console(body, interpreter, module, attribute):
    # Parsing and comparing ASTs never imports the target, nor runs this launcher.
    actual = ast.parse(strip_python_header(body, interpreter).decode("utf-8"))
    expected = ast.parse(launcher_body(module, attribute))
    if ast.dump(actual, include_attributes=False) != ast.dump(expected, include_attributes=False):
        raise ValueError("GENERATED_CONSOLE_SCRIPT_CHANGED")
