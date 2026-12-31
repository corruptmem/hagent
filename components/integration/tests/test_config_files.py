"""The config files of HA (TASK-300)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping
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
JOURNAL = ".storage/hagent_files/journal.json"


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


def answer(**fields: Any) -> Json:
    """The result of a check with no problem."""
    lists = ("loaded", "unchecked", "problems", "back", "missed")
    found: Json = {name: [] for name in lists}
    return {**found, "changed": {}, "fatal": None, "known": True, **fields}


@pytest.fixture
def no_check(monkeypatch: pytest.MonkeyPatch) -> list[Json]:
    """The check of HA finds nothing. The tests of the disk need no process."""
    calls: list[Json] = []

    async def passed(_self: ConfigFiles, work: Path, env: Mapping[str, str]) -> Json:
        request = json.loads((work / "request.json").read_text())
        calls.append({**request, "env": dict(env)})
        return answer()

    monkeypatch.setattr(ConfigFiles, "_run_check", passed)
    return calls


def edit(path: str, old: str | None, new: str | None) -> Json:
    base = None if old is None else digest(old)
    return {"path": path, "base": base, "content": new}


async def write(
    files: ConfigFiles, *edits: Json, ident: str = "operation-1", **fields: Any
) -> Json:
    msg = {"op": "write", "operation": ident, "files": list(edits), **fields}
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
    real = config_files.Folder.bring

    def swap(self: Any, parts: Any, old: Any, new: Any) -> None:
        if not (folder / "packages").is_symlink():
            shutil.move(folder / "packages", folder.parent / "moved")
            (folder / "packages").symlink_to(folder.parent / "moved")
        real(self, parts, old, new)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config_files.Folder, "bring", swap)
        result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    # Nobody knows the content behind the link, so this is not "refused".
    assert (result["state"], result["code"]) == ("cut", "cut")
    assert (folder.parent / "moved/heat.yaml").read_text() == HEAT


async def test_a_folder_that_becomes_a_symlink_before_the_copy(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    """The copy of the check never touches a file outside itself."""
    outside = folder.parent / "outside"
    outside.mkdir()
    for name in ("heat.yaml", "old.yaml"):
        (outside / name).write_text("outside: 1\n")
    (folder / "packages/old.yaml").write_text("a: 1\n")
    real = config_files.Folder.stage

    def swap(self: Any, work: int, edits: Any) -> set[str]:
        shutil.move(folder / "packages", folder.parent / "moved")
        (folder / "packages").symlink_to(outside)
        return real(self, work, edits)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config_files.Folder, "stage", swap)
        result = await write(
            files,
            edit("packages/heat.yaml", HEAT, HEAT2),
            edit("packages/old.yaml", "a: 1\n", None),
            edit("packages/deep/new.yaml", None, "a: 1\n"),
        )
    assert (result["state"], result["code"]) == ("refused", "closed_path")
    assert no_check == []
    assert tree(outside) == {"heat.yaml": "outside: 1\n", "old.yaml": "outside: 1\n"}
    assert tree(folder.parent / "moved") == {"heat.yaml": HEAT, "old.yaml": "a: 1\n"}


async def test_a_folder_that_becomes_a_symlink_during_the_copy(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    """The copy holds the open folder: a later swap changes nothing for it."""
    outside = folder.parent / "outside"
    outside.mkdir()
    (outside / "heat.yaml").write_text("outside: 1\n")
    real = config_files._Copy.fill
    seen: list[Any] = []

    def swap(self: Any, source: Any, target: int, parts: Any) -> None:
        if parts == ("packages",) and not seen:
            seen.append(parts)
            shutil.move(folder / "packages", folder.parent / "moved")
            (folder / "packages").symlink_to(outside)
        real(self, source, target, parts)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config_files._Copy, "fill", swap)
        result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert seen
    assert result["state"] == "refused"
    assert tree(outside) == {"heat.yaml": "outside: 1\n"}
    assert tree(folder.parent / "moved") == {"heat.yaml": HEAT}


async def test_the_copy_has_no_link_on_the_way_to_a_changed_file(
    files: ConfigFiles, folder: Path
) -> None:
    (folder / "packages/deep").mkdir()
    (folder / "packages/deep/a.yaml").write_text("a: 1\n")
    edits = files._edits(
        [
            edit("packages/deep/b.yaml", None, "b: 1\n"),
            edit("scripts.yaml", "{}\n", None),
        ]
    )
    with files._work() as work:
        files.folder.stage(work, edits)
    base = folder / ".storage/hagent_files"
    for side in ("before", "after"):
        assert not (base / side / "packages").is_symlink()
        assert not (base / side / "packages/deep").is_symlink()
        assert (base / side / "packages/heat.yaml").read_text() == HEAT
    assert (base / "after/packages/deep/b.yaml").read_text() == "b: 1\n"
    assert not (base / "before/packages/deep/b.yaml").exists()
    assert (base / "before/scripts.yaml").read_text() == "{}\n"
    assert not (base / "after/scripts.yaml").exists()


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
    async def slow(_self: ConfigFiles, _work: Path, _env: Any) -> Json:
        (folder / "scripts.yaml").write_text("other: {}\n")
        return answer()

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


def four_edits() -> list[Json]:
    return [
        edit("configuration.yaml", CONFIG, CONFIG + "logger:\n"),
        edit("packages/heat.yaml", HEAT, HEAT2),
        edit("packages/new.yaml", None, "a: 1\n"),
        edit("scripts.yaml", "{}\n", None),
    ]


def four_new(before: dict[str, str]) -> dict[str, str]:
    after = {
        **before,
        "configuration.yaml": CONFIG + "logger:\n",
        "packages/heat.yaml": HEAT2,
        "packages/new.yaml": "a: 1\n",
    }
    del after["scripts.yaml"]
    return after


RESULT = {"state": "done", "reload": [], "restart": [], "unused": []}
STATUS = {"op": "status", "operation": "operation-1"}
# One more than the steps of each kind, so that the last one has no error.
STEPS = [
    *(("rename", n) for n in range(1, 7)),
    *(("unlink", n) for n in range(1, 4)),
    *(("fsync", n) for n in range(1, 15)),
]


class Broken:
    """Stops the process or refuses the call at one step."""

    def __init__(self, patch: pytest.MonkeyPatch, call: str, first: int, how: str):
        # The tests need no real sync, and it is slow on a busy disk.
        patch.setattr(os, "fsync", lambda _handle: None)
        self.real: Callable[..., Any] = getattr(os, call)
        patch.setattr(os, call, self)
        self.first = first
        self.how = how
        self.count = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.count += 1
        if self.how == "stop" and self.count >= self.first:
            raise Stop
        if self.how == "after":
            # The disk does the call, and then reports an error.
            found = self.real(*args, **kwargs)
            if self.count == self.first:
                raise OSError(5, "Input/output error")
            return found
        if self.count == self.first or (
            self.how == "always" and self.count > self.first
        ):
            raise OSError(5, "Input/output error")
        return self.real(*args, **kwargs)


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
    first = ConfigFiles(hass)
    edits = first._edits(four_edits())
    step = Broken(monkeypatch, call, number, "stop")
    stopped = False
    try:
        first._commit("operation-1", edits, RESULT)
    except Stop:
        stopped = True
    monkeypatch.undo()
    assert stopped == (step.count >= number)

    second = ConfigFiles(hass)
    await second.recover()
    now = {k: v for k, v in tree(folder).items() if ".hagent-" not in k}
    found = await second.handle(STATUS, lambda: True)
    if found["state"] == "unknown":
        assert stopped
        assert now == before
    else:
        assert found["state"] == "done"
        assert now == four_new(before)
    assert not (folder / JOURNAL).exists()


@pytest.mark.parametrize("how", ["once", "after", "always"])
@pytest.mark.parametrize(("call", "number"), STEPS)
async def test_an_error_at_each_step(  # noqa: PLR0913, PLR0917
    files: ConfigFiles,
    folder: Path,
    no_check: list[Json],
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    number: int,
    how: str,
) -> None:
    """The answer never says more than the disk. An open journal stays, and no other
    write starts. When the disk works again, the next question ends the write."""
    before = tree(folder)
    after = four_new(before)
    edits = files._edits(four_edits())
    step = Broken(monkeypatch, call, number, how)
    try:
        state = files._commit("operation-1", edits, RESULT)["state"]
    except config_files.PendingError:
        state = "pending"
    except OSError:
        # The caller makes the result "refused" of it.
        state = "refused"
        assert not (folder / JOURNAL).exists()
    if step.count >= number and state == "pending":
        assert (folder / JOURNAL).exists()
        # The disk still refuses this step, so no other write can start.
        if how == "always" and call == "fsync":
            with contextlib.suppress(RuleError):
                other = await write(
                    files, edit("b.yaml", None, "b: 1\n"), ident="other-op"
                )
                assert other["state"] == "refused"
            assert not (folder / "b.yaml").exists()
    monkeypatch.undo()
    if state in {"done", "refused"}:
        assert tree(folder) == (after if state == "done" else before)
    found = await files.handle(STATUS, lambda: True)
    if state == "pending":
        assert found["state"] in {"done", "refused"}
        assert tree(folder) == (after if found["state"] == "done" else before)
    elif found["state"] != "unknown":
        assert found["state"] == state
    # A journal whose result is on the disk can stay until the next write.
    other = await write(files, edit("b.yaml", None, "b: 1\n"), ident="other-op2")
    assert other["state"] == "done"
    assert not (folder / JOURNAL).exists()


async def test_a_pending_write_goes_to_its_end(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    """The write call itself says "pending", and so does each question."""
    change = edit("packages/heat.yaml", HEAT, HEAT2)

    def full(_ident: str, _result: Any) -> None:
        raise OSError(28, "No space left on device")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(files, "_keep", full)
        assert (await write(files, change))["state"] == "pending"
        assert (await files.handle(STATUS, lambda: True))["state"] == "pending"
        # The app can send the same write again. It does not start a second time.
        assert (await write(files, change))["state"] == "pending"
        assert (folder / JOURNAL).exists()
    assert (folder / "packages/heat.yaml").read_text() == HEAT2
    assert len(no_check) == 1
    found = await files.handle(STATUS, lambda: True)
    assert found["state"] == "done"
    assert not (folder / JOURNAL).exists()


async def test_a_broken_journal_stops_each_write(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    (folder / ".storage/hagent_files").mkdir()
    (folder / JOURNAL).write_text("{")
    await files.recover()
    with pytest.raises(RuleError, match=r"journal\.json is broken"):
        await write(files, edit("b.yaml", None, "b: 1\n"))
    assert (folder / JOURNAL).read_text() == "{"
    assert not (folder / "b.yaml").exists()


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
        "boot": first.boot,
        "decision": config_files.COMMIT,
        "files": [e.to_json() for e in edits],
        "result": {"state": "done", "restart": []},
    }
    with first._work() as work:
        config_files._save(work, config_files.JOURNAL, journal)
    (folder / "packages/heat.yaml").write_text(HEAT2)
    (folder / "scripts.yaml").write_text("third: {}\n")
    second, told = ConfigFiles(hass), []
    second.on_cut = lambda: told.append(second.cut)
    await second.recover()
    assert (folder / "packages/heat.yaml").read_text() == HEAT
    assert (folder / "scripts.yaml").read_text() == "third: {}\n"
    assert told == [["packages/heat.yaml", "scripts.yaml"]]
    found = await second.handle(STATUS, lambda: True)
    # "refused" would say that each file has its old content.
    assert (found["state"], found["code"]) == ("cut", "cut")
    assert "Another program changed scripts.yaml" in found["message"]


async def test_a_full_disk_puts_the_files_back(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    before = tree(folder)
    real = config_files.Folder.bring

    def full(self: Any, parts: Any, old: Any, new: Any) -> None:
        if parts == ("scripts.yaml",) and new == "a: {}\n":
            raise OSError(28, "No space left on device")
        real(self, parts, old, new)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config_files.Folder, "bring", full)
        result = await write(
            files,
            edit("packages/heat.yaml", HEAT, HEAT2),
            edit("scripts.yaml", "{}\n", "a: {}\n"),
        )
    assert (result["state"], result["code"]) == ("refused", "failed")
    assert tree(folder) == before


# ------------------------------------------------------------- the check


LOADED = ("automation", "homeassistant", "input_boolean", "logger", "template")


def loaded(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """The integrations whose code runs in this HA. The modules of the process of
    the tests depend on the tests before."""
    found = {"all": sorted({*LOADED, *names}), "custom": []}
    monkeypatch.setattr(ConfigFiles, "_loaded", lambda _self: found)


async def refusal(files: ConfigFiles, *edits: Json) -> RuleError:
    with pytest.raises(RuleError) as err:
        await files.handle({"op": "check", "files": list(edits)}, lambda: True)
    return err.value


async def test_the_real_check(
    hass: HomeAssistant,
    files: ConfigFiles,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HA checks the change in a process of its own."""
    loaded(monkeypatch, "input_number")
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


NUMBER = "input_number:\n  heat:\n    min: 1\n    max: 10\n"
BAD_NUMBER = NUMBER.replace("1\n", "wrong\n", 1)
# How the configuration names the folder "rows", and a file of it with a good and
# with a bad content.
ROWS = "- platform: min_max\n  entity_ids: [sensor.a]\n"
BAD_ROWS = "- platform: min_max\n  entity_ids: 7\n"
TAGS = {
    "include_dir_named": ("homeassistant:\n  packages: {}\n", NUMBER, BAD_NUMBER),
    "include_dir_merge_named": (
        "input_number: {}\n",
        "heat:\n  min: 1\n  max: 10\n",
        "cold:\n  min: wrong\n  max: 10\n",
    ),
    "include_dir_list": (
        "sensor: {}\n",
        "platform: min_max\nentity_ids: [sensor.a]\n",
        "platform: min_max\nentity_ids: 7\n",
    ),
    "include_dir_merge_list": ("sensor: {}\n", ROWS, BAD_ROWS),
}


@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("tag", TAGS)
async def test_the_check_reads_each_changed_file_of_a_folder(
    files: ConfigFiles,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tag: str,
    absolute: bool,
) -> None:
    """A new, a changed and a deleted file, for the four tags of a folder."""
    loaded(monkeypatch, "input_number", "min_max", "sensor")
    text, good, bad = TAGS[tag]
    rows = folder / "rows"
    rows.mkdir()
    name = str(rows) if absolute else "rows"
    (folder / "configuration.yaml").write_text(text.replace("{}", f"!{tag} {name}"))
    (rows / "old.yaml").write_text(good)
    (rows / "bad.yaml").write_text(bad)
    # The only bad file goes away, so this is a repair. Its undo has no way back.
    msg = {"op": "check", "files": [edit("rows/bad.yaml", bad, None)]}
    repaired = await files.handle(msg, lambda: True)
    assert repaired["unused"] == []
    assert "an undo would bring this problem back" in repaired["no_undo"]
    (rows / "bad.yaml").unlink()
    new, changed = await asyncio.gather(
        refusal(ConfigFiles(files._hass), edit("rows/new.yaml", None, bad)),
        refusal(ConfigFiles(files._hass), edit("rows/old.yaml", good, bad)),
    )
    assert new.code == changed.code == "invalid", (new.message, changed.message)


async def test_an_absent_include_of_a_new_file(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(monkeypatch)
    text = CONFIG.replace("named packages", f"named {folder}/packages")
    (folder / "configuration.yaml").write_text(text)
    new = edit("packages/new.yaml", None, "input_boolean: !include absent.yaml\n")
    err = await refusal(files, new)
    assert err.code == "invalid"
    assert "absent.yaml" in err.message


@pytest.mark.parametrize("kind", ["folder", "file", "outside", "parent"])
async def test_a_tag_that_goes_around_the_copy(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The check does not see the change there, so it says no."""
    loaded(monkeypatch, "input_number")
    path, target = "packages/new.yaml", "linked"
    old: str | None = None
    if kind == "folder":
        (folder / "linked").symlink_to(folder / "packages")
    elif kind == "file":
        path, old, target = "packages/heat.yaml", HEAT, "rows"
        (folder / "rows").mkdir()
        (folder / "rows/heat.yaml").symlink_to(folder / "packages/heat.yaml")
    elif kind == "outside":
        (folder.parent / "way").symlink_to(folder / "packages")
        (folder / "linked").symlink_to(folder.parent / "way")
    else:
        # The folder above the target of the link, and not ``packages`` itself.
        (folder / "deep/inner").mkdir(parents=True)
        (folder / "deep/packages").mkdir()
        (folder / "short").symlink_to(folder / "deep/inner")
        path, target = "deep/packages/new.yaml", "short/../packages"
    text = f"homeassistant:\n  packages: !include_dir_named {target}\n"
    (folder / "configuration.yaml").write_text(text)
    err = await refusal(files, edit(path, old, BAD_NUMBER))
    assert err.code == "invalid"
    assert "cannot check this change" in err.message
    assert str(folder) not in err.message


async def test_a_folder_next_to_the_config_folder(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative path that leaves the folder means the same as in HA."""
    loaded(monkeypatch)
    (folder.parent / "shared").mkdir()
    (folder.parent / "shared/x.yaml").write_text("input_boolean: 7\n")
    text = CONFIG.replace("named packages", "named ../shared")
    (folder / "configuration.yaml").write_text(text)
    msg = {"op": "check", "files": [edit("notes.yaml", None, "a: 1\n")]}
    # The old problem of the other folder does not count.
    assert (await files.handle(msg, lambda: True))["unused"] == ["notes.yaml"]
    (folder.parent / "shared/x.yaml").write_text("input_boolean: !include y.yaml\n")
    err = await refusal(files, edit("notes.yaml", None, "a: 1\n"))
    assert "y.yaml" in err.message


def custom(folder: Path, name: str) -> Path:
    """A custom integration that leaves a mark when Python imports it."""
    found = folder / "custom_components" / name
    found.mkdir()
    manifest = {
        "domain": name,
        "name": "Example",
        "version": "1.0.0",
        "requirements": [],
        "dependencies": [],
        "codeowners": [],
        "documentation": "https://example.org",
    }
    (found / "manifest.json").write_text(json.dumps(manifest))
    (found / "__init__.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('mark').touch()\n"
        "import voluptuous as vol\n"
        f"CONFIG_SCHEMA = vol.Schema({{'{name}': {{'n': int}}}}, extra=1)\n"
    )
    (found / "sensor.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('mark').touch()\n"
    )
    return found / "mark"


async def test_no_new_code_before_the_approval(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check of a proposal imports only what HA runs already, and it names the
    rest. The write checks everything."""
    loaded(monkeypatch, "sensor")
    mark, other = custom(folder, "exampletest"), custom(folder, "examplesensor")
    trigger = "- triggers: [{trigger: exampletrigger.on}]\n  actions: []\n"
    third = custom(folder, "exampletrigger")
    text = "exampletest:\n  n: wrong\nsensor:\n  - platform: examplesensor\n"
    text += "automation:\n" + "".join(f"  {t}\n" for t in trigger.splitlines())
    files_of = [edit("packages/new.yaml", None, text)]
    found = await files.handle({"op": "check", "files": files_of}, lambda: True)
    assert found["unchecked"] == ["examplesensor", "exampletest", "exampletrigger"]
    assert not mark.exists()
    assert not other.exists()
    assert not third.exists()
    result = await write(files, *files_of)
    assert mark.exists()
    assert (result["state"], result["code"]) == ("refused", "invalid")
    assert "exampletest" in result["message"]
    assert not (folder / "packages/new.yaml").exists()


async def test_a_custom_integration_with_the_name_of_one_of_ha(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HA runs its own ``logger``. The one in the folder is new code."""
    loaded(monkeypatch)
    mark = custom(folder, "logger")
    new = edit("packages/new.yaml", None, "logger:\n  n: 1\n")
    found = await files.handle({"op": "check", "files": [new]}, lambda: True)
    assert found["unchecked"] == ["logger"]
    assert not mark.exists()


def test_the_loaded_integrations(hass: HomeAssistant, files: ConfigFiles) -> None:
    hass.config.components.add("sensor.exampleplatform")
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "custom_components.examplecode.sensor", sys)
        patch.setitem(sys.modules, "homeassistant.components.examplecore", sys)
        found = files._loaded()
    assert {"sensor", "exampleplatform", "examplecore"} <= set(found["all"])
    assert "examplecode" in found["custom"]
    assert "exampleplatform" not in found["custom"]


async def test_the_process_gets_no_token(
    files: ConfigFiles,
    folder: Path,
    no_check: list[Json],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It gets a few variables, and the ones that the configuration names."""
    for name in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN", "OTHER_KEY", "HEAT_NAME"):
        monkeypatch.setenv(name, SECRET)
    (folder / "packages/env.yaml").write_text("a: !env_var HEAT_NAME x\n")
    await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    env = no_check[0]["env"]
    assert set(env) <= {
        *config_files.CHECK_ENV,
        "HEAT_NAME",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONHASHSEED",
    }
    assert env["HEAT_NAME"] == SECRET
    # A token never goes to the process. Then there is no check, and no change.
    (folder / "packages/env.yaml").write_text("a: !env_var SUPERVISOR_TOKEN\n")
    result = await write(files, edit("notes.yaml", None, "a: 1\n"), ident="operation-2")
    assert result["code"] == "invalid"
    assert "SUPERVISOR_TOKEN" in result["message"]
    assert SECRET not in result["message"]


async def test_the_check_has_a_memory_limit(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(monkeypatch)
    monkeypatch.setattr(config_files, "CHECK_MEMORY", 48 * 1024 * 1024)
    result = await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert (result["state"], result["code"]) == ("refused", "check_failed")
    assert "48 MiB" in result["message"]


# ------------------------------------------------------- the way back


async def test_a_change_with_an_undo_that_the_rules_refuse(
    files: ConfigFiles, folder: Path, no_check: list[Json]
) -> None:
    """The agent hears it at the proposal, and nothing changes."""
    big = "#" + "x" * 360_000
    tag = "example: !env_var EXAMPLE default\n"
    for name in ("a.yaml", "b.yaml", "c.yaml"):
        (folder / name).write_text(big)
    (folder / "notes.yaml").write_text(tag)
    before = tree(folder)
    many = [edit(name, big, None) for name in ("a.yaml", "b.yaml", "c.yaml")]
    cases = [
        (many, "too_large"),
        ([edit("notes.yaml", tag, None)], "closed_include"),
        ([edit("notes.yaml", tag, "example: 1\n")], "closed_include"),
    ]
    for count, (edits, code) in enumerate(cases):
        err = await refusal(files, *edits)
        assert err.code == code
        assert "undo" in err.message
        result = await write(files, *edits, ident=f"operation-{count}")
        assert (result["state"], result["code"]) == ("refused", code)
    assert tree(folder) == before
    # The tag can stay in the file.
    await files.handle(
        {"op": "check", "files": [edit("notes.yaml", tag, tag + "b: 1\n")]},
        lambda: True,
    )


async def test_a_repair_has_no_undo(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proposal says it with the reason, and the approval names it. Else the
    write asks again."""
    loaded(monkeypatch, "input_number")
    broken = "input_boolean: [\n"
    (folder / "packages/broken.yaml").write_text(broken)
    repair = edit("packages/broken.yaml", broken, None)
    found = await files.handle({"op": "check", "files": [repair]}, lambda: True)
    assert "packages/broken.yaml" in found["no_undo"]
    asked = await write(files, repair)
    assert (asked["state"], asked["code"]) == ("refused", "undo_changed")
    assert (folder / "packages/broken.yaml").exists()
    done = await write(files, repair, ident="operation-2", no_undo=asked["no_undo"])
    assert done["state"] == "done", done
    assert done["no_undo"] == found["no_undo"]
    # The other way too: the approval names a reason that is not there any more.
    change = edit("packages/heat.yaml", HEAT, HEAT2)
    asked = await write(files, change, ident="operation-3", no_undo="an old reason")
    assert (asked["code"], asked["no_undo"]) == ("undo_changed", None)
    # An undo passes the same check, and it needs no undo of its own.
    back = edit("packages/broken.yaml", None, broken)
    result = await write(files, back, ident="operation-4", undo=True)
    assert (result["state"], result["code"]) == ("refused", "invalid")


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

    async def wait(_self: ConfigFiles, _work: Path, _env: Any) -> Json:
        nonlocal active, most
        active += 1
        most = max(most, active)
        await gate.wait()
        active -= 1
        return answer()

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
