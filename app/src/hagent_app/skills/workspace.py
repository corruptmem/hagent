"""The load check of a skill, with the skill loader of the harness library.

A skill can pass ``parse_skill`` and still not load in an agent. This module
gives the loader the files of one skill from memory, as a read-only
workspace, so the app writes no file of a skill to its disk and no command
can run one.
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping, Sequence
from typing import Never

from pydantic_ai.messages import WorkspaceRef
from pydantic_ai.workspaces import (
    AuthorityWorkspace,
    FileEntry,
    Workspace,
    WorkspaceReadOnlyError,
)
from pydantic_ai_harness import Skills

from hagent_app.skills.format import SKILL_FILE, SkillDoc

# The root of the workspace. It is no folder of the host or of the sandbox.
ROOT = "/installed-skills"
PROVIDER = "hagent_skills"
MAX_REASON = 300
_READ_ONLY = "the installed skills are read-only"


class SkillsBackend:
    """A workspace backend with one folder for each skill, in memory."""

    def __init__(self, skills: Mapping[str, Mapping[str, str]]) -> None:
        """``skills``: the text of each file, by skill name and path."""
        self._files = {
            f"{ROOT}/{name}/{path}": text.encode()
            for name, files in skills.items()
            for path, text in files.items()
        }
        self._folders = {ROOT}
        for path in self._files:
            parent = posixpath.dirname(path)
            while parent not in self._folders:
                self._folders.add(parent)
                parent = posixpath.dirname(parent)

    @property
    def ref(self) -> WorkspaceRef:
        return WorkspaceRef(provider=PROVIDER, id="shared")

    async def working_dir(self) -> str:
        return ROOT

    async def realpath(self, path: str) -> str:
        return posixpath.normpath(posixpath.join(ROOT, path))

    async def read_bytes(self, path: str) -> bytes:
        path = await self.realpath(path)
        if path in self._folders:
            raise IsADirectoryError(path)
        if path not in self._files:
            raise FileNotFoundError(path)
        return self._files[path]

    async def stat(self, path: str) -> FileEntry:
        path = await self.realpath(path)
        if path not in self._folders and path not in self._files:
            raise FileNotFoundError(path)
        return self._entry(path)

    def _entry(self, path: str) -> FileEntry:
        data = self._files.get(path)
        return FileEntry(
            name=posixpath.basename(path),
            path=path,
            is_dir=data is None,
            size=None if data is None else len(data),
        )

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        path = await self.realpath(path)
        if path not in self._folders:
            raise FileNotFoundError(path)
        return [
            self._entry(p)
            for p in sorted({*self._files, *self._folders})
            if p != path and posixpath.dirname(p) == path
        ]

    async def exists(self, path: str) -> bool:
        path = await self.realpath(path)
        return path in self._folders or path in self._files

    async def write_bytes(self, path: str, data: bytes) -> Never:
        raise WorkspaceReadOnlyError(_READ_ONLY)

    async def make_dir(self, path: str) -> Never:
        raise WorkspaceReadOnlyError(_READ_ONLY)

    async def remove(self, path: str) -> Never:
        raise WorkspaceReadOnlyError(_READ_ONLY)


def skills_source(skills: Mapping[str, Mapping[str, str]]) -> Skills[None]:
    """The harness source of ``skills``, with no authority."""
    workspace = Workspace(SkillsBackend(skills))
    return Skills(
        ".",
        workspace=AuthorityWorkspace(workspace, authority="none"),
        missing_directories="skip",
        duplicate_names="keep_first",
        read_files=True,
    )


async def load_problem(doc: SkillDoc) -> tuple[str | None, bool]:
    """Why the harness cannot load the skill, or ``None``, and whether the
    model of an agent can load it (``disable-model-invocation`` hides a
    skill from the model). The rules of the harness for the front matter are
    in part more strict than ``parse_skill``."""
    files = {doc.name: {SKILL_FILE: doc.text, **doc.files}}
    catalog = await skills_source(files).load()
    if catalog.skills:
        return None, catalog.skills[0].model_invocable
    reason = catalog.skipped[0].message if catalog.skipped else "no skill"
    # The message of a pydantic error: one line, without the input.
    return " ".join(reason.split("[type=", 1)[0].split())[:MAX_REASON], False
