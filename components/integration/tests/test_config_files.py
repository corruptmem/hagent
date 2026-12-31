"""The config files of HA (TASK-300)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from custom_components.hagent import config_check, config_files, config_rules
from custom_components.hagent.config_files import ConfigFiles
from custom_components.hagent.config_rules import RuleError, digest
from homeassistant.core import HomeAssistant

RULES = json.loads(
    (Path(__file__).resolve().parents[3] / "docs" / "config-file-rules.json").read_text(
        encoding="utf-8"
    )
)
type Json = dict[str, Any]
CONFIG = "homeassistant:\n  packages: !include_dir_named packages\n"
HEAT = "input_boolean:\n  heat:\n    name: Heat\n"
HEAT2 = "input_boolean:\n  heat:\n    name: Heating\n"
SECRET = "hunter2secret"


@pytest.fixture
def folder(hass: HomeAssistant, tmp_path: Path) -> Iterator[Path]:
    """A config folder with some files that no agent may see."""
    root = tmp_path / "config"
    for name in ("packages", ".storage", "custom_components/x", "www"):
        (root / name).mkdir(parents=True)
    texts = {
        "configuration.yaml": CONFIG,
        "secrets.yaml": f"pw: {SECRET}\n",
        "packages/heat.yaml": HEAT,
        "automations.yaml": "[]\n",
        "scripts.yaml": "{}\n",
        ".storage/auth": "{}",
        "custom_components/x/services.yaml": "a: 1\n",
        "home-assistant.log": "log\n",
    }
    for name, text in texts.items():
        (root / name).write_text(text)
    hass.config.config_dir = str(root)
    yield root


@pytest.fixture
def files(hass: HomeAssistant, folder: Path) -> ConfigFiles:
    return ConfigFiles(hass)


@pytest.fixture
def no_check(monkeypatch: pytest.MonkeyPatch) -> list[Json]:
    """The check of HA finds nothing. The tests of the disk need no process."""
    calls: list[Json] = []

    async def passed(_self: ConfigFiles, work: Path) -> Json:
        calls.append(json.loads((work / "request.json").read_text()))
        found: Json = {"loaded": [], "changed": {}, "unchecked": [], "problems": []}
        return {**found, "fatal": None, "known": True}

    monkeypatch.setattr(ConfigFiles, "_run_check", passed)
    return calls


def edit(path: str, old: str | None, new: str | None) -> Json:
    base = None if old is None else digest(old)
    return {"path": path, "base": base, "content": new}


async def write(files: ConfigFiles, *edits: Json, ident: str = "operation-1") -> Json:
    msg = {"op": "write", "operation": ident, "files": list(edits)}
    return await files.handle(msg, lambda: True)


def tree(root: Path) -> dict[str, str]:
    """Each file outside the folder of hagent."""
    return {
        str(p.relative_to(root)): p.read_text()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "hagent_files" not in p.parts
    }


# ------------------------------------------------------------- the rules


def test_paths() -> None:
    """One test for all: each test of this folder starts a HA."""
    for case in RULES["paths"]:
        for write_it in (False, True):
            code = None
            try:
                config_rules.parse_path(case["path"], write=write_it)
            except RuleError as err:
                code = err.code
            assert code == case["write" if write_it else "read"], case


def test_contents() -> None:
    for case in RULES["contents"]:
        parts = config_rules.parse_path(case["path"])
        try:
            found = config_rules.check_content(parts, case["new"], case["old"])
        except RuleError as err:
            assert err.code == case["code"], case
        else:
            assert case["code"] is None, case
            assert sorted("/".join(t) for t in found) == case["targets"]


# -------------------------------------------------------------- the read


async def test_list_shows_only_open_files(files: ConfigFiles) -> None:
    found = await files.handle({"op": "list"}, lambda: True)
    assert [f["path"] for f in found["files"]] == [
        "automations.yaml",
        "configuration.yaml",
        "packages/heat.yaml",
        "scripts.yaml",
    ]
    assert found["truncated"] is False


async def test_read(files: ConfigFiles) -> None:
    msg = {"op": "read", "path": "packages/heat.yaml"}
    found = await files.handle(msg, lambda: True)
    assert found == {
        "path": "packages/heat.yaml",
        "content": HEAT,
        "digest": digest(HEAT),
    }


def _links(root: Path) -> dict[str, str]:
    """Each way out of the folder, with its path."""
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "x.yaml").write_text("outside: 1\n")
    (root / "packages/link.yaml").symlink_to(root / "secrets.yaml")
    (root / "packages/out.yaml").symlink_to(outside / "x.yaml")
    (root / "linked").symlink_to(outside)
    (root / "storage").symlink_to(root / ".storage")
    os.link(root / "secrets.yaml", root / "packages/hard.yaml")
    os.mkfifo(root / "packages/pipe.yaml")
    return {
        "packages/link.yaml": "closed_path",
        "packages/out.yaml": "closed_path",
        "linked/x.yaml": "closed_path",
        "packages/hard.yaml": "closed_path",
        "packages/pipe.yaml": "closed_path",
    }


async def test_no_way_out_of_the_folder(files: ConfigFiles, folder: Path) -> None:
    before = tree(folder)
    for path, code in _links(folder).items():
        with pytest.raises(RuleError) as err:
            await files.handle({"op": "read", "path": path}, lambda: True)
        assert err.value.code == code, path
        for base in (None, "x: 1\n", f"pw: {SECRET}\n"):
            ident = uuid.uuid4().hex
            result = await write(files, edit(path, base, "a: 1\n"), ident=ident)
            assert result["state"] == "refused", path
    result = await write(files, edit("linked/new.yaml", None, "a: 1\n"))
    assert result["code"] == "closed_path"
    assert not (folder.parent / "outside/new.yaml").exists()
    found = await files.handle({"op": "list"}, lambda: True)
    assert len(found["files"]) == 4
    for path in ("packages/link.yaml", "packages/out.yaml", "packages/hard.yaml"):
        (folder / path).unlink()
    (folder / "linked").unlink()
    (folder / "storage").unlink()
    assert tree(folder) == before


async def test_a_folder_that_becomes_a_symlink(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    """The swap comes after the check and before the write."""
    real = config_files.Folder.write

    def swap(self: Any, parts: Any, old: Any, new: Any) -> None:
        if not (folder / "packages").is_symlink():
            shutil.move(folder / "packages", folder.parent / "moved")
            (folder / "packages").symlink_to(folder.parent / "moved")
        real(self, parts, old, new)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config_files.Folder, "write", swap)
        result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert result["code"] == "closed_path"
    assert (folder.parent / "moved/heat.yaml").read_text() == HEAT


async def test_an_include_over_a_symlink(files: ConfigFiles, folder: Path) -> None:
    (folder / "packages/link.yaml").symlink_to(folder / "secrets.yaml")
    new = CONFIG + "script: !include packages/link.yaml\n"
    result = await write(files, edit("configuration.yaml", CONFIG, new))
    assert result["code"] == "closed_include"


# ------------------------------------------------------------- the write


async def test_write_many_files(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    (folder / "configuration.yaml").chmod(0o640)
    script = "{}\n"
    result = await write(
        files,
        edit("configuration.yaml", CONFIG, CONFIG + "logger:\n"),
        edit("packages/new/deep.yaml", None, "a: 1\r\n"),
        edit("scripts.yaml", script, None),
    )
    assert result["state"] == "done"
    assert (folder / "configuration.yaml").read_text() == CONFIG + "logger:\n"
    assert (folder / "configuration.yaml").stat().st_mode & 0o777 == 0o640
    assert (folder / "packages/new/deep.yaml").read_bytes() == b"a: 1\r\n"
    assert not (folder / "scripts.yaml").exists()
    work = folder / ".storage/hagent_files"
    assert [p.name for p in work.iterdir()] == ["results.json"]
    assert work.stat().st_mode & 0o777 == 0o700
    # The same operation again gives the result of the first one.
    again = await write(files, edit("scripts.yaml", None, "b: 1\n"))
    assert again == result
    assert not (folder / "scripts.yaml").exists()
    status = {"op": "status", "operation": "operation-1"}
    assert await files.handle(status, lambda: True) == result
    unknown = await files.handle({"op": "status", "operation": "x"}, lambda: True)
    assert unknown["state"] == "unknown"


async def test_a_changed_file_stops_the_whole_write(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    before = tree(folder)
    result = await write(
        files,
        edit("packages/heat.yaml", HEAT, HEAT2),
        edit("scripts.yaml", "other\n", "b: 1\n"),
    )
    assert (result["state"], result["code"]) == ("refused", "changed")
    assert tree(folder) == before


async def test_a_file_that_changes_during_the_check(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(_self: ConfigFiles, _work: Path) -> Json:
        (folder / "scripts.yaml").write_text("other: {}\n")
        found: Json = {"loaded": [], "changed": {}, "unchecked": [], "problems": []}
        return {**found, "fatal": None, "known": True}

    monkeypatch.setattr(ConfigFiles, "_run_check", slow)
    result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert result["code"] == "busy"
    assert (folder / "packages/heat.yaml").read_text() == HEAT


async def test_the_option_goes_off_during_the_check(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    msg = {
        "op": "write",
        "operation": "operation-1",
        "files": [edit("packages/heat.yaml", HEAT, HEAT2)],
    }
    result = await files.handle(msg, lambda: False)
    assert result["code"] == "option_off"
    assert (folder / "packages/heat.yaml").read_text() == HEAT


@pytest.mark.parametrize(
    ("edits", "code"),
    [
        ([], "too_large"),
        ([edit(f"p{i}.yaml", None, "a: 1\n") for i in range(21)], "too_large"),
        ([edit("a.yaml", None, "#" * (512 * 1024 + 1))], "too_large"),
        ([edit(f"{i}.yaml", None, "#" * 400_000) for i in range(3)], "too_large"),
        ([edit("a.yaml", None, None)], "bad_message"),
        ([edit("a.yaml", None, "a: 1"), edit("A.yaml", None, "b: 1")], "bad_message"),
        ([{"path": "a.yaml", "base": 1, "content": "a"}], "bad_message"),
        (["x"], "bad_message"),
        ([edit("secrets.yaml", f"pw: {SECRET}\n", "pw: x\n")], "closed_path"),
        ([edit("../a.yaml", None, "a: 1\n")], "bad_path"),
        ([edit("automations.yaml", "[]\n", "[1]\n")], "closed_path"),
        ([edit(".storage/x.yaml", None, "a: 1\n")], "closed_path"),
    ],
)
async def test_bad_changes(
    files: ConfigFiles, folder: Path, edits: list[Any], code: str
) -> None:
    before = tree(folder)
    result = await write(files, *edits)
    assert (result["state"], result["code"]) == ("refused", code)
    assert tree(folder) == before


# --------------------------------------------------- a stop in the middle


class Stop(BaseException):
    """The process ends here: no clean-up of the code runs after it."""


STEPS = [("rename", n) for n in range(1, 8)] + [("unlink", n) for n in range(1, 4)]


@pytest.mark.parametrize(("call", "number"), STEPS)
async def test_a_stop_at_each_step(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    folder: Path,
    no_check: list[Json],
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    number: int,
) -> None:
    """After the next start, all files are new or all files are old."""
    before = tree(folder)
    edits = [
        edit("configuration.yaml", CONFIG, CONFIG + "logger:\n"),
        edit("packages/heat.yaml", HEAT, HEAT2),
        edit("packages/new.yaml", None, "a: 1\n"),
        edit("scripts.yaml", "{}\n", None),
    ]
    after = {
        **before,
        "configuration.yaml": CONFIG + "logger:\n",
        "packages/heat.yaml": HEAT2,
        "packages/new.yaml": "a: 1\n",
    }
    del after["scripts.yaml"]
    real, count, dead = getattr(os, call), 0, False

    def step(*args: Any, **kwargs: Any) -> Any:
        nonlocal count, dead
        count += 1
        dead = dead or count == number
        if dead:
            raise Stop
        return real(*args, **kwargs)

    first = ConfigFiles(hass)
    monkeypatch.setattr(os, call, step)
    edits_now = first._edits(edits)
    result = {"state": "done", "reload": [], "restart": [], "unused": []}
    stopped = False
    try:
        first._commit("operation-1", edits_now, result)
    except Stop:
        stopped = True
    monkeypatch.undo()

    second = ConfigFiles(hass)
    await second.recover()
    now = {k: v for k, v in tree(folder).items() if ".hagent-" not in k}
    status = {"op": "status", "operation": "operation-1"}
    found = await second.handle(status, lambda: True)
    if found["state"] == "unknown":
        assert stopped
        assert now == before
    else:
        assert found["state"] == "done"
        assert now == after
    assert not (folder / ".storage/hagent_files/journal.json").exists()


async def test_a_third_content_after_a_stop(hass: HomeAssistant, folder: Path) -> None:
    """Another program changed a file after the stop. It keeps its content, and
    the others go back."""
    first = ConfigFiles(hass)
    edits = first._edits(
        [
            edit("packages/heat.yaml", HEAT, HEAT2),
            edit("scripts.yaml", "{}\n", "a: {}\n"),
        ]
    )
    journal = {
        "id": "operation-1",
        "files": [e.to_json() for e in edits],
        "result": {"state": "done", "restart": []},
    }
    config_files._save(first._path(config_files.JOURNAL), journal)
    (folder / "packages/heat.yaml").write_text(HEAT2)
    (folder / "scripts.yaml").write_text("third: {}\n")
    second = ConfigFiles(hass)
    await second.recover()
    assert (folder / "packages/heat.yaml").read_text() == HEAT
    assert (folder / "scripts.yaml").read_text() == "third: {}\n"
    assert second.cut == ["packages/heat.yaml", "scripts.yaml"]
    status = {"op": "status", "operation": "operation-1"}
    found = await second.handle(status, lambda: True)
    assert (found["state"], found["code"]) == ("refused", "changed")


async def test_a_full_disk_puts_the_files_back(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    before = tree(folder)
    real = config_files.Folder.write

    def full(self: Any, parts: Any, old: Any, new: Any) -> None:
        if parts == ("scripts.yaml",) and new == "a: {}\n":
            raise OSError(28, "No space left on device")
        real(self, parts, old, new)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config_files.Folder, "write", full)
        result = await write(
            files,
            edit("packages/heat.yaml", HEAT, HEAT2),
            edit("scripts.yaml", "{}\n", "a: {}\n"),
        )
    assert (result["state"], result["code"]) == ("refused", "failed")
    assert tree(folder) == before


# ------------------------------------------------------------- the check


async def test_the_real_check(
    hass: HomeAssistant, files: ConfigFiles, folder: Path
) -> None:
    """HA checks the change in a process of its own."""
    for domain in ("input_boolean", "automation"):
        hass.services.async_register(domain, "reload", lambda _call: None)
    before = tree(folder)
    blueprint = (
        "blueprint:\n  name: X\n  domain: automation\ntriggers: []\nactions: []\n"
    )

    async def good() -> Json:
        msg = {
            "op": "check",
            "files": [
                edit("packages/heat.yaml", HEAT, HEAT2),
                edit("packages/tz.yaml", None, "logger:\n  default: info\n"),
                edit("notes.yaml", None, "a: 1\n"),
                edit("blueprints/automation/x.yaml", None, blueprint),
            ],
        }
        return await files.handle(msg, lambda: True)

    async def bad(*edits: Json) -> str:
        other = ConfigFiles(hass)
        with pytest.raises(RuleError) as err:
            await other.handle({"op": "check", "files": list(edits)}, lambda: True)
        assert err.value.code == "invalid", err.value.message
        assert SECRET not in err.value.message
        assert str(folder) not in err.value.message
        return err.value.message

    number = "input_number:\n  a:\n    min: !secret pw\n    max: 5\n"
    template = "template:\n  - sensor:\n      - name: a\n        state: '{{ x( }}'\n"
    found, broken, value, gone, logged, jinja = await asyncio.gather(
        good(),
        bad(edit("configuration.yaml", CONFIG, CONFIG + "script: [\n  a: }\n")),
        bad(edit("packages/a.yaml", None, number)),
        bad(edit("configuration.yaml", CONFIG, CONFIG + "script: !include a.yaml\n")),
        bad(edit("packages/a.yaml", None, template)),
        bad(edit("custom_templates/a.jinja", None, "{% macro %}\n")),
    )
    assert found["reload"] == ["automation.reload", "input_boolean.reload"]
    assert found["restart"] == ["logger"]
    assert found["unused"] == ["notes.yaml"]
    assert found["unchecked"] == []
    assert "YAML" in broken
    assert "input_number" in value
    assert "[secret]" in value
    assert "a.yaml" in gone
    assert "template" in logged
    assert "custom_templates/a.jinja, line 1" in jinja
    assert tree(folder) == before
    assert not list((folder / ".storage/hagent_files").glob("check-*"))


async def test_an_old_problem_does_not_stop_a_change(
    files: ConfigFiles, folder: Path
) -> None:
    old = "input_number:\n  a:\n    min: x\n    max: 5\n"
    (folder / "packages/old.yaml").write_text(old)
    result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert result["state"] == "done", result


async def test_the_check_has_a_time_limit(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The limit is over before the program can answer, on each machine.
    monkeypatch.setattr(config_files, "CHECK_SECONDS", 0)
    result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert result["code"] == "check_failed"
    assert (folder / "packages/heat.yaml").read_text() == HEAT


def test_new_problems_ignore_the_line() -> None:
    before = ["bad at line 4", "bad at line 9"]
    after = ["bad at line 5", "bad at line 10", "bad at line 20", "other"]
    assert config_check.new_problems(before, after) == ["bad at line 20", "other"]


def test_secret_values_go_out_of_each_text() -> None:
    values = config_check.Values("/config")
    values.note({"a": ["it's\nlong", 42], "b": True})
    assert values.clean('got "it\'s\\nlong" and 42, not 142 or True') == (
        'got "[secret]" and [secret], not 142 or True'
    )


async def test_one_write_at_a_time(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, active, most = asyncio.Event(), 0, 0

    async def wait(_self: ConfigFiles, _work: Path) -> Json:
        nonlocal active, most
        active += 1
        most = max(most, active)
        await gate.wait()
        active -= 1
        found: Json = {"loaded": [], "changed": {}, "unchecked": [], "problems": []}
        return {**found, "fatal": None, "known": True}

    monkeypatch.setattr(ConfigFiles, "_run_check", wait)
    one = asyncio.create_task(
        write(files, edit("a.yaml", None, "a: 1\n"), ident="a" * 8)
    )
    two = asyncio.create_task(
        write(files, edit("b.yaml", None, "b: 1\n"), ident="b" * 8)
    )
    async with asyncio.timeout(60):
        while active == 0:  # noqa: ASYNC110 - a plain number
            await asyncio.sleep(0.01)
    for ident in ("a" * 8, "b" * 8):
        status = {"op": "status", "operation": ident}
        assert (await files.handle(status, lambda: True))["state"] == "running"
    gate.set()
    results = await asyncio.gather(one, two)
    assert most == 1
    # The second one starts after the first one, so it sees its files.
    assert [r["state"] for r in results] == ["done", "done"]
