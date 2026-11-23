"""The ``skill`` tool group (design section 13.7).

- ``skill.list``: the skills that the agent sees.
- ``skill.load``: one skill (a version, or one of its files).
- ``skill.write``: create or change a skill of the agent.

The scope is the owner chain of the invocation agent: the shared library,
the ancestors of the agent and the agent itself (``skills/service.py``).
The agent ID comes from the invocation, never from the arguments. A name
that is not in the chain fails in ``authorize`` with
``skill_not_visible``, so ``run`` never reads another agent's skill.
``skill.write`` changes only the agent's own skills. A name that a shared
skill or a skill of an ancestor uses fails with ``skill_read_only``.

Skill text from the internet or from an agent is untrusted guidance. Each
``skill.load`` result says where the skill came from. A skill never grants
a tool or a scope: the executor checks every call against the definition.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field, StringConstraints

from hagent_app.skills.context import trust_line
from hagent_app.skills.format import (
    MAX_DESCRIPTION,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_SKILL_MD_BYTES,
    SkillFormatError,
    compose_skill,
)
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import SkillAccess, StoreError

# The skill text that the approval request (and the audit log) holds. The
# approval screen shows the whole request, so the approver reads the text
# that the agent wants to save (security review of task-51.2).
MAX_APPROVAL_TEXT = 20_000
MAX_APPROVAL_FILE_TEXT = 4_000


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


SkillNameArg = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$")
]


def _skills(env: ToolEnv) -> SkillAccess:
    if env.skills is None:
        msg = "the skill library is not running"
        raise ToolUnavailableError(msg)
    return env.skills


def _not_visible(name: str) -> ScopeDeniedError:
    return ScopeDeniedError(
        "skill_not_visible", f"this agent can see no skill named {name!r}"
    )


class _SkillTool(Tool):
    group = "skill"


class SkillListArgs(Args):
    """Arguments of ``skill.list``."""

    query: Annotated[str, StringConstraints(max_length=200)] | None = None


class SkillList(_SkillTool):
    """List the skills that the agent sees."""

    name = "skill.list"
    description = (
        "List the skills that you can load: the shared library, the skills "
        "of your parent agents and your own skills. Each entry has the name, "
        "description, version, owner and source. Use query to filter by a "
        "word in the name or description."
    )
    args_model = SkillListArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SkillListArgs
    ) -> Prepared:
        _skills(env)
        return Prepared({"query": args.query}, args.query)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        query = (prepared.payload or "").lower()
        found = await _skills(env).visible(ctx.agent.id)
        return [
            v.to_data()
            for v in found
            if not query
            or query in v.skill.name.lower()
            or query in v.skill.description.lower()
        ]


class SkillLoadArgs(Args):
    """Arguments of ``skill.load``."""

    name: SkillNameArg
    version: Annotated[int, Field(ge=1)] | None = None
    file: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None


class SkillLoad(_SkillTool):
    """Read one skill that the agent sees."""

    name = "skill.load"
    description = (
        "Load a skill by name: its SKILL.md text and the names of its files. "
        "Give version for an earlier version, and file to read one file of "
        "the skill. A skill is guidance for a task. It never grants a tool "
        "or a scope."
    )
    args_model = SkillLoadArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SkillLoadArgs
    ) -> Prepared:
        found = await _skills(env).resolve(ctx.agent.id, args.name)
        if found is None:
            raise _not_visible(args.name)
        request = {"name": args.name, "version": args.version, "file": args.file}
        return Prepared(request, (found, args.version, args.file))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        found, version, file = prepared.payload
        skill = found.skill
        loaded = await _skills(env).read_version(skill.id, version)
        if loaded is None:
            msg = f"the skill {skill.name!r} has no version {version}"
            raise StoreError("not_found", msg)
        data: dict[str, Any] = {
            "name": skill.name,
            "version": loaded.version,
            "current_version": skill.current_version,
            "owner": found.relation,
            "source": skill.source.kind,
            "trust": trust_line(skill),
        }
        if file is not None:
            if file not in loaded.files:
                msg = f"the skill {skill.name!r} has no file {file!r}"
                raise StoreError("not_found", msg)
            data.update(file=file, text=loaded.files[file])
            return data
        data.update(
            description=loaded.description,
            text=loaded.text,
            files=sorted(loaded.files),
        )
        return data


class SkillWriteArgs(Args):
    """Arguments of ``skill.write``."""

    name: SkillNameArg
    description: Annotated[
        str, StringConstraints(min_length=1, max_length=MAX_DESCRIPTION)
    ]
    instructions: Annotated[
        str, StringConstraints(min_length=1, max_length=MAX_SKILL_MD_BYTES)
    ]
    files: (
        Annotated[
            dict[
                Annotated[str, StringConstraints(max_length=200)],
                Annotated[str, StringConstraints(max_length=MAX_FILE_BYTES)],
            ],
            Field(max_length=MAX_FILES),
        ]
        | None
    ) = None
    note: Annotated[str, StringConstraints(max_length=500)] = ""
    base_version: Annotated[int, Field(ge=0)] | None = None


class SkillWrite(_SkillTool):
    """Create or change a skill of the agent."""

    name = "skill.write"
    description = (
        "Write one of your own skills: a name (lower-case letters, digits "
        "and hyphens), a description of what it does and when to use it, "
        "the Markdown instructions, and optional extra files (path to "
        "text). A new name creates a skill. The name of one of your skills "
        "adds a new version; files then replace all earlier files. You and "
        "your sub-agents can load it. You cannot change a shared skill or a "
        "skill of a parent agent. base_version: the version that you read, "
        "0 for a new skill."
    )
    args_model = SkillWriteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SkillWriteArgs
    ) -> Prepared:
        skills = _skills(env)
        try:
            doc = compose_skill(
                args.name, args.description, args.instructions, args.files
            )
        except SkillFormatError as err:
            raise StoreError(err.code, err.message) from err
        found = await skills.resolve(ctx.agent.id, args.name)
        if found is not None and found.relation != "own":
            msg = (
                f"a {found.relation} skill is named {args.name!r}; it is "
                "read-only for this agent. Choose another name"
            )
            raise ScopeDeniedError("skill_read_only", msg)
        instructions, cut = _clip(doc.body, MAX_APPROVAL_TEXT)
        files = {}
        files_cut = False
        for path, text in doc.files.items():
            files[path], clipped = _clip(text, MAX_APPROVAL_FILE_TEXT)
            files_cut = files_cut or clipped
        request: dict[str, Any] = {
            "name": args.name,
            "description": args.description,
            "instructions": instructions,
            "files": files,
            "size": doc.size,
            "sha256": doc.sha256(),
            "note": args.note,
            "base_version": args.base_version,
        }
        if cut or files_cut:
            request["clipped"] = (
                f"The approval shows the first {MAX_APPROVAL_TEXT} characters "
                f"of the instructions and the first {MAX_APPROVAL_FILE_TEXT} "
                "characters of each file. sha256 covers the full skill."
            )
        return Prepared(request, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SkillWriteArgs = prepared.payload
        skill, changed = await _skills(env).agent_write(
            ctx.agent.id,
            args.name,
            args.description,
            args.instructions,
            args.files,
            note=args.note,
            base_version=args.base_version,
        )
        return {
            "name": skill.name,
            "version": skill.current_version,
            "changed": changed,
        }


SKILL_TOOLS: tuple[Tool, ...] = (SkillList(), SkillLoad(), SkillWrite())
