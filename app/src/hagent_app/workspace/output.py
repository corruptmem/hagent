"""The output-file argument of the data tools (design section 13.5).

A data tool with ``output_file`` writes its full result into the agent's
workspace and returns only a summary to the model: the path, the format,
the size, the row count, the columns or keys, and the time range. The data
never goes into the prompt in that case.

Formats:

- **CSV** (``.csv``): tabular data, one row for each record. A nested value
  goes into its cell as JSON text.
- **JSON** (``.json``): nested data, as one JSON document.
- **Raw** (``knowledge.read`` only): the file content as it is, for example
  a CSV file that a person uploaded.

The extension of ``output_file`` selects the format. A tool refuses a
format that does not fit its data in ``authorize``, before it reads data.

A code agent has no analysis workspace: ``workspace/`` in its tree replaces
it (design-code-first section 18). So each tool refuses ``output_file`` for
a code agent in ``authorize`` (``output_file_retired``), before it reads
data. ``workspace_of`` refuses a code agent too, as a second guard.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AfterValidator, Field

from hagent_app.harness.descriptor import Feature, has
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.workspace.files import AgentWorkspace, WorkspaceError, check_path

if TYPE_CHECKING:
    from hagent_app.tools.base import ToolContext, ToolEnv

type Format = Literal["csv", "json"]

WorkspacePath = Annotated[str, Field(max_length=255), AfterValidator(check_path)]
OUTPUT_FILE_HELP = (
    "Optional workspace path (for example 'data/kitchen.csv'). With it, the "
    "tool writes its full result to that file and returns only a summary. "
    "The extension selects the format: .csv or .json."
)
# The refusal of an output file for a code agent (design-code-first 18).
OUTPUT_FILE_RETIRED = "output_file_retired"
OUTPUT_FILE_RETIRED_MESSAGE = (
    "a code agent has no analysis workspace, so output_file is not "
    "available; call the tool without output_file. To keep data in the "
    "working tree, write it with the file tools (write_file, edit_file) in "
    "the conversation, or with hagent.files.write_atomic in code"
)
# The most rows that one CSV or JSON output can hold.
MAX_ROWS = 1_000_000
# The pieces of JSON text that ``_json_list`` joins at a time.
_JSON_CHUNK = 4096


def output_format(path: str, allowed: Sequence[Format]) -> Format:
    """The format of an output path. Raise ``ScopeDeniedError`` if not allowed."""
    suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if suffix not in allowed:
        names = ", ".join(f".{a}" for a in allowed)
        raise ScopeDeniedError(
            "output_format", f"this tool writes {names} files; rename the output file"
        )
    return next(a for a in allowed if a == suffix)


def require_workspace(ctx: ToolContext, env: ToolEnv) -> None:
    """Deny an output file when the workspace group is off or not running."""
    if not ctx.definition.tools.workspace:
        raise ScopeDeniedError(
            "workspace_off",
            "the definition does not turn on the workspace tool group, so the "
            "tool cannot write an output file",
        )
    if env.workspaces is None:
        msg = "the workspace is not available yet"
        raise ToolUnavailableError(msg)


async def check_target(
    ctx: ToolContext,
    env: ToolEnv,
    path: str,
    *,
    must_exist: bool = False,
    readable: bool = False,
) -> None:
    """Check a workspace path in ``authorize``. Deny a symlink on the path.

    ``readable`` also denies a file with other hard links or on another
    file system, for a call that reads the file.
    """
    try:
        await workspace_of(ctx, env).check(
            path, must_exist=must_exist, readable=readable
        )
    except WorkspaceError as err:
        raise ScopeDeniedError(err.code, err.message) from err


async def check_output(
    ctx: ToolContext, env: ToolEnv, path: str | None, formats: Sequence[Format]
) -> None:
    """Check an output file in ``authorize``, after the scope check.

    The order: the kind of the agent, the format, the workspace group,
    then the path on disk. An empty ``formats`` permits every extension (a
    raw copy).
    """
    if path is None:
        return
    if not has(ctx.definition, Feature.ANALYSIS_WORKSPACE):
        raise ScopeDeniedError(OUTPUT_FILE_RETIRED, OUTPUT_FILE_RETIRED_MESSAGE)
    if formats:
        output_format(path, formats)
    require_workspace(ctx, env)
    await check_target(ctx, env, path)


def workspace_of(ctx: ToolContext, env: ToolEnv) -> AgentWorkspace:
    """The workspace of the invocation agent. The ID comes from ``ctx`` only.

    A code agent has no analysis workspace (design-code-first section 18).
    """
    if not has(ctx.definition, Feature.ANALYSIS_WORKSPACE):
        raise ToolUnavailableError(OUTPUT_FILE_RETIRED_MESSAGE)
    if env.workspaces is None:
        msg = "the workspace is not available yet"
        raise ToolUnavailableError(msg)
    return env.workspaces.for_agent(ctx.agent)


@dataclass(frozen=True, slots=True)
class Encoded:
    """Data in its file form, with the facts for the summary."""

    data: bytes
    summary: dict[str, Any]


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def _columns(rows: Sequence[Mapping[str, Any]], first: Sequence[str]) -> list[str]:
    columns = [c for c in first if any(c in r for r in rows)]
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    return columns


def _time_range(rows: Sequence[Mapping[str, Any]], time_keys: Sequence[str]) -> Any:
    values = [
        str(row[key])
        for row in rows
        for key in time_keys
        if isinstance(row.get(key), str) and row.get(key)
    ]
    if not values:
        return None
    return {"start": min(values), "end": max(values)}


def encode_rows(
    rows: Sequence[Mapping[str, Any]],
    fmt: Format,
    *,
    first: Sequence[str] = (),
    time_keys: Sequence[str] = (),
) -> Encoded:
    """Encode records as CSV or as a JSON list."""
    if len(rows) > MAX_ROWS:
        raise ScopeDeniedError("too_large", f"the result has more than {MAX_ROWS} rows")
    columns = _columns(rows, first)
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(row.get(c)) for c in columns])
        data = buffer.getvalue().encode()
    else:
        data = _json_list(rows)
    return Encoded(
        data,
        {
            "format": fmt,
            "rows": len(rows),
            "columns": columns,
            "time_range": _time_range(rows, time_keys),
        },
    )


def _json_list(rows: Sequence[Mapping[str, Any]]) -> bytes:
    """``json.dumps(list(rows), ensure_ascii=False, indent=1).encode()``.

    The join of one large text holds the interpreter lock: a million rows held
    the event loop for 1.2 s in a worker thread (TASK-188). This function
    joins and encodes small parts, so the lock changes threads between them.
    """
    encoder = json.JSONEncoder(ensure_ascii=False, indent=1)
    parts: list[bytes] = []
    chunk: list[str] = []
    for piece in encoder.iterencode(list(rows)):
        chunk.append(piece)
        if len(chunk) >= _JSON_CHUNK:
            parts.append("".join(chunk).encode())
            chunk.clear()
    parts.append("".join(chunk).encode())
    return b"".join(parts)


def encode_document(data: Any) -> Encoded:
    """Encode nested data as one JSON document."""
    text = json.dumps(data, ensure_ascii=False, indent=1, default=str)
    summary: dict[str, Any] = {"format": "json"}
    if isinstance(data, Mapping):
        summary["keys"] = list(data)[:100]
    elif isinstance(data, list):
        summary["rows"] = len(data)
    return Encoded(text.encode(), summary)


def describe_text(path: str, text: str) -> dict[str, Any]:
    """The summary of a raw text file: lines, and columns or keys if it parses."""
    summary: dict[str, Any] = {"format": "raw", "lines": text.count("\n") + 1}
    lower = path.lower()
    if lower.endswith(".csv"):
        try:
            reader = csv.reader(io.StringIO(text))
            header = next(reader, [])
            summary["columns"] = header[:200]
            summary["rows"] = sum(1 for _ in reader)
        except csv.Error:
            pass
    elif lower.endswith(".json"):
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
        else:
            summary.update(
                {
                    k: v
                    for k, v in encode_document(parsed).summary.items()
                    if k != "format"
                }
            )
    return summary


async def write_output(
    ctx: ToolContext, env: ToolEnv, path: str, encoded: Encoded
) -> dict[str, Any]:
    """Write the file and return the summary for the model.

    A dry run (a test invocation) writes no file. The summary then says
    ``written: false``. If the write evicted files (task-50), the summary
    lists them in ``evicted``.
    """
    summary: dict[str, Any] = {"output_file": path, **encoded.summary}
    summary["bytes"] = len(encoded.data)
    if ctx.dry_run:
        return {**summary, "written": False, "dry_run": True}
    result = await workspace_of(ctx, env).write_bytes(path, encoded.data)
    summary.update({k: result[k] for k in ("evicted", "evicted_count") if k in result})
    return {**summary, "written": True, "workspace_used_bytes": result["used_bytes"]}


def redacted(env: ToolEnv, data: Any) -> Any:
    """A copy of agent records for a file, with each secret replaced.

    Full turns and invocation exports skip the clipping of the normal
    view, so they pass the same redaction as the management API: action
    IDs and approval tags always, and the link secret and the API keys
    through the ``manage`` reader when the app runs it.
    """
    # The scheduler package imports the tools package.
    from hagent_app.scheduler.redact import redact  # noqa: PLC0415 - import cycle

    data = redact(data)
    if env.manage is not None:
        data = env.manage.redact(data)
    return data


def epoch_iso(value: Any) -> Any:
    """An epoch time in seconds or milliseconds as ISO 8601 UTC text."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    seconds = value / 1000 if value > 1e11 else value  # noqa: PLR2004
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def history_rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows of an HA history reply: one row for each state.

    The reply of ``history/history_during_period`` with ``minimal_response``
    uses short keys: ``s`` (state), ``lu`` (last updated) and ``lc`` (last
    changed, only when it differs). The times are epoch seconds.
    """
    rows = []
    for entity_id, states in result.items():
        if not isinstance(states, list):
            continue
        for item in states:
            if not isinstance(item, Mapping):
                continue
            updated = item.get("lu", item.get("last_updated"))
            changed = item.get("lc", item.get("last_changed", updated))
            rows.append(
                {
                    "entity_id": entity_id,
                    "state": item.get("s", item.get("state")),
                    "last_changed": epoch_iso(changed),
                    "last_updated": epoch_iso(updated),
                }
            )
    return rows


_STAT_TIMES = ("start", "end", "last_reset")


def statistics_rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows of an HA statistics reply: one row for each period."""
    rows = []
    for statistic_id, periods in result.items():
        if not isinstance(periods, list):
            continue
        for item in periods:
            if not isinstance(item, Mapping):
                continue
            row: dict[str, Any] = {"statistic_id": statistic_id}
            for key, value in item.items():
                row[key] = epoch_iso(value) if key in _STAT_TIMES else value
            rows.append(row)
    return rows


def records(items: Iterable[Any]) -> list[dict[str, Any]]:
    """Mappings only, as plain dicts."""
    return [dict(i) for i in items if isinstance(i, Mapping)]
