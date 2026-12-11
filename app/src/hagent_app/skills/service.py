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

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic_ai_harness.artifact_scanning import ArtifactScanner

from hagent_app.http.events import ChangeEvents
from hagent_app.skills import store
from hagent_app.skills.fetch import FetchError, GitFetcher, HttpFetcher
from hagent_app.skills.format import (
    SKILL_FILE,
    SkillDoc,
    SkillFormatError,
    compose_skill,
    parse_skill,
)
from hagent_app.skills.github import (
    DEFAULT_REF,
    FoundSkill,
    GitHubClient,
    RateLimitError,
    SearchAnswer,
    matches,
    names_commit,
    parse_source,
    repository_of_url,
    words_of,
)
from hagent_app.skills.importer import ImportedSkill, skill_from_download
from hagent_app.skills.importer import skill_from_files as _from_files
from hagent_app.skills.store import Skill, SkillError, SkillSource, SkillVersion
from hagent_app.skills.workspace import SharedSkill, load_problem
from hagent_app.skills_library import is_reserved, library_skills
from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)
TOPIC = "skills"

# The kind of an import from GitHub in the API. The store keeps the source
# as ``git``: the content comes from a Git commit.
GITHUB = "github"
# The note of the first version of an import. An update reads it: it takes
# the way of the import, because the two ways have other limits.
_IMPORT_NOTE = "import from "
MAX_QUERY = 500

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
class Expected:
    """The content that the operator saw in the preview. An install or an
    update gets exactly this content, or it fails. GitHub needs it."""

    commit: str
    sha256: str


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
        "no_skill": 422,
        "source_not_found": 404,
        "content_changed": 409,
        "rate_limited": 429,
    }.get(err.code, 502)
    return SkillError(err.code, err.message, status)


class SkillLibrary:
    """The skill library: storage rules, visibility and imports."""

    def __init__(  # noqa: PLR0913 - one argument for each source
        self,
        db: Database,
        *,
        events: ChangeEvents | None = None,
        http: HttpFetcher | None = None,
        git: GitFetcher | None = None,
        github: GitHubClient | None = None,
        lineage: Lineage | None = None,
    ) -> None:
        self._db = db
        self._events = events
        self._http = http or HttpFetcher()
        self._git = git or GitFetcher()
        self._github = github or GitHubClient()
        # The names of the shared skills, for the checks of a definition and
        # of the settings. ``None`` before the first read.
        self._shared: frozenset[str] | None = None
        self.lineage = lineage

    def _publish(self, action: str, skill_id: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, skill_id)

    # --------------------------------------------------------- shared names

    async def refresh_shared(self) -> None:
        """Read the names of the shared skills again."""
        skills = await self._db.run(lambda c: store.list_skills(c, owners=[None]))
        self._shared = frozenset(s.name for s in skills)

    def shared_names(self) -> frozenset[str] | None:
        """The names of the shared skills, or ``None`` before the start."""
        return self._shared

    async def selectable(self) -> list[dict[str, Any]]:
        """The shared skills that a code agent can select, for the UI."""
        return [
            {
                "name": s.name,
                "description": s.description,
                "license": None,
                "id": s.id,
                "source": s.source.to_data(),
            }
            for s in await self.list_skills("shared")
        ]

    async def shared_files(self, names: Sequence[str]) -> list[SharedSkill]:
        """The current files of the named shared skills (TASK-230)."""
        out: list[SharedSkill] = []
        for skill in await self.list_skills("shared"):
            if skill.name not in names:
                continue
            version = await self.read_version(skill.id, None)
            if version is not None:
                files = {SKILL_FILE: version.text, **version.files}
                trusted = skill.source.kind == "operator"
                out.append(SharedSkill(skill.name, files, trusted))
        return out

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
        _check_free(doc.name)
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
        await self.refresh_shared()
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
        self,
        kind: str,
        url: str,
        ref: str | None = None,
        path: str = "",
        commit: str | None = None,
    ) -> tuple[ImportedSkill, SkillSource]:
        """Fetch and parse a skill from a source. Save nothing. ``commit``
        names the commit of a GitHub skill; without it, ``ref`` decides."""
        try:
            if kind == GITHUB:
                return await self._fetch_github(url, ref, path, commit)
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
                msg = "the import kind must be github, url or git"
                raise SkillError("invalid_kind", msg)
        except FetchError as err:
            raise _fetch_error(err) from err
        except SkillFormatError as err:
            raise _format_error(err) from err
        return imported, source

    async def _fetch_github(
        self, url: str, ref: str | None, path: str, commit: str | None
    ) -> tuple[ImportedSkill, SkillSource]:
        repository = repository_of_url(url)
        if repository is None:
            msg = "only a URL of a public GitHub repository works here"
            raise FetchError(msg, "invalid_url")
        ref = ref or DEFAULT_REF
        seconds = self._github.load_seconds
        try:
            async with asyncio.timeout(seconds):
                commit = commit or await self._github.commit(repository, ref)
                loaded = await self._github.load(repository, commit, path)
        except TimeoutError as err:
            msg = f"GitHub did not give the skill in {seconds:.0f} seconds"
            raise FetchError(msg, "timeout") from err
        imported = _from_files(loaded.files, skipped=loaded.skipped)
        problem, _ = await load_problem(imported.doc)
        if problem is not None:
            raise SkillError("invalid_skill", f"an agent cannot load it: {problem}")
        source = SkillSource("git", repository.url, ref, path or None, commit)
        return imported, source

    async def preview(
        self,
        kind: str,
        url: str,
        ref: str | None = None,
        path: str = "",
        skill: Skill | None = None,
    ) -> dict[str, Any]:
        """What an import would save: the source, the text of ``SKILL.md``
        and the files. ``skill``: the installed skill of an update."""
        imported, source = await self.fetch(kind, url, ref, path)
        doc = imported.doc
        sha256 = doc.sha256()
        _, invocable = await load_problem(doc)
        return {
            "dry_run": True,
            "name": doc.name,
            "description": doc.description,
            "text": doc.text,
            "files": sorted(doc.files),
            "file_text": {p: doc.files[p] for p in sorted(doc.files)},
            "size": doc.size,
            "sha256": sha256,
            "skipped": list(imported.skipped),
            "source": source.to_data(),
            # GitHub shows a commit of a fork under the address of the first
            # repository: the owner did not need to accept it.
            "commit_link": source.kind == "git"
            and names_commit(source.ref or "", source.pin or ""),
            "model_invocable": invocable,
            "warnings": _warnings(doc),
            "changed": skill is None or skill.sha256 != sha256,
        }

    async def import_skill(
        self,
        kind: str,
        url: str,
        ref: str | None = None,
        path: str = "",
        expected: Expected | None = None,
    ) -> ImportResult:
        """Import a skill into the shared library. ``expected`` is the
        content of the preview. An import from GitHub needs it."""
        imported, source = await self._fetch_expected(kind, url, ref, path, expected)
        _check_free(imported.doc.name)
        skill = await self._db.run(
            lambda c: store.create_skill(
                c,
                imported.doc,
                owner_agent_id=None,
                source=source,
                author=None,
                note=_IMPORT_NOTE + kind,
            )
        )
        await self.refresh_shared()
        self._publish("created", skill.id)
        return ImportResult(skill, True, imported.skipped)

    async def _fetch_expected(
        self, kind: str, url: str, ref: str | None, path: str, expected: Expected | None
    ) -> tuple[ImportedSkill, SkillSource]:
        if expected is None and kind != GITHUB:
            return await self.fetch(kind, url, ref, path)
        if expected is None:
            msg = (
                "an import from GitHub needs commit and sha256: get them with "
                "dry_run first"
            )
            raise SkillError("preview_needed", msg)
        imported, source = await self.fetch(kind, url, ref, path, expected.commit)
        if imported.doc.sha256() != expected.sha256:
            msg = "the content is not the content of the preview"
            raise SkillError("content_changed", msg, status=409)
        return imported, source

    async def _update_source(
        self, skill_id: str, ref: str | None
    ) -> tuple[Skill, tuple[str, str, str | None, str]]:
        """The installed skill, and the source of its update."""
        skill = await self.get(skill_id)
        source = skill.source
        if source.kind not in {"url", "git"} or source.url is None:
            msg = "the skill has no import source"
            raise SkillError("no_source", msg, status=409)
        if ref is not None and source.kind != "git":
            msg = "only a Git import takes a ref"
            raise SkillError("invalid_ref", msg)
        kind = source.kind
        if kind == "git" and await self._came_from_github(skill_id):
            kind = GITHUB
        return skill, (kind, source.url, ref or source.ref, source.path or "")

    async def _came_from_github(self, skill_id: str) -> bool:
        """True for an install of the GitHub client. A Git import of a
        GitHub URL keeps the Git command: it finds a ``SKILL.md`` in a
        subfolder, and it reads a repository of any number of files."""
        first = await self.read_version(skill_id, 1)
        return first is not None and first.note == _IMPORT_NOTE + GITHUB

    async def preview_update(
        self, skill_id: str, ref: str | None = None
    ) -> dict[str, Any]:
        """What an update would save."""
        skill, source = await self._update_source(skill_id, ref)
        return await self.preview(*source, skill=skill)

    async def update(
        self, skill_id: str, ref: str | None = None, expected: Expected | None = None
    ) -> ImportResult:
        """Fetch an imported skill again from its source.

        ``ref`` changes the Git ref (for example a new tag). A new content
        adds a version. The same content only records the new pin. An update
        from GitHub needs the content of the preview (``expected``).
        """
        _, source = await self._update_source(skill_id, ref)
        imported, new_source = await self._fetch_expected(*source, expected)
        updated, changed = await self._db.run(
            lambda c: store.add_version(
                c,
                skill_id,
                imported.doc,
                author=None,
                note=f"update from {source[0]}",
                source=new_source,
            )
        )
        self._publish("updated", skill_id)
        return ImportResult(updated, changed, imported.skipped)

    async def promote(self, skill_id: str) -> Skill:
        """Move an agent skill to the shared library."""
        _check_free((await self.get(skill_id)).name)
        skill = await self._db.run(lambda c: store.promote_skill(c, skill_id))
        await self.refresh_shared()
        self._publish("updated", skill_id)
        return skill

    async def delete(self, skill_id: str) -> None:
        """Delete a skill and its history. A shared skill that an agent or
        a default names stays (``skill_in_use``)."""
        await self._db.run(lambda c: store.delete_skill(c, skill_id))
        await self.refresh_shared()
        self._publish("deleted", skill_id)

    # --------------------------------------------------------------- find

    async def find(self, query: str) -> dict[str, Any]:
        """The skills for a search or for a pasted GitHub URL (TASK-230):
        the library of the app, the installed skills and GitHub. A problem
        of GitHub is a ``notice`` next to the skills that the app found."""
        query = query.strip()
        if len(query) > MAX_QUERY:
            msg = f"the search text has at most {MAX_QUERY} characters"
            raise SkillError("invalid_query", msg)
        shared = {s.name: s for s in await self.list_skills("shared")}
        try:
            place = parse_source(query)
        except FetchError as err:
            return {"results": [], "notice": _notice(err)}
        rows: list[dict[str, Any]] = []
        if place is None:
            rows = await _local_results(words_of(query), shared)
            answer = await self._github.search(query)
        else:
            try:
                answer = await self._github.list_source(place)
            except FetchError as err:
                answer = SearchAnswer((), err)
        rows += [_found_row(s, shared) for s in answer.found if not _is_listed(s, rows)]
        notice = None if answer.error is None else _notice(answer.error)
        if notice is None and place is not None and answer.total > len(answer.found):
            notice = {
                "code": "more_skills",
                "message": f"This place has {answer.total} skills. Paste the URL "
                "of the folder of one skill to see a skill that is not in the list",
                "retry_at": None,
            }
        return {"results": rows, "notice": notice}


async def _local_results(
    words: Sequence[str], shared: Mapping[str, Skill]
) -> list[dict[str, Any]]:
    """The library skills and the shared skills that match the words."""
    rows = [
        _row(s.name, s.description, "library", "installed")
        for s in await library_skills()
    ]
    rows += [
        _row(
            s.name,
            s.description,
            "installed",
            "installed",
            skill_id=s.id,
            url=s.source.url,
            ref=s.source.ref,
            path=s.source.path,
        )
        for s in shared.values()
    ]
    found = [r for r in rows if matches(words, f"{r['name']} {r['description']}")]
    return sorted(found, key=lambda r: r["name"]) if words else []


def _row(  # noqa: PLR0913 - the fields of one JSON row
    name: str,
    description: str,
    source: str,
    state: str,
    *,
    skill_id: str | None = None,
    url: str | None = None,
    ref: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "source": source,
        "state": state,
        "skill_id": skill_id,
        "url": url,
        "ref": ref,
        "path": path or None,
    }


def _found_row(skill: FoundSkill, shared: Mapping[str, Skill]) -> dict[str, Any]:
    """The row of a GitHub skill. ``state``: ``installed`` for the same
    place, ``name_taken`` for another skill with the name."""
    other = shared.get(skill.name)
    state = "available"
    if is_reserved(skill.name):
        state = "name_taken"
    elif other is not None:
        same = _same_place(skill, other.source.url, other.source.path)
        state = "installed" if same else "name_taken"
    return _row(
        skill.name,
        skill.description,
        GITHUB,
        state,
        skill_id=None if other is None else other.id,
        url=skill.repository.url,
        ref=skill.ref,
        path=skill.path,
    )


def _is_listed(skill: FoundSkill, rows: Sequence[Mapping[str, Any]]) -> bool:
    """True when the list has the installed skill of the same place."""
    return any(
        r["name"] == skill.name and _same_place(skill, r["url"], r["path"])
        for r in rows
    )


def _same_place(skill: FoundSkill, url: str | None, path: str | None) -> bool:
    """True when a source names the folder of ``skill``. GitHub does not
    look at the case of an owner and of a repository. A path has a case."""
    repository = repository_of_url(url)
    return (
        repository is not None
        and repository.full_name.lower() == skill.repository.full_name.lower()
        and (path or "") == skill.path
    )


def _notice(err: FetchError) -> dict[str, Any]:
    retry = (
        datetime.fromtimestamp(err.retry_at, UTC).isoformat(timespec="seconds")
        if isinstance(err, RateLimitError)
        else None
    )
    return {"code": err.code, "message": err.message, "retry_at": retry}


_SCANNER = ArtifactScanner()


def _warnings(doc: SkillDoc) -> list[dict[str, Any]]:
    """The files with text that looks like an attack on an agent, for the
    operator. No finding does not mean that the skill is safe."""
    texts = {SKILL_FILE: doc.text, **doc.files}
    found = ((path, _SCANNER.scan(text).threats) for path, text in texts.items())
    return [{"file": path, "threats": list(t)} for path, t in found if t]


def _check_free(name: str) -> None:
    """Refuse a shared skill with the name of a skill of the app."""
    if is_reserved(name):
        msg = f"the app has a skill named {name!r}"
        raise SkillError("name_taken", msg, status=409)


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
