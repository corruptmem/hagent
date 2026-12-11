"""The skill library (task-51.2): format, storage, visibility and the prompt."""

from __future__ import annotations

import io
import json
import struct
import tarfile
import tracemalloc
import zipfile
import zlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from hagent_app.agents.definition import AgentDefinition, SkillRef
from hagent_app.pipeline.turns.config import TurnsConfig
from hagent_app.pipeline.turns.prompt import PromptBuilder, dumps, sha256
from hagent_app.skills.context import build_skill_context
from hagent_app.skills.fetch import Download, FetchError, GitTree
from hagent_app.skills.format import (
    MAX_FILE_BYTES,
    SkillFormatError,
    compose_skill,
    parse_skill,
)
from hagent_app.skills.importer import (
    MAX_ARCHIVE_MEMBERS,
    skill_from_download,
    skill_from_files,
)
from hagent_app.skills.service import SkillLibrary
from hagent_app.skills.store import SkillError
from hagent_app.tools import ToolContext
from helpers.tools import Harness, harness
from pydantic import ValidationError

GUIDE = (
    "---\n"
    "name: heating-guide\n"
    "description: >\n"
    "  How to plan heating. Use it for schedules.\n"
    "license: MIT\n"
    "metadata:\n"
    "  author: example\n"
    "allowed-tools: Bash Read\n"
    "---\n"
    "\n"
    "# Heating\n"
    "\n"
    "Plan in two steps.\n"
)


def _skill(name: str, body: str = "Text.", description: str = "A skill.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}\n"


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


def _library(h: Harness) -> SkillLibrary:
    assert h.skills is not None
    return h.skills.library


# ---------------------------------------------------------------- format


def test_parse_agent_skills_format() -> None:
    doc = parse_skill(GUIDE, {"references/a.md": "A\r\nB"})
    assert doc.name == "heating-guide"
    assert doc.description == "How to plan heating. Use it for schedules."
    assert doc.body.startswith("# Heating")
    assert doc.extra == {
        "license": "MIT",
        "allowed-tools": "Bash Read",
        "metadata": {"author": "example"},
    }
    assert doc.files == {"references/a.md": "A\nB"}
    assert len(doc.sha256()) == 64


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("no front matter", "invalid_skill"),
        ("---\nname: x\n", "invalid_skill"),
        (_skill("Bad_Name"), "invalid_skill"),
        (_skill("-lead"), "invalid_skill"),
        (_skill("a--b"), "invalid_skill"),
        (_skill("a" * 65), "invalid_skill"),
        ("---\nname: ok\n---\nbody\n", "invalid_skill"),
        (_skill("ok", body=""), "invalid_skill"),
        ("---\n- a list\n---\nbody\n", "invalid_skill"),
        ("---\nname: &a ok\ndescription: *a\n---\nbody\n", "invalid_skill"),
        ("---\nname: ok\ndescription: " + "d" * 1025 + "\n---\nb\n", "invalid_skill"),
        (_skill("ok", body="x" * 70_000), "too_large"),
    ],
)
def test_parse_refuses_invalid_skills(text: str, code: str) -> None:
    with pytest.raises(SkillFormatError) as err:
        parse_skill(text)
    assert err.value.code == code


@pytest.mark.parametrize(
    "path", ["../x.md", "/abs.md", "a//b.md", "SKILL.md", "a b.md"]
)
def test_parse_refuses_unsafe_file_paths(path: str) -> None:
    with pytest.raises(SkillFormatError) as err:
        parse_skill(_skill("ok"), {path: "x"})
    assert err.value.code == "invalid_path"


def test_parse_limits_file_size_and_count() -> None:
    with pytest.raises(SkillFormatError, match="larger than"):
        parse_skill(_skill("ok"), {"a.md": "x" * (MAX_FILE_BYTES + 1)})
    with pytest.raises(SkillFormatError, match="at most"):
        parse_skill(_skill("ok"), {f"f{i}.md": "x" for i in range(51)})
    with pytest.raises(SkillFormatError, match="in total"):
        parse_skill(_skill("ok"), {f"f{i}.md": "x" * MAX_FILE_BYTES for i in range(5)})


def test_compose_round_trips() -> None:
    doc = compose_skill("my-skill", "Does: things", "Step 1.\n\nStep 2.")
    again = parse_skill(doc.text)
    assert (again.name, again.description, again.body) == (
        "my-skill",
        "Does: things",
        "Step 1.\n\nStep 2.",
    )


# ----------------------------------------------------- storage and access


async def test_versions_history_and_no_op_write(h: Harness) -> None:
    library = _library(h)
    agent = await h.agent()
    skill, changed = await library.agent_write(agent.id, "notes", "Notes.", "One.")
    assert (skill.current_version, changed) == (1, True)
    same, changed = await library.agent_write(agent.id, "notes", "Notes.", "One.")
    assert (same.current_version, changed) == (1, False)
    newer, changed = await library.agent_write(
        agent.id, "notes", "Notes.", "Two.", note="better", base_version=1
    )
    assert (newer.current_version, changed) == (2, True)
    versions = await library.versions(skill.id)
    assert [v.version for v in versions] == [2, 1]
    assert versions[0].note == "better"
    assert versions[0].author_agent_id == agent.id
    old = await library.version(skill.id, 1)
    assert "One." in old.text
    with pytest.raises(SkillError) as err:
        await library.agent_write(agent.id, "notes", "N.", "Three.", base_version=1)
    assert err.value.code == "version_conflict"


async def test_an_agent_never_sees_another_agents_skills(h: Harness) -> None:
    library = _library(h)
    one = await h.agent(name="One")
    two = await h.agent(name="Two")
    await library.agent_write(one.id, "secret", "One only.", "Secret text.")
    assert [v.skill.name for v in await library.visible(one.id)] == ["secret"]
    assert await library.visible(two.id) == []
    assert await library.resolve(two.id, "secret") is None
    assert await library.load(two.id, "secret") is None
    # Two can use the same name in its own name space.
    own, _ = await library.agent_write(two.id, "secret", "Two only.", "Other.")
    loaded = await library.load(two.id, "secret")
    assert loaded is not None
    assert loaded.skill.id == own.id


async def test_sub_agents_inherit_the_skills_of_their_ancestors(h: Harness) -> None:
    library = _library(h)
    parent = await h.agent(name="Parent")
    child = await h.agent(name="Child")
    grandchild = await h.agent(name="Grandchild")
    lineage = {child.id: [parent.id], grandchild.id: [child.id, parent.id]}

    async def ancestors(agent_id: str) -> list[str]:
        return lineage.get(agent_id, [])

    library.lineage = ancestors
    await library.agent_write(parent.id, "plan", "Parent plan.", "P.")
    await library.agent_write(child.id, "child-notes", "Child.", "C.")
    view = {v.skill.name: v.relation for v in await library.visible(grandchild.id)}
    assert view == {"plan": "parent", "child-notes": "parent"}
    # The parent does not see the skills of its sub-agents.
    assert [v.skill.name for v in await library.visible(parent.id)] == ["plan"]
    # A sub-agent cannot replace a skill of its parent.
    with pytest.raises(SkillError) as err:
        await library.agent_write(child.id, "plan", "Mine.", "Override.")
    assert err.value.code == "name_taken"


async def test_shared_skill_wins_and_agents_cannot_replace_it(h: Harness) -> None:
    library = _library(h)
    agent = await h.agent()
    await library.agent_write(agent.id, "guide", "Mine.", "Agent text.")
    shared = await library.create(_skill("guide", "Operator text."))
    found = await library.resolve(agent.id, "guide")
    assert found is not None
    assert found.skill.id == shared.id
    assert found.relation == "shared"
    with pytest.raises(SkillError) as err:
        await library.agent_write(agent.id, "guide", "Mine.", "New.")
    assert err.value.code == "name_taken"


async def test_promote_moves_a_skill_and_keeps_history(h: Harness) -> None:
    library = _library(h)
    one = await h.agent(name="One")
    two = await h.agent(name="Two")
    skill, _ = await library.agent_write(one.id, "tips", "Tips.", "V1.")
    await library.agent_write(one.id, "tips", "Tips.", "V2.")
    promoted = await library.promote(skill.id)
    assert promoted.shared
    assert promoted.promoted_from == one.id
    assert promoted.current_version == 2
    assert [v.version for v in await library.versions(skill.id)] == [2, 1]
    assert (await library.resolve(two.id, "tips")) is not None
    # Now read-only for its author too.
    with pytest.raises(SkillError) as err:
        await library.agent_write(one.id, "tips", "Tips.", "V3.")
    assert err.value.code == "name_taken"
    with pytest.raises(SkillError) as err:
        await library.promote(skill.id)
    assert err.value.code == "already_shared"


async def test_promote_refuses_a_shared_name(h: Harness) -> None:
    library = _library(h)
    agent = await h.agent()
    skill, _ = await library.agent_write(agent.id, "tips", "Tips.", "Mine.")
    await library.create(_skill("tips"))
    with pytest.raises(SkillError) as err:
        await library.promote(skill.id)
    assert err.value.code == "name_taken"
    assert err.value.status == 409


async def test_operator_edit_and_delete(h: Harness) -> None:
    library = _library(h)
    skill = await library.create(_skill("ops", "One."))
    edited, changed = await library.edit(
        skill.id, _skill("ops", "Two."), base_version=1
    )
    assert (edited.current_version, changed) == (2, True)
    with pytest.raises(SkillError) as err:
        await library.edit(skill.id, _skill("other", "Two."))
    assert err.value.code == "name_mismatch"
    await library.delete(skill.id)
    with pytest.raises(SkillError) as err:
        await library.get(skill.id)
    assert err.value.status == 404
    rows = await h.db.run(
        lambda c: c.execute("SELECT count(*) FROM skill_versions").fetchone()[0]
    )
    assert rows == 0


async def test_operator_cannot_edit_an_agent_or_imported_skill(h: Harness) -> None:
    library = _library(h)
    agent = await h.agent()
    skill, _ = await library.agent_write(agent.id, "tips", "Tips.", "Mine.")
    with pytest.raises(SkillError) as err:
        await library.edit(skill.id, _skill("tips"))
    assert err.value.code == "read_only"


# --------------------------------------------------------------- imports


class FakeHttp:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages
        self.urls: list[str] = []

    async def get(self, url: str) -> Download:
        self.urls.append(url)
        if url not in self.pages:
            msg = "the server answered with HTTP 404"
            raise FetchError(msg, "http_error")
        return Download(url, self.pages[url])


class FakeGit:
    def __init__(self) -> None:
        self.trees: dict[str, GitTree] = {}
        self.calls: list[tuple[str, str, str]] = []

    async def fetch(self, url: str, ref: str, path: str) -> GitTree:
        self.calls.append((url, ref, path))
        return self.trees[ref]


def _zip(files: dict[str, bytes], links: tuple[str, ...] = ()) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "/etc/passwd")
    return data.getvalue()


def _tar(files: dict[str, bytes], links: tuple[str, ...] = ()) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        for name in links:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return data.getvalue()


def _library_with(h: Harness, http: Any = None, git: Any = None) -> SkillLibrary:
    return SkillLibrary(h.db, http=http, git=git)


async def test_import_from_url_records_source_and_pin(h: Harness) -> None:
    http = FakeHttp({"https://example.org/SKILL.md": GUIDE.encode()})
    library = _library_with(h, http=http)
    result = await library.import_skill("url", "https://example.org/SKILL.md")
    skill = result.skill
    assert skill.shared
    assert skill.source.kind == "url"
    assert skill.source.url == "https://example.org/SKILL.md"
    assert skill.source.pin is not None
    assert len(skill.source.pin) == 64
    # Re-import with the same content: no new version.
    again = await library.update(skill.id)
    assert again.changed is False
    assert again.skill.current_version == 1
    # New content: a new version.
    http.pages["https://example.org/SKILL.md"] = GUIDE.replace("two", "three").encode()
    newer = await library.update(skill.id)
    assert newer.changed is True
    assert newer.skill.current_version == 2
    assert newer.skill.source.pin != skill.source.pin


async def test_import_of_an_existing_name_fails(h: Harness) -> None:
    http = FakeHttp({"https://example.org/SKILL.md": GUIDE.encode()})
    library = _library_with(h, http=http)
    await library.import_skill("url", "https://example.org/SKILL.md")
    with pytest.raises(SkillError) as err:
        await library.import_skill("url", "https://example.org/SKILL.md")
    assert err.value.code == "name_taken"


async def test_import_from_git_pins_the_commit(h: Harness) -> None:
    git = FakeGit()
    git.trees["v1"] = GitTree(
        "a" * 40,
        {"SKILL.md": GUIDE.encode(), "ref/b.md": b"B", "logo.png": b"\x89PNG\0"},
    )
    git.trees["v2"] = GitTree(
        "b" * 40, {"SKILL.md": GUIDE.replace("two", "2").encode()}
    )
    library = _library_with(h, git=git)
    result = await library.import_skill(
        "git", "https://example.org/repo.git", "v1", "skills/heating"
    )
    assert git.calls == [("https://example.org/repo.git", "v1", "skills/heating")]
    assert result.skipped == ("logo.png",)
    source = result.skill.source
    assert (source.kind, source.ref, source.path, source.pin) == (
        "git",
        "v1",
        "skills/heating",
        "a" * 40,
    )
    version = await library.version(result.skill.id, None)
    assert version.files == {"ref/b.md": "B"}
    assert version.source_pin == "a" * 40
    updated = await library.update(result.skill.id, ref="v2")
    assert updated.skill.source.ref == "v2"
    assert updated.skill.source.pin == "b" * 40
    assert updated.skill.current_version == 2


async def test_git_import_needs_a_ref_and_update_needs_a_source(h: Harness) -> None:
    library = _library_with(h, git=FakeGit())
    with pytest.raises(SkillError) as err:
        await library.import_skill("git", "https://example.org/repo.git")
    assert err.value.code == "invalid_ref"
    skill = await library.create(_skill("ops"))
    with pytest.raises(SkillError) as err:
        await library.update(skill.id)
    assert err.value.code == "no_source"


def test_archive_import_zip_and_tar() -> None:
    files = {
        "pack-main/heating-guide/SKILL.md": GUIDE.encode(),
        "pack-main/heating-guide/references/a.md": b"A",
        "pack-main/heating-guide/big.bin": b"\0" * 10,
    }
    for data in (_zip(files, ("pack-main/heating-guide/link",)), _tar(files, ("x",))):
        imported = skill_from_download(data)
        assert imported.doc.name == "heating-guide"
        assert dict(imported.doc.files) == {"references/a.md": "A"}
        assert "big.bin" in imported.skipped


def test_archive_skips_unsafe_paths() -> None:
    files = {"SKILL.md": GUIDE.encode(), "../evil.md": b"x", "/abs.md": b"x"}
    for data in (_zip(files), _tar(files)):
        imported = skill_from_download(data)
        assert dict(imported.doc.files) == {}
        assert set(imported.skipped) >= {"../evil.md", "/abs.md"}


def test_archive_member_and_size_limits() -> None:
    many = {f"f{i}.md": b"x" for i in range(MAX_ARCHIVE_MEMBERS + 1)}
    many["SKILL.md"] = GUIDE.encode()
    for data in (_zip(many), _tar(many)):
        with pytest.raises(SkillFormatError) as err:
            skill_from_download(data)
        assert err.value.code == "archive_limit"
    big = {f"f{i}.bin": b"\0" * (300 * 1024) for i in range(80)}
    big["SKILL.md"] = GUIDE.encode()
    with pytest.raises(SkillFormatError) as err:
        skill_from_download(_tar(big))
    assert err.value.code == "archive_limit"


def test_archive_with_two_skills_needs_a_folder() -> None:
    files = {"a/SKILL.md": _skill("a").encode(), "b/SKILL.md": _skill("b").encode()}
    with pytest.raises(SkillFormatError) as err:
        skill_from_download(_zip(files))
    assert err.value.code == "ambiguous"
    assert skill_from_download(_zip(files), folder="b").doc.name == "b"


def test_deep_brackets_are_refused_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """8 KiB of brackets cost PyYAML seconds. The check reads only the first
    ones, and the parser never sees the text."""
    tokens = 0
    real = yaml.scan

    def scan(*args: Any, **kwargs: Any) -> Any:
        nonlocal tokens
        for token in real(*args, **kwargs):
            tokens += 1
            yield token

    monkeypatch.setattr(yaml, "scan", scan)
    for value in ("[" * 8000, "[" * 4000 + "]" * 4000, "{a: " * 2000):
        tokens = 0
        with pytest.raises(SkillFormatError, match="levels"):
            parse_skill(f"---\nname: a\ndescription: A.\nx: {value}\n---\nx\n")
        assert tokens < 150
    parse_skill("---\nname: a\ndescription: A.\nx: [[1], [2], {a: [b]}]\n---\nx\n")


def test_files_without_skill_md_fail() -> None:
    with pytest.raises(SkillFormatError, match=r"no SKILL\.md"):
        skill_from_files({"README.md": b"x"})
    with pytest.raises(SkillFormatError, match=r"not a SKILL\.md"):
        skill_from_download(b"\x89PNG\0\0")


# ---------------------------------------------------------- definition


def test_definition_skill_refs() -> None:
    base: dict[str, Any] = {
        "name": "A",
        "instructions": "x",
        "models": {"chat": {"provider": "openai", "model": "m"}},
    }
    definition = AgentDefinition.from_json(
        json.dumps({**base, "skills": [{"name": "guide", "version": 2}, {"name": "b"}]})
    )
    assert definition.skills == (SkillRef(name="guide", version=2), SkillRef(name="b"))
    assert definition.tools.skill is False
    # TASK-210.29: the data from before the switch stays the same.
    assert definition.to_data()["skills"] == [
        {"name": "guide", "version": 2},
        {"name": "b", "version": None},
    ]
    off = AgentDefinition.from_json(
        json.dumps({**base, "skills": [{"name": "guide", "enabled": False}]})
    )
    assert off.to_data()["skills"] == [
        {"name": "guide", "version": None, "enabled": False}
    ]
    assert AgentDefinition.from_json(off.to_json()) == off
    for bad in (
        [{"name": "guide"}, {"name": "guide", "version": 1}],
        [{"name": "Bad"}],
        [{"name": "ok", "version": 0}],
        [{"name": f"s{i}"} for i in range(21)],
    ):
        with pytest.raises(ValidationError):
            AgentDefinition.from_json(json.dumps({**base, "skills": bad}))


# ---------------------------------------------------------------- prompt


async def test_fallback_skills_go_into_the_base_prompt(h: Harness) -> None:
    library = _library(h)
    await library.create(_skill("ops", "Operator steps.", "Ops."))
    http = FakeHttp({"https://example.org/SKILL.md": GUIDE.encode()})
    await _library_with(h, http=http).import_skill(
        "url", "https://example.org/SKILL.md"
    )
    agent = await h.agent(
        skills=[{"name": "ops"}, {"name": "heating-guide", "version": 1}]
    )
    await library.agent_write(agent.id, "own", "Own.", "Own steps.")
    builder = PromptBuilder(h.executor, TurnsConfig())
    parts = await builder.base_parts(ToolContext(agent))
    text = parts.render()
    assert "# Skills" in text
    assert "Operator steps." in text
    assert "The operator wrote this skill." in text
    assert "Plan in two steps." in text
    assert "https://example.org/SKILL.md" in text
    assert "untrusted source" in text
    # Only the skills that the definition names.
    assert "Own steps." not in text
    assert text.index("# Instructions") < text.index("# Skills")
    assert len(parts.skill_identity) == 2


async def test_fallback_skill_of_another_agent_injects_nothing(h: Harness) -> None:
    library = _library(h)
    other = await h.agent(name="Other")
    await library.agent_write(other.id, "secret", "Secret.", "Secret steps.")
    agent = await h.agent(skills=[{"name": "secret"}])
    builder = PromptBuilder(h.executor, TurnsConfig())
    parts = await builder.base_parts(ToolContext(agent))
    text = parts.render()
    assert "Secret steps." not in text
    assert "## Skill secret\n\nNot available to this agent." in text


async def test_agent_cannot_replace_a_fallback_skill(h: Harness) -> None:
    library = _library(h)
    await library.create(_skill("ops", "Operator steps."))
    agent = await h.agent(skills=[{"name": "ops"}], tools__skill=True)
    result = await h.call(
        agent,
        "skill.write",
        {"name": "ops", "description": "Mine.", "instructions": "Agent steps."},
    )
    assert result.error_code == "skill_read_only"
    parts = await PromptBuilder(h.executor, TurnsConfig()).base_parts(
        ToolContext(agent)
    )
    assert "Operator steps." in parts.render()
    assert "Agent steps." not in parts.render()


async def test_fingerprint_without_skills_is_unchanged(h: Harness) -> None:
    agent = await h.agent()
    parts = await PromptBuilder(h.executor, TurnsConfig()).base_parts(
        ToolContext(agent)
    )
    assert parts.skills == ""
    # The formula before task-51.2.
    old = sha256(
        dumps([parts.scopes, parts.tools, parts.memory, parts.items is not None])
    )
    assert parts.hashes()["definition"] == old


async def test_a_new_skill_version_changes_the_fingerprint(h: Harness) -> None:
    library = _library(h)
    skill = await library.create(_skill("ops", "One."))
    agent = await h.agent(skills=[{"name": "ops"}])
    pinned = await h.agent(name="Pinned", skills=[{"name": "ops", "version": 1}])
    builder = PromptBuilder(h.executor, TurnsConfig())
    before = (await builder.base_parts(ToolContext(agent))).fingerprint()
    before_pinned = (await builder.base_parts(ToolContext(pinned))).fingerprint()
    await library.edit(skill.id, _skill("ops", "Two."))
    after = await builder.base_parts(ToolContext(agent))
    assert after.fingerprint() != before
    assert "Two." in after.render()
    pinned_after = await builder.base_parts(ToolContext(pinned))
    assert pinned_after.fingerprint() == before_pinned
    assert "One." in pinned_after.render()


async def test_skill_context_without_library_marks_skills_missing() -> None:
    context = await build_skill_context(None, "a" * 32, [SkillRef(name="ops")])
    assert "Not available to this agent." in context.text
    assert context.identity == ("missing:ops",)
    assert (await build_skill_context(None, "a" * 32, [])).text == ""
    # A skill that is off gives no text (TASK-210.29).
    off = SkillRef(name="off", enabled=False)
    assert (await build_skill_context(None, "a" * 32, [off])).text == ""
    both = await build_skill_context(None, "a" * 32, [off, SkillRef(name="ops")])
    assert both == context


# ------------------------------------------- security review (task-51.2)


def _gzip_stream(chunks: Any) -> bytes:
    deflate = zlib.compressobj(9, zlib.DEFLATED, 31)
    out = [deflate.compress(chunk) for chunk in chunks]
    out.append(deflate.flush())
    return b"".join(out)


def test_tar_bomb_with_a_huge_long_name_header_stays_bounded() -> None:
    size = 300 * 1024 * 1024
    header = tarfile.TarInfo("././@LongLink")
    header.type = tarfile.GNUTYPE_LONGNAME
    header.size = size
    head = header.tobuf(format=tarfile.USTAR_FORMAT)

    def chunks() -> Any:
        yield head
        block = b"a" * (1024 * 1024)
        for _ in range(size // len(block)):
            yield block

    data = _gzip_stream(chunks())
    assert len(data) < 1024 * 1024
    tracemalloc.start()
    try:
        with pytest.raises(SkillFormatError) as err:
            skill_from_download(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert err.value.code == "archive_limit"
    assert peak < 64 * 1024 * 1024


def test_tar_long_name_header_size_is_limited() -> None:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz", format=tarfile.GNU_FORMAT) as tar:
        for name, content in (("SKILL.md", GUIDE.encode()), ("a" * 70_000, b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    with pytest.raises(SkillFormatError) as err:
        skill_from_download(data.getvalue())
    assert err.value.code == "archive_limit"


def test_cut_or_padded_gzip_fails_cleanly() -> None:
    good = _tar({"SKILL.md": GUIDE.encode()})
    for bad in (good[: len(good) // 2], good + b"extra", b"\x1f\x8b" + b"\0" * 20):
        with pytest.raises(SkillFormatError) as err:
            skill_from_download(bad)
        assert err.value.code == "invalid_archive"


def _patched_zip(flag: int | None = None, method: int | None = None) -> bytes:
    data = bytearray(
        _zip({"SKILL.md": GUIDE.encode(), "ref/a.md": b"some reference text"})
    )
    central = data.rfind(b"PK\x01\x02")
    if flag is not None:
        struct.pack_into("<H", data, central + 8, flag)
    if method is not None:
        struct.pack_into("<H", data, central + 10, method)
    return bytes(data)


def test_zip_member_errors_fail_cleanly() -> None:
    crc = bytearray(_zip({"SKILL.md": GUIDE.encode(), "ref/a.md": b"x" * 50}))
    position = crc.find(b"x" * 50)
    crc[position] = ord("y")
    for data in (_patched_zip(flag=0x1), _patched_zip(method=99), bytes(crc)):
        with pytest.raises(SkillFormatError) as err:
            skill_from_download(data)
        assert err.value.code == "invalid_archive"


def test_deep_yaml_fails_cleanly() -> None:
    text = "---\nname: ok\ndescription: " + "[" * 3500 + "]" * 3500 + "\n---\nb\n"
    with pytest.raises(SkillFormatError) as err:
        parse_skill(text)
    assert err.value.code == "invalid_skill"


async def test_skill_block_puts_the_source_line_first(h: Harness) -> None:
    http = FakeHttp({"https://example.org/SKILL.md": GUIDE.encode()})
    await _library_with(h, http=http).import_skill(
        "url", "https://example.org/SKILL.md"
    )
    agent = await h.agent(skills=[{"name": "heating-guide"}])
    text = (
        await PromptBuilder(h.executor, TurnsConfig()).base_parts(ToolContext(agent))
    ).render()
    block = text[text.index("## Skill heating-guide") :]
    trust = block.index("This skill came from")
    fence = block.index("```markdown")
    assert trust < fence
    assert "Description:" not in block
    assert block.index("How to plan heating") > fence


async def test_skill_write_approval_request_holds_the_text(h: Harness) -> None:
    agent = await h.agent(tools__skill=True)
    short = await h.call(
        agent,
        "skill.write",
        {
            "name": "mine",
            "description": "Mine.",
            "instructions": "Do the task.",
            "files": {"a.md": "File text."},
        },
        dry_run=True,
    )
    request = short.data["request"]
    assert request["instructions"] == "Do the task."
    assert request["files"] == {"a.md": "File text."}
    assert "clipped" not in request
    long = await h.call(
        agent,
        "skill.write",
        {"name": "mine", "description": "Mine.", "instructions": "x" * 30_000},
        dry_run=True,
    )
    request = long.data["request"]
    assert len(request["instructions"]) == 20_000
    assert "first 20000 characters" in request["clipped"]
