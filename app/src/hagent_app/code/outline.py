"""The outline of a file for the tool ``file_outline`` (TASK-171).

An **outline** is a list of the parts of a file with their line ranges.
The model reads the outline first, and then reads only the lines that it
needs with ``read_file`` ``offset`` and ``limit``.

- A Python file: the classes, functions and methods from the standard
  ``ast`` module. A range starts at the first decorator and ends at the
  last line of the body. A class shows its methods and its nested classes.
  A function does not show its nested functions. The outline lists only
  the direct children of the module and of a class: a definition inside an
  ``if`` or ``try`` block is not in it.
- Each other file, and a Python file that does not parse: the line count
  and the first ``HEAD_LINES`` lines.

The lines are split on ``\n`` only, the same rule as the harness
``read_file`` (and rg and grep). So the line numbers of the outline are the
line numbers of ``read_file``.
- A binary file: its size only.

The text stays under ``max_chars``: an outline that is longer ends with a
note.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

# The lines of the head of a file that has no outline.
HEAD_LINES = 20
# The most characters of one line of the head.
HEAD_LINE_CHARS = 200
# The note at the end of an outline that was cut.
CUT_NOTE = "... (outline cut: read a part with read_file offset and limit)\n"
READ_HINT = (
    "Read one part with read_file: offset is the first line of its range, "
    "limit is the number of lines.\n"
)


@dataclass(frozen=True, slots=True)
class Entry:
    """One part of a Python file: its kind (``class``, ``def`` or ``async
    def``), its name, its first and last line, and its depth."""

    kind: str
    name: str
    start: int
    end: int
    depth: int


def _entries(nodes: list[ast.stmt], depth: int) -> list[Entry]:
    out: list[Entry] = []
    for node in nodes:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            end = node.end_lineno or node.lineno
            kinds: dict[type[ast.stmt], str] = {
                ast.ClassDef: "class",
                ast.FunctionDef: "def",
                ast.AsyncFunctionDef: "async def",
            }
            kind = kinds[type(node)]
            out.append(Entry(kind, node.name, start, end, depth))
            if isinstance(node, ast.ClassDef):
                out.extend(_entries(node.body, depth + 1))
    return out


def python_outline(source: bytes) -> list[Entry] | None:
    """The classes, functions and methods of the Python source ``source``,
    or ``None`` when it does not parse. The parser gets the bytes, so it
    applies a BOM and a PEP 263 coding line itself. A source that is too
    deep for the parser (``RecursionError``, ``MemoryError``) has no
    outline either."""
    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError, RecursionError, MemoryError:
        return None
    return _entries(tree.body, 0)


def _cut(lines: list[str], max_chars: int) -> str:
    out: list[str] = []
    used = len(CUT_NOTE)
    for line in lines:
        if used + len(line) > max_chars:
            out.append(CUT_NOTE)
            break
        out.append(line)
        used += len(line)
    return "".join(out)


def outline(path: str, data: bytes, max_chars: int) -> str:
    """The outline text of the file ``path`` with the content ``data``."""
    if b"\x00" in data[:8192]:
        return f"[{path} | binary file, {len(data)} bytes | no outline]\n"
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    total = len(lines)
    entries = python_outline(data) if path.endswith((".py", ".pyi")) else None
    if entries:
        body = [f"[{path} | {total} lines | outline]\n"]
        body += [
            f"{'  ' * e.depth}{e.kind} {e.name}: lines {e.start}-{e.end}\n"
            for e in entries
        ]
        body.append(READ_HINT)
        return _cut(body, max_chars)
    reason = "no classes or functions" if entries == [] else "no outline"
    head = lines[:HEAD_LINES]
    body = [f"[{path} | {total} lines | {reason}; the first {len(head)} lines]\n"]
    body += [f"{n:>6}\t{line[:HEAD_LINE_CHARS]}\n" for n, line in enumerate(head, 1)]
    if total > len(head):
        body.append(
            f"... ({total - len(head)} more lines. Read on with read_file "
            f"offset={len(head) + 1} and a limit.)\n"
        )
    return _cut(body, max_chars)
