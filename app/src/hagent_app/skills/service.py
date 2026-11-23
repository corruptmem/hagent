"""The skill library service (design section 13.7).

Terms:

- **Shared skill**: a skill of the shared library. The operator owns it.
  Every agent can see it. No agent can change it.
- **Agent skill**: a skill that an agent wrote with ``skill.write``. The
  agent and its sub-agents can see it. Only the agent can change it.
- **Owner chain** of an agent: the shared library, then the ancestors of
  the agent from the top parent down, then the agent itself. An agent sees
  the skills of each owner in its chain, and no other skills.
- **Lineage**: the source of the ancestors of an agent. Sub-agents
  (task-51.5) set it. Without it, an agent has no ancestors.

Name resolution goes down the owner chain, and the first owner with the
name wins. So a shared skill wins over an agent skill with the same name,
and a parent's skill wins over a sub-agent's skill. An agent cannot write a
skill with a name that an earlier owner in its chain uses. These two rules
stop an agent from replacing a skill that the operator or a parent chose.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hagent_app.http.events import ChangeEvents
from hagent_app.skills import store
from hagent_app.skills.fetch import FetchError, GitFetcher, HttpFetcher
from hagent_app.skills.format import (
    SkillDoc,
    SkillFormatError,
    compose_skill,
    parse_skill,
)
from hagent_app.skills.importer import ImportedSkill, skill_from_download
from hagent_app.skills.importer import skill_from_files as _from_files
from hagent_app.skills.store import Skill, SkillError, SkillSource, SkillVersion
from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)
TOPIC = "skills"

type Lineage = Callable[[str], Awaitable[Sequence[str]]]


@dataclass(frozen=True, slots=True)
class VisibleSkill:
    """A skill that an agent can see, and how it relates to the agent.

    ``relation`` is ``shared``, ``parent`` (an ancestor owns it) or ``own``.
    """

    skill: Skill
    relation: str

    @property
    def read_only(self) -> bool:
        """True if the agent cannot change the skill."""
        return self.relation != "own"

    def to_data(self) -> dict[str, Any]:
        """The JSON form for the skill tools."""
        return {
            "name": self.skill.name,
            "description": self.skill.description,
            "version": self.skill.current_version,
            "owner": self.relation,
            "source": self.skill.source.kind,
            "read_only": self.read_only,
        }


@dataclass(frozen=True, slots=True)
class ImportResult:
    """A saved import, and the files that the import skipped."""

    skill: Skill
    changed: bool = True
    skipped: tuple[str, ...] = ()

    def to_data(self) -> dict[str, Any]:
        """The JSON form for the API."""
        return {
            "skill": self.skill.to_data(),
            "changed": self.changed,
            "skipped": list(self.skipped),
        }


@dataclass(frozen=True, slots=True)
class LoadedSkill:
    """A resolved skill version for a prompt or a tool."""

    skill: Skill
    version: SkillVersion
    relation: str
    missing: bool = False
    files: tuple[str, ...] = field(default_factory=tuple)


def _format_error(err: SkillFormatError) -> SkillError:
    status = 413 if err.code in {"too_large", "archive_limit"} else 422
    return SkillError(err.code, err.message, status)


def _fetch_error(err: FetchError) -> SkillError:
    status = {
        "invalid_url": 422,
        "invalid_ref": 422,
        "invalid_path": 422,
        "address_refused": 422,
        "too_large": 413,
        "git_missing": 503,
    }.get(err.code, 502)
    return SkillError(err.code, err.message, status)


class SkillLibrary:
    """The skill library: storage rules, visibility and imports."""

    def __init__(
        self,
        db: Database,
        *,
        events: ChangeEvents | None = None,
        http: HttpFetcher | None = None,
        git: GitFetcher | None = None,
        lineage: Lineage | None = None,
    ) -> None:
        self._db = db
        self._events = events
        self._http = http or HttpFetcher()
        self._git = git or GitFetcher()
        self.lineage = lineage

    def _publish(self, action: str, skill_id: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, skill_id)

    # ------------------------------------------------------------ visibility

    async def owner_chain(self, agent_id: str) -> list[str | None]:
        """The owners whose skills the agent sees, in resolution order."""
        ancestors: Sequence[str] = ()
        if self.lineage is not None:
            ancestors = await self.lineage(agent_id)
        chain: list[str | None] = [None]
        chain += [a for a in reversed(list(ancestors)) if a != agent_id]
        chain.append(agent_id)
        return chain

    async def visible(self, agent_id: str) -> list[VisibleSkill]:
        """The skills that the agent sees: one for each name, sorted by name."""
        chain = await self.owner_chain(agent_id)
        skills = await self._db.run(lambda c: store.list_skills(c, owners=chain))
        rank = {owner: index for index, owner in enumerate(chain)}
        best: dict[str, Skill] = {}
        for skill in skills:
            current = best.get(skill.name)
            if (
                current is None
                or rank[skill.owner_agent_id] < rank[current.owner_agent_id]
            ):
                best[skill.name] = skill
        return [
            VisibleSkill(best[name], _relation(best[name], agent_id))
            for name in sorted(best)
        ]

    async def resolve(self, agent_id: str, name: str) -> VisibleSkill | None:
        """The skill that ``name`` names for the agent, or ``None``."""
        for owner in await self.owner_chain(agent_id):
            skill = await self._db.run(
                lambda c, o=owner: store.find_skill(c, name, o)  # type: ignore[misc]
            )
            if skill is not None:
                return VisibleSkill(skill, _relation(skill, agent_id))
        return None

    async def read_version(
        self, skill_id: str, version: int | None
    ) -> SkillVersion | None:
        """One version of a skill that ``resolve`` returned, or ``None``."""
        return await self._db.run(lambda c: store.get_version(c, skill_id, version))

    async def load(
        self, agent_id: str, name: str, version: int | None = None
    ) -> LoadedSkill | None:
        """A version of a skill that the agent sees, or ``None``.

        ``version`` ``None`` loads the current version.
        """
        found = await self.resolve(agent_id, name)
        if found is None:
            return None
        loaded = await self._db.run(
            lambda c: store.get_version(c, found.skill.id, version)
        )
        if loaded is None:
            return None
        return LoadedSkill(
            found.skill, loaded, found.relation, files=tuple(loaded.files)
        )

    async def load_refs(
        self, agent_id: str, refs: Sequence[tuple[str, int | None]]
    ) -> list[LoadedSkill | tuple[str, int | None]]:
        """Load the skills of a definition. A missing one stays a reference."""
        out: list[LoadedSkill | tuple[str, int | None]] = []
        for name, version in refs:
            loaded = await self.load(agent_id, name, version)
            out.append(loaded if loaded is not None else (name, version))
        return out

    # ---------------------------------------------------------- agent write

    async def agent_write(  # noqa: PLR0913
        self,
        agent_id: str,
        name: str,
        description: str,
        body: str,
        files: Mapping[str, str] | None = None,
        *,
        note: str = "",
        base_version: int | None = None,
    ) -> tuple[Skill, bool]:
        """Create or change a skill of the agent. Return it and the change.

        The agent writes only in its own name space. A name that a shared
        skill or a skill of an ancestor uses fails with ``name_taken``.
        """
        try:
            doc = compose_skill(name, description, body, files)
        except SkillFormatError as err:
            raise _format_error(err) from err
        found = await self.resolve(agent_id, doc.name)
        if found is not None and found.relation != "own":
            msg = (
                f"a {found.relation} skill is named {doc.name!r}. It is read-only "
                "for this agent. Choose another name"
            )
            raise SkillError("name_taken", msg, status=409)
        if found is None:
            if base_version not in {None, 0}:
                msg = f"the agent has no skill named {doc.name!r}"
                raise SkillError("version_conflict", msg, status=409)
            skill = await self._db.run(
                lambda c: store.create_skill(
                    c,
                    doc,
                    owner_agent_id=agent_id,
                    source=SkillSource("agent"),
                    author=agent_id,
                    note=note,
                )
            )
            self._publish("created", skill.id)
            return skill, True
        skill_id = found.skill.id
        skill, changed = await self._db.run(
            lambda c: store.add_version(
                c,
                skill_id,
                doc,
                author=agent_id,
                note=note,
                base_version=base_version,
            )
        )
        if changed:
            self._publish("updated", skill.id)
        return skill, changed

    # ------------------------------------------------------------- operator

    async def list_skills(self, owner: str | None = None) -> list[Skill]:
        """Every skill, or the skills of one owner (``shared`` or an agent)."""
        if owner is None:
            return await self._db.run(store.list_skills)
        owners: list[str | None] = [None] if owner == "shared" else [owner]
        return await self._db.run(lambda c: store.list_skills(c, owners=owners))

    async def get(self, skill_id: str) -> Skill:
        """One skill. Raise ``SkillError`` 404."""
        skill = await self._db.run(lambda c: store.get_skill(c, skill_id))
        if skill is None:
            msg = f"no skill with ID {skill_id}"
            raise SkillError("not_found", msg, status=404)
        return skill

    async def versions(self, skill_id: str) -> list[SkillVersion]:
        """Every version of a skill, newest first."""
        await self.get(skill_id)
        return await self._db.run(lambda c: store.list_versions(c, skill_id))

    async def version(self, skill_id: str, version: int | None) -> SkillVersion:
        """One version of a skill. Raise ``SkillError`` 404."""
        await self.get(skill_id)
        found = await self._db.run(lambda c: store.get_version(c, skill_id, version))
        if found is None:
            msg = f"the skill has no version {version}"
            raise SkillError("not_found", msg, status=404)
        return found

    async def create(
        self, text: str, files: Mapping[str, str] | None = None, *, note: str = ""
    ) -> Skill:
        """Create a shared skill from ``SKILL.md`` text that the operator wrote."""
        doc = _parse(text, files)
        skill = await self._db.run(
            lambda c: store.create_skill(
                c,
                doc,
                owner_agent_id=None,
                source=SkillSource("operator"),
                author=None,
                note=note,
            )
        )
        self._publish("created", skill.id)
        return skill

    async def edit(
        self,
        skill_id: str,
        text: str,
        files: Mapping[str, str] | None = None,
        *,
        base_version: int | None = None,
        note: str = "",
    ) -> tuple[Skill, bool]:
        """Add a version to a shared skill that the operator wrote."""
        skill = await self.get(skill_id)
        if not skill.shared or skill.source.kind != "operator":
            msg = (
                "only a shared skill that the operator wrote takes new text; "
                "update an import from its source"
            )
            raise SkillError("read_only", msg, status=409)
        doc = _parse(text, files)
        updated, changed = await self._db.run(
            lambda c: store.add_version(
                c, skill_id, doc, author=None, note=note, base_version=base_version
            )
        )
        if changed:
            self._publish("updated", skill_id)
        return updated, changed

    async def fetch(
        self, kind: str, url: str, ref: str | None = None, path: str = ""
    ) -> tuple[ImportedSkill, SkillSource]:
        """Fetch and parse a skill from a source. Save nothing."""
        try:
            if kind == "url":
                download = await self._http.get(url)
                imported = skill_from_download(download.data, folder=path)
                pin = _sha256(download.data)
                source = SkillSource("url", url, None, path or None, pin)
            elif kind == "git":
                if not ref:
                    msg = "a Git import needs a ref: a branch, a tag or a commit"
                    raise SkillError("invalid_ref", msg)
                tree = await self._git.fetch(url, ref, path)
                imported = _from_files(tree.files, skipped=tree.skipped)
                source = SkillSource("git", url, ref, path or None, tree.commit)
            else:
                msg = "the import kind must be url or git"
                raise SkillError("invalid_kind", msg)
        except FetchError as err:
            raise _fetch_error(err) from err
        except SkillFormatError as err:
            raise _format_error(err) from err
        return imported, source

    async def import_skill(
        self, kind: str, url: str, ref: str | None = None, path: str = ""
    ) -> ImportResult:
        """Import a skill into the shared library."""
        imported, source = await self.fetch(kind, url, ref, path)
        skill = await self._db.run(
            lambda c: store.create_skill(
                c,
                imported.doc,
                owner_agent_id=None,
                source=source,
                author=None,
                note=f"import from {kind}",
            )
        )
        self._publish("created", skill.id)
        return ImportResult(skill, True, imported.skipped)

    async def update(self, skill_id: str, ref: str | None = None) -> ImportResult:
        """Fetch an imported skill again from its source.

        ``ref`` changes the Git ref (for example a new tag). A new content
        adds a version. The same content only records the new pin.
        """
        skill = await self.get(skill_id)
        source = skill.source
        if source.kind not in {"url", "git"} or source.url is None:
            msg = "the skill has no import source"
            raise SkillError("no_source", msg, status=409)
        if ref is not None and source.kind != "git":
            msg = "only a Git import takes a ref"
            raise SkillError("invalid_ref", msg)
        imported, new_source = await self.fetch(
            source.kind, source.url, ref or source.ref, source.path or ""
        )
        updated, changed = await self._db.run(
            lambda c: store.add_version(
                c,
                skill_id,
                imported.doc,
                author=None,
                note=f"update from {source.kind}",
                source=new_source,
            )
        )
        self._publish("updated", skill_id)
        return ImportResult(updated, changed, imported.skipped)

    async def promote(self, skill_id: str) -> Skill:
        """Move an agent skill to the shared library."""
        skill = await self._db.run(lambda c: store.promote_skill(c, skill_id))
        self._publish("updated", skill_id)
        return skill

    async def delete(self, skill_id: str) -> None:
        """Delete a skill and its history."""
        await self._db.run(lambda c: store.delete_skill(c, skill_id))
        self._publish("deleted", skill_id)


def _relation(skill: Skill, agent_id: str) -> str:
    if skill.owner_agent_id is None:
        return "shared"
    if skill.owner_agent_id == agent_id:
        return "own"
    return "parent"


def _parse(text: str, files: Mapping[str, str] | None) -> SkillDoc:
    try:
        return parse_skill(text, files)
    except SkillFormatError as err:
        raise _format_error(err) from err


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
