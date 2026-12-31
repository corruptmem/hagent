"""The ``config_files`` tools: read the config files of HA (TASK-300).

- ``config_files.list`` lists the files that an agent can read.
- ``config_files.get`` reads one file.

``machine/config_files.py`` takes the changes. A person approves each one.

Scope: the switch ``tools.config_files`` of the definition. ``admin`` does not
have it. The app checks the path here, and the integration checks it again
(``ha/config_files.py``).

A file can hold secrets that a person typed into it. No log and no audit row
holds its content.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from hagent_app.ha.config_files import (
    HA_WRITES,
    READ_ONLY,
    FileError,
    digest,
    parse_path,
)
from hagent_app.tools.base import Args, Prepared, Tool, ToolContext, ToolEnv
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from collections.abc import Mapping

GROUP: Final = "config_files"
READ_SECONDS: Final = 30.0

# The names of the audit rows of the changes. They are no tools.
PROPOSE: Final = "config_files.propose"
CHANGE: Final = "config_files.change"
UNDO: Final = "config_files.undo"
RELOAD: Final = "config_files.reload"
RESTART: Final = "config_files.restart"
FILE_WRITES: Final = frozenset({CHANGE, UNDO, RELOAD, RESTART})


class _NoArgs(Args):
    pass


class _OneArgs(Args):
    path: str


async def _ask(env: ToolEnv, op: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    if env.files is None:
        raise StoreError("ha_unavailable", "the link to Home Assistant does not run")
    try:
        return await env.files.ask_files(op, fields, READ_SECONDS)
    except FileError as err:
        raise StoreError(err.channel_code, err.message) from None


class _FileTool(Tool):
    group = GROUP
    checks_registry = False
    # The answer is private, and the tool waits for it.
    checks_answer = True


class ListConfigFiles(_FileTool):
    """``config_files.list``."""

    name = "config_files.list"
    description = "List the config files of Home Assistant that you can read."
    args_model = _NoArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: _NoArgs
    ) -> Prepared:
        return Prepared({})

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        found = await _ask(env, "list", {})
        files = []
        for file in found.get("files") or []:
            try:
                path = "/".join(parse_path(file["path"]))
            except FileError:
                # The integration showed a closed path: this side does not trust it.
                continue
            files.append(
                {
                    "path": path,
                    "size": file.get("size"),
                    "read_only": path in READ_ONLY,
                    "ha_writes": path in HA_WRITES,
                }
            )
        return {"files": files, "truncated": bool(found.get("truncated"))}


class GetConfigFile(_FileTool):
    """``config_files.get``."""

    name = "config_files.get"
    description = "Read one config file of Home Assistant."
    args_model = _OneArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: _OneArgs
    ) -> Prepared:
        try:
            parts = parse_path(args.path)
        except FileError as err:
            code = "invalid_arguments" if err.code == "bad_path" else err.code
            raise ScopeDeniedError(code, err.message) from None
        return Prepared({"path": "/".join(parts)})

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        path = prepared.request["path"]
        found = await _ask(env, "read", {"path": path})
        content = found.get("content")
        if found.get("path") != path or not isinstance(content, str):
            raise StoreError("upstream_error", "the integration sent another file")
        return {
            "path": path,
            "digest": digest(content),
            "content": content,
            "read_only": path in READ_ONLY,
            "ha_writes": path in HA_WRITES,
        }


CONFIG_FILE_TOOLS: tuple[Tool, ...] = (ListConfigFiles(), GetConfigFile())
