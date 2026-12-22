"""The generator of the client library ``hagent`` (design-code-first 10.3).

The client library is the Python package ``hagent`` in ``client/``. Its tool
modules come from the tool registry of the app: one module for each tool
group of ``CODE_TOOL_NAMES`` (``ha``, ``knowledge``, ``llm``, ``output`` and
``peer``), with one typed function for each tool. ``_models.py`` holds a
Pydantic model of the arguments of each tool. A function validates its
arguments with the model before it sends them. The model has the JSON types
of the schema of the tool, not each constraint: the executor validates the
arguments again with the model of the tool, and the scope check runs only
in the app.

``_commands.py`` holds the specs of the tools of the ``hagent`` program
(TASK-84): the code tools and the CLI tools of a turn
(``conversation_tools.CLI_TOOLS``), with the JSON types, the defaults and
the allowed values of each argument. The program builds its options from
them.

Run ``python -m hagent_app.client_library.generate`` after a change of a code tool. A
test fails when the files in ``client/`` do not match the registry. The
output passes ``ruff format`` and ``ruff check`` as it is.
"""

from __future__ import annotations

import json
import keyword
import sys
import textwrap
from pathlib import Path
from typing import Any

from hagent_app.tools.base import Tool
from hagent_app.tools.executor import CODE_TOOL_NAMES, SURFACE_TOOLS

PACKAGE = Path(__file__).resolve().parents[4] / "client" / "src" / "hagent"
_NOTE = "The app generates this file from its tool registry. Do not edit it."
_WIDTH = 88
# The most arguments of a function for ruff (PLR0913).
_MAX_ARGS = 5
_SIMPLE = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "null": "None",
}


def code_tools() -> list[Tool]:
    """The tools of ``CODE_TOOL_NAMES``, by name."""
    return sorted(
        (t for t in SURFACE_TOOLS if t.name in CODE_TOOL_NAMES), key=lambda t: t.name
    )


def cli_tools() -> list[Tool]:
    """The tools of the ``hagent`` program: the code tools and the CLI
    tools of a turn."""
    from hagent_app.code.conversation_tools import CLI_TOOLS  # noqa: PLC0415 - cycle

    return [*code_tools(), *sorted(CLI_TOOLS, key=lambda t: t.name)]


def _json_types(schema: dict[str, Any]) -> list[str]:
    """The JSON types of a schema: ``string``, ``integer``, ``number``,
    ``boolean``, ``array``, ``object``, ``null``, or ``any``."""
    options = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(options, list):
        found: list[str] = []
        for option in options:
            found += [t for t in _json_types(option) if t not in found]
        return found
    kind = schema.get("type")
    if isinstance(kind, str):
        return [kind]
    if isinstance(kind, list):
        return [str(k) for k in kind]
    if "$ref" in schema:
        return ["object"]
    return ["any"]


def _choices(schema: dict[str, Any]) -> list[Any] | None:
    if isinstance(schema.get("enum"), list):
        return list(schema["enum"])
    for option in schema.get("anyOf") or []:
        if isinstance(option, dict) and isinstance(option.get("enum"), list):
            return list(option["enum"])
    return None


def _spec(tool: Tool) -> dict[str, Any]:
    schema = tool.args_model.model_json_schema()
    required = set(schema.get("required", []))
    args = []
    for name, prop in schema.get("properties", {}).items():
        arg: dict[str, Any] = {
            "name": name,
            "types": _json_types(prop),
            "required": name in required,
        }
        if "default" in prop:
            arg["default"] = prop["default"]
        choices = _choices(prop)
        if choices is not None:
            arg["choices"] = choices
        if prop.get("description"):
            arg["help"] = " ".join(str(prop["description"]).split())
        args.append(arg)
    return {
        "description": " ".join((tool.code_description or tool.description).split()),
        "writes": bool(tool.writes),
        "args": args,
    }


def _commands() -> str:
    specs = {tool.name: _spec(tool) for tool in cli_tools()}
    data = json.dumps(specs, indent=1, ensure_ascii=False, sort_keys=True)
    data = data.replace('"""', "\\u0022\\u0022\\u0022")
    lines = [
        *_header("The tools of the ``hagent`` program and their arguments."),
        "# ruff: noqa: E501",
        "",
        "import json",
        "from typing import Any",
        "",
        f'_DATA = r"""{data}"""',
        "TOOLS: dict[str, Any] = json.loads(_DATA)",
    ]
    return "\n".join(lines) + "\n"


def _class_name(tool: str) -> str:
    return "".join(
        part.capitalize() for chunk in tool.split(".") for part in chunk.split("_")
    )


def _types(schema: dict[str, Any], container: str) -> list[str]:
    """The Python types of a JSON schema, as a list of union members.

    ``container`` prefixes list and dict (``builtins.`` in a module whose
    functions can shadow them). ``["Any"]`` stands for any value.
    """
    options = schema.get("anyOf")
    if isinstance(options, list):
        found: list[str] = []
        for option in options:
            found += [t for t in _types(option, container) if t not in found]
        return ["Any"] if "Any" in found else found
    kind = schema.get("type")
    if kind in _SIMPLE:
        return [_SIMPLE[kind]]
    if kind == "array":
        return [f"{container}list[Any]"]
    if kind == "object" or "$ref" in schema:
        return [f"{container}dict[str, Any]"]
    return ["Any"]


def _fields(tool: Tool, container: str) -> list[tuple[str, list[str], bool]]:
    """The name, the type members and the required flag of each argument."""
    schema = tool.args_model.model_json_schema()
    required = set(schema.get("required", []))
    found = []
    for name, prop in schema.get("properties", {}).items():
        if not name.isidentifier() or keyword.iskeyword(name):
            msg = f"{tool.name}: the argument {name!r} is not a Python name"
            raise ValueError(msg)
        found.append((name, _types(prop, container), name in required))
    return found


def _union(members: list[str], *extra: str) -> str:
    """A union with ``extra`` before ``None``: ``None`` comes last."""
    if members == ["Any"]:
        return "Any"
    body = [m for m in members if m != "None"] + list(extra)
    if "None" in members:
        body.append("None")
    return " | ".join(body)


def _header(doc: str) -> list[str]:
    return [f'"""{doc}', "", _NOTE, '"""', ""]


def _models() -> str:
    lines = [
        *_header("The argument models of the tools of the client library."),
        "from typing import Any",
        "",
        "from pydantic import BaseModel, ConfigDict",
        "",
        "",
        "class _Args(BaseModel):",
        '    model_config = ConfigDict(extra="forbid", strict=True)',
    ]
    for tool in code_tools():
        lines += ["", "", f"class {_class_name(tool.name)}(_Args):"]
        fields = _fields(tool, "")
        lines.append(f'    """The arguments of ``{tool.name}``."""')
        if fields:
            lines.append("")
        for name, members, required in fields:
            if required:
                lines.append(f"    {name}: {_union(members)}")
            else:
                optional = members if "None" in members else [*members, "None"]
                lines.append(f"    {name}: {_union(optional)} = None")
    return "\n".join(lines) + "\n"


def _docstring(text: str) -> list[str]:
    text = " ".join(text.replace('"""', "'''").split())
    if not text:
        return []
    if len(text) <= _WIDTH - 10:
        return [f'    """{text}"""']
    lines = textwrap.wrap(
        text, _WIDTH, initial_indent='    """', subsequent_indent="    "
    )
    return [*lines, '    """']


def _return(tool: Tool) -> list[str]:
    args = f'"{tool.name}", _models.{_class_name(tool.name)}, locals()'
    line = f"    return call({args})"
    if len(line) <= _WIDTH:
        return [line]
    return ["    return call(", f"        {args}", "    )"]


def _group(group: str, tools: list[Tool]) -> str:
    names = [t.name.split(".", 1)[1] for t in tools]
    signatures = [_fields(t, "builtins.") for t in tools]
    text = " ".join(m for fields in signatures for _, ms, _ in fields for m in ms)
    optional = any(not required for f in signatures for _, _, required in f)
    imports = ["import builtins"] if "builtins." in text else []
    imports.append("from typing import Any")
    helpers = "UNSET, Unset, call" if optional else "call"
    lines = [
        *_header(f"The ``{group}`` tools of the client library."),
        *imports,
        "",
        "from hagent import _models",
        f"from hagent._call import {helpers}",
        "",
        "__all__ = [",
        *[f'    "{name}",' for name in sorted(names)],
        "]",
    ]
    for tool, function, fields in zip(tools, names, signatures, strict=True):
        lines += ["", ""]
        if fields:
            many = len(fields) > _MAX_ARGS
            noqa = "  # noqa: PLR0913 - the arguments of the tool" if many else ""
            lines += [f"def {function}({noqa}", "    *,"]
            for name, members, required in fields:
                if required:
                    lines.append(f"    {name}: {_union(members)},")
                else:
                    lines.append(f"    {name}: {_union(members, 'Unset')} = UNSET,")
            lines.append(") -> Any:")
        else:
            lines.append(f"def {function}() -> Any:")
        lines += _docstring(tool.code_description or tool.description)
        lines += _return(tool)
    return "\n".join(lines) + "\n"


def render() -> dict[str, str]:
    """The generated files of the package, by file name."""
    groups: dict[str, list[Tool]] = {}
    for tool in code_tools():
        groups.setdefault(tool.name.split(".", 1)[0], []).append(tool)
    files = {"_models.py": _models(), "_commands.py": _commands()}
    for group, tools in groups.items():
        files[f"{group}.py"] = _group(group, tools)
    return files


def write(package: Path = PACKAGE) -> list[str]:
    """Write the generated files. Return the names of the changed files."""
    changed = []
    for name, text in render().items():
        path = package / name
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
            changed.append(name)
    return changed


def main() -> int:
    """Write the generated files of ``client/src/hagent``."""
    for name in write():
        sys.stdout.write(f"wrote {name}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
