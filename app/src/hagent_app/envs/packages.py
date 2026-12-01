"""The change of the environment files for a package request
(design-code-first 8.3, TASK-66.9.2).

Terms:

- **Requirement line**: one entry of ``project.dependencies`` in the stored
  ``pyproject.toml``, on its own line, for example ``    "numpy",``.
- **Lock diff**: the packages that a new ``uv.lock`` adds, removes or
  changes against the old one, with their versions.

The merge edits only the ``project.dependencies`` array of the stored copy.
Each other line stays, so the ``[tool.uv]`` tables of the stored copy (the
app wrote them) stay as they are. A request brings no table: the parser
accepts ``[[package]]`` tables with a name, a version specifier and a
reason only (``change_requests/parse.py``).
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any, Protocol

from hagent_app.envs.files import normalize

# The package guard (``lock_problems``) allows only these sources: the
# default index of uv, and the wheel of the client library that the image
# ships (``[tool.uv.sources]`` of the template).
PACKAGE_INDEX = "https://pypi.org/simple"
HAGENT_PACKAGE = "hagent"
HAGENT_WHEELS = PurePosixPath("/opt/hagent/wheels")

_ARRAY_START = re.compile(r"^dependencies\s*=\s*\[\s*$")
_ENTRY = re.compile(r'^(\s*)"([A-Za-z0-9][A-Za-z0-9._-]*)([^"]*)",?\s*(#.*)?$')


class Requirement(Protocol):
    """One requested package: a normalized name and its requirement."""

    @property
    def name(self) -> str:
        """The normalized package name."""
        ...

    @property
    def requirement(self) -> str:
        """The PEP 508 requirement: the name and a version specifier."""
        ...


class MergeError(ValueError):
    """The stored ``pyproject.toml`` has a form that the merge cannot edit."""


def _dependencies(text: str) -> list[str]:
    data = tomllib.loads(text)
    project = data.get("project")
    items = project.get("dependencies") if isinstance(project, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
        msg = "project.dependencies is not a list of texts"
        raise MergeError(msg)
    return items


def merge_requirements(pyproject: bytes, packages: Sequence[Requirement]) -> bytes:
    """The stored ``pyproject.toml`` with the requested packages.

    A package that the file already names gets the new requirement in its
    line. A new package gets a new line at the end of the array. Raise
    ``MergeError`` when the file has no multi-line ``dependencies`` array
    in ``[project]``, or when the result does not parse as expected.
    """
    return set_requirements(pyproject, {p.name: p.requirement for p in packages})


def set_requirements(pyproject: bytes, wanted: Mapping[str, str | None]) -> bytes:
    """The stored ``pyproject.toml`` with one requirement for each name of
    ``wanted`` (a normalized name): a text sets the requirement line (a new
    line at the end of the array when the file does not name it), ``None``
    removes the line. Raise ``MergeError``."""
    try:
        text = pyproject.decode()
        before = _dependencies(text)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        msg = f"the stored pyproject.toml is not valid: {err}"
        raise MergeError(msg) from err
    lines = text.splitlines(keepends=True)
    start, end = _array_bounds(lines)
    done: set[str] = set()
    indent = "    "
    for index in range(end - 1, start, -1):
        match = _ENTRY.match(lines[index].rstrip("\n"))
        if match is None:
            continue
        indent = match.group(1)
        name = normalize(match.group(2))
        if name in wanted:
            requirement = wanted[name]
            if requirement is None:
                del lines[index]
                end -= 1
            else:
                lines[index] = f'{indent}"{requirement}",\n'
            done.add(name)
    new = [req for name, req in wanted.items() if name not in done and req]
    lines[end:end] = [f'{indent}"{req}",\n' for req in new]
    result = "".join(lines)
    expected = [
        wanted.get(_name(item), item)
        for item in before
        if not (_name(item) in wanted and wanted[_name(item)] is None)
    ] + new
    try:
        after = _dependencies(result)
    except tomllib.TOMLDecodeError as err:
        msg = f"the merged pyproject.toml is not valid: {err}"
        raise MergeError(msg) from err
    if after != expected:
        msg = "the merge did not give the expected dependencies"
        raise MergeError(msg)
    return result.encode()


def current_requirements(
    pyproject: bytes, names: Sequence[str]
) -> dict[str, str | None]:
    """The requirement of each normalized name in ``project.dependencies``
    of the stored ``pyproject.toml``, or ``None`` for a name that it does
    not hold. A revoke restores these (TASK-66.9.2)."""
    try:
        items = _dependencies(pyproject.decode())
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        msg = f"the stored pyproject.toml is not valid: {err}"
        raise MergeError(msg) from err
    found = {_name(item): item for item in items}
    return {name: found.get(name) for name in names}


def lock_problems(lock: bytes) -> list[str]:
    """The problems of a lock against the package guard (TASK-66.9.2).

    The guard allows three sources only: the project itself (``virtual``
    or ``editable`` at ``.``), the wheel of the client library ``hagent``
    in ``HAGENT_WHEELS``, and the package index ``PACKAGE_INDEX``. It
    refuses each other source (``git``, ``url``, ``path``, ``directory``,
    another index). Each package must have wheels, and each wheel a hash.
    A package with no wheel would need a build from its sdist. The guard
    does not depend on the request parser: it is the last check before a
    build.
    """
    try:
        data = tomllib.loads(lock.decode())
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        return [f"uv.lock is not valid TOML: {err}"]
    problems: list[str] = []
    for item in data.get("package") or []:
        if not isinstance(item, dict):
            problems.append("uv.lock: a package entry is not a table")
            continue
        name = str(item.get("name"))
        source = item.get("source")
        if not isinstance(source, dict):
            problems.append(f"{name}: no source")
            continue
        if _is_project(source):
            continue
        problem = _source_problem(name, source)
        if problem is not None:
            problems.append(problem)
            continue
        wheels = item.get("wheels")
        if not isinstance(wheels, list) or not wheels:
            problems.append(f"{name}: no wheel (an sdist needs a build)")
            continue
        if not all(isinstance(w, dict) and w.get("hash") for w in wheels):
            problems.append(f"{name}: a wheel has no hash")
    return problems


def _is_project(source: dict[str, Any]) -> bool:
    """True for the source of the project itself."""
    return len(source) == 1 and (
        source.get("virtual") == "." or source.get("editable") == "."
    )


def _source_problem(name: str, source: dict[str, Any]) -> str | None:
    """The problem of the source of a package that is not the project, or
    ``None`` when the guard allows it."""
    if set(source) == {"registry"}:
        if source["registry"] == PACKAGE_INDEX:
            return None
        return f"{name}: the index {source['registry']!r} is not allowed"
    if set(source) == {"path"} and name == HAGENT_PACKAGE:
        path = PurePosixPath(str(source["path"]))
        if (
            path.is_absolute()
            and path.parent == HAGENT_WHEELS
            and ".." not in path.parts
            and path.suffix == ".whl"
        ):
            return None
    kinds = ", ".join(sorted(str(k) for k in source))
    return f"{name}: the source ({kinds}) is not allowed"


def _array_bounds(lines: list[str]) -> tuple[int, int]:
    """The line of ``dependencies = [`` in ``[project]`` and the line of its
    closing ``]``. Raise ``MergeError`` when the array is not there or not
    on several lines."""
    table = ""
    start = end = -1
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            table = stripped
        if table == "[project]" and _ARRAY_START.match(stripped):
            start = index
            break
    if start >= 0:
        for index in range(start + 1, len(lines)):
            if lines[index].strip() == "]":
                end = index
                break
    if start < 0 or end < 0:
        msg = "the stored pyproject.toml has no multi-line dependencies array"
        raise MergeError(msg)
    return start, end


def _name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return normalize(match.group(1)) if match else requirement


def _versions(lock: bytes) -> dict[str, str]:
    try:
        data = tomllib.loads(lock.decode())
    except UnicodeDecodeError, tomllib.TOMLDecodeError:
        return {}
    out: dict[str, str] = {}
    for item in data.get("package") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            continue
        version = item.get("version")
        out[normalize(name)] = version if isinstance(version, str) else ""
    return out


def lock_diff(old: bytes, new: bytes) -> dict[str, Any]:
    """The packages that ``new`` adds, removes or changes against ``old``."""
    a = _versions(old)
    b = _versions(new)
    return {
        "added": [{"name": n, "version": b[n]} for n in sorted(b.keys() - a.keys())],
        "removed": [{"name": n, "version": a[n]} for n in sorted(a.keys() - b.keys())],
        "changed": [
            {"name": n, "old": a[n], "new": b[n]}
            for n in sorted(a.keys() & b.keys())
            if a[n] != b[n]
        ],
    }
