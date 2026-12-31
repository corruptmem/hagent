"""The skill library (task-51.2): format, storage, visibility and the prompt."""

from __future__ import annotations

import io
import tarfile
import tracemalloc
import zipfile
import zlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.skills.fetch import GitTree
from hagent_app.skills.format import (
    SkillFormatError,
    parse_skill,
)
from hagent_app.skills.importer import (
    MAX_ARCHIVE_MEMBERS,
    skill_from_download,
)
from hagent_app.skills.service import SkillLibrary
from hagent_app.skills.store import SkillError
from helpers.skills import own_skill
from helpers.tools import Harness, harness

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
    # The tool rig has no skill tools since TASK-255.3: the library alone.
    return SkillLibrary(h.db)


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


# ----------------------------------------------------- storage and access


async def test_an_agent_never_sees_another_agents_skills(h: Harness) -> None:
    library = _library(h)
    one = await h.agent(name="One")
    two = await h.agent(name="Two")
    await own_skill(library, one.id, "secret", "One only.", "Secret text.")
    assert [v.skill.name for v in await library.visible(one.id)] == ["secret"]
    assert await library.visible(two.id) == []
    assert await library.resolve(two.id, "secret") is None
    assert await library.load(two.id, "secret") is None
    # Two can use the same name in its own name space.
    own = await own_skill(library, two.id, "secret", "Two only.", "Other.")
    loaded = await library.load(two.id, "secret")
    assert loaded is not None
    assert loaded.skill.id == own.id


async def test_promote_moves_a_skill_and_keeps_history(h: Harness) -> None:
    library = _library(h)
    one = await h.agent(name="One")
    two = await h.agent(name="Two")
    skill = await own_skill(library, one.id, "tips", "Tips.", "V1.")
    await own_skill(library, one.id, "tips", "Tips.", "V2.")
    promoted = await library.promote(skill.id)
    assert promoted.shared
    assert promoted.promoted_from == one.id
    assert promoted.current_version == 2
    assert [v.version for v in await library.versions(skill.id)] == [2, 1]
    assert (await library.resolve(two.id, "tips")) is not None
    with pytest.raises(SkillError) as err:
        await library.promote(skill.id)
    assert err.value.code == "already_shared"


# --------------------------------------------------------------- imports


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


# ---------------------------------------------------------- definition


# ---------------------------------------------------------------- prompt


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
