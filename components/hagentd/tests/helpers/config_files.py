"""The config files of HA for the tests (TASK-300): the integration behind the
link, in memory."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from hagent_app.ha.config_files import FileError, LinkState, digest

SCRIPTS = "goodnight:\n  sequence: []\n"
HEAT = "input_boolean:\n  heat:\n    name: Heat\n"


class FakeConfigFiles:
    """``FilesLink`` with the rules of docs/link.md. ``calls`` has each question
    that reached HA."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {
            "configuration.yaml": "default_config:\n",
            "packages/heat.yaml": HEAT,
            "scripts.yaml": SCRIPTS,
            "automations.yaml": "[]\n",
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.results: dict[str, dict[str, Any]] = {}
        self.state = LinkState(True, True, True, "boot-1")
        self.needs: dict[str, Any] = {
            "reload": ["input_boolean.reload"],
            "restart": [],
            "unused": [],
            "unchecked": [],
        }
        # Why the undo of a change cannot work, as the checks find it now.
        self.no_undo: str | None = None
        # The journal of HA is open: a disk refuses a step after the write.
        self.pending = False
        # The next check or write finds this error.
        self.invalid: str | None = None
        # The answer of the next write does not come: before or after the work.
        self.lose: str | None = None
        self.gate: asyncio.Event | None = None

    def files_state(self) -> LinkState:
        return self.state

    def ops(self, *names: str) -> list[dict[str, Any]]:
        return [f for op, f in self.calls if op in names]

    async def ask_files(
        self,
        op: str,
        fields: Mapping[str, Any],
        timeout: float,  # noqa: ASYNC109 - the interface
    ) -> dict[str, Any]:
        problem = self.state.problem
        if problem is not None and (op != "status" or not self.state.current):
            raise problem
        self.calls.append((op, dict(fields)))
        if op == "list":
            return {
                "files": [
                    {"path": p, "size": len(t)} for p, t in sorted(self.files.items())
                ],
                "truncated": False,
            }
        if op == "read":
            if (text := self.files.get(fields["path"])) is None:
                raise FileError("not_found", "there is no such file")
            return {"path": fields["path"], "content": text, "digest": digest(text)}
        if op == "status":
            found = self.results.get(fields["operation"], {"state": "unknown"})
            if self.pending and found["state"] != "unknown":
                found = {"state": "pending"}
            return {**found, "boot": self.state.boot}
        if self.gate is not None:
            await self.gate.wait()
        if op == "check":
            self._compare(fields["files"])
            return {
                **self.needs,
                "no_undo": self.no_undo,
                "files": [
                    {"path": f["path"], "old": self.files.get(f["path"])}
                    for f in fields["files"]
                ],
            }
        assert op == "write"
        if self.lose == "before":
            raise FileError("unavailable", "no answer", unsure=True)
        found = self.results[fields["operation"]] = self._write(fields)
        if self.lose == "after":
            raise FileError("unavailable", "no answer", unsure=True)
        return {"state": "pending"} if self.pending else found

    def _compare(self, files: list[dict[str, Any]]) -> None:
        for file in files:
            if digest(self.files.get(file["path"])) != file["base"]:
                msg = f"{file['path']} has another content now"
                raise FileError("changed", msg)
        if self.invalid is not None:
            raise FileError("invalid", self.invalid)

    def _write(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        files = fields["files"]
        try:
            self._compare(files)
        except FileError as err:
            return {"state": "refused", "code": err.code, "message": err.message}
        if not fields["undo"] and fields["no_undo"] != self.no_undo:
            found = {
                "state": "refused",
                "code": "undo_changed",
                "message": "look again",
            }
            return {**found, "no_undo": self.no_undo}
        for file in files:
            if file["content"] is None:
                del self.files[file["path"]]
            else:
                self.files[file["path"]] = file["content"]
        return {"state": "done", "written_at_boot": self.state.boot, **self.needs}
