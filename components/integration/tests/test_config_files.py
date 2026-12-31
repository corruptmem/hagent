"""The config files of HA (TASK-300)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from functools import partial
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from custom_components.hagent import config_check, config_files, config_rules
from custom_components.hagent.config_files import ConfigFiles
from custom_components.hagent.config_rules import RuleError, digest
from homeassistant import loader
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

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
    yield make_folder(hass, tmp_path / "config")


def make_folder(hass: HomeAssistant, root: Path) -> Path:
    """A config folder with some files that no agent may see."""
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
    (root / "scripts.yaml").chmod(0o600)
    hass.config.config_dir = str(root)
    return root


@pytest.fixture
def files(hass: HomeAssistant, folder: Path) -> ConfigFiles:
    return ConfigFiles(hass)


def answer(**fields: Any) -> Json:
    """The result of a check with no problem."""
    lists = ("asked", "loaded", "unchecked", "problems", "back", "missed")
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
    """Each file outside the folder of hagent. ``scripts.yaml`` stays private."""
    scripts = root / "scripts.yaml"
    assert not scripts.exists() or scripts.stat().st_mode & 0o777 == 0o600
    return {
        str(p.relative_to(root)): p.read_text()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "hagent_files" not in p.parts
    }


# ------------------------------------------------------------ the folder


def test_the_rules() -> None:
    """The app runs the same cases."""
    for case in RULES["paths"]:
        for write_it in (False, True):
            code = None
            try:
                config_rules.parse_path(case["path"], write=write_it)
            except RuleError as err:
                code = err.code
            assert code == case["write" if write_it else "read"], case
    for case in RULES["contents"]:
        parts = config_rules.parse_path(case["path"])
        try:
            found = config_rules.check_content(parts, case["new"], case["old"])
        except RuleError as err:
            assert err.code == case["code"], case
        else:
            assert case["code"] is None, case
            assert sorted("/".join(t) for t in found) == case["targets"]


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
    # An include does not reach a closed file over a symlink.
    (folder / "packages/link.yaml").symlink_to(folder / "secrets.yaml")
    new = CONFIG + "script: !include packages/link.yaml\n"
    result = await write(
        files, edit("configuration.yaml", CONFIG, new), ident="operation-9"
    )
    assert result["code"] == "closed_include"


@pytest.mark.parametrize("moment", ["before the copy", "in the copy", "at the write"])
async def test_a_folder_that_becomes_a_symlink(
    files: ConfigFiles,
    folder: Path,
    no_check: list[Json],
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    """hagent changes and deletes nothing behind the link."""
    outside, moved = folder.parent / "outside", folder.parent / "moved"
    outside.mkdir()
    for name in ("heat.yaml", "old.yaml"):
        (outside / name).write_text("outside: 1\n")
    (folder / "packages/old.yaml").write_text("a: 1\n")
    owner, name = {
        "before the copy": (config_files.Folder, "stage"),
        "in the copy": (config_files._Copy, "_folder"),
        "at the write": (config_files.Folder, "bring"),
    }[moment]
    real = getattr(owner, name)

    def swap(*args: Any, **kwargs: Any) -> Any:
        if not moved.exists():
            shutil.move(folder / "packages", moved)
            (folder / "packages").symlink_to(outside)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, swap)
    result = await write(
        files,
        edit("packages/heat.yaml", HEAT, HEAT2),
        edit("packages/old.yaml", "a: 1\n", None),
        edit("packages/deep/new.yaml", None, "a: 1\n"),
    )
    assert moved.exists()
    assert result["state"] == ("cut" if moment == "at the write" else "refused")
    assert set(tree(outside).values()) == {"outside: 1\n"}
    assert tree(moved) == {"heat.yaml": HEAT, "old.yaml": "a: 1\n"}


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


async def test_a_write_that_must_not_happen(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another content, a change during the check, and the option that goes off."""

    async def slow(_self: ConfigFiles, _work: Path, _env: Any) -> Json:
        (folder / "notes.yaml").write_text(uuid.uuid4().hex)
        return answer()

    async def fast(_self: ConfigFiles, _work: Path, _env: Any) -> Json:
        return answer()

    heat = edit("packages/heat.yaml", HEAT, HEAT2)
    stale = edit("scripts.yaml", "other\n", "b: 1\n")
    for check, edits, allowed, code in (
        (fast, [heat, stale], True, "changed"),
        (slow, [heat], True, "busy"),
        (fast, [heat], False, "option_off"),
    ):
        monkeypatch.setattr(ConfigFiles, "_run_check", check)
        msg = {"op": "write", "operation": f"operation-{code}", "files": edits}
        result = await files.handle(msg, partial(bool, allowed))
        assert (result["state"], result["code"]) == ("refused", code)
        assert (folder / "packages/heat.yaml").read_text() == HEAT


async def test_a_bad_change(files: ConfigFiles, folder: Path) -> None:
    """Also a change whose undo the rules would refuse: the proposal says so."""
    big, tag = "#" + "x" * 360_000, "example: !env_var EXAMPLE default\n"
    for name in ("1.yaml", "2.yaml", "3.yaml"):
        (folder / name).write_text(big)
    (folder / "notes.yaml").write_text(tag)
    before = tree(folder)
    cases: list[tuple[list[Any], str]] = [
        ([], "too_large"),
        ([edit(f"p{i}.yaml", None, "a: 1\n") for i in range(21)], "too_large"),
        ([edit("a.yaml", None, "#" * (512 * 1024 + 1))], "too_large"),
        ([edit(f"p{i}.yaml", None, "#" * 400_000) for i in range(3)], "too_large"),
        ([edit("a.yaml", None, "a: 1"), edit("A.yaml", None, "b: 1")], "bad_message"),
        ([{"path": "a.yaml", "base": 1, "content": "a"}], "bad_message"),
        ([edit("secrets.yaml", f"pw: {SECRET}\n", "pw: x\n")], "closed_path"),
        ([edit(f"{i}.yaml", big, None) for i in (1, 2, 3)], "too_large"),
        ([edit("notes.yaml", tag, "example: 1\n")], "closed_include"),
    ]
    for edits, code in cases:
        with pytest.raises(RuleError) as err:
            await files.handle({"op": "check", "files": edits}, lambda: True)
        assert err.value.code == code
        result = await write(files, *edits, ident=uuid.uuid4().hex)
        assert (result["state"], result["code"]) == ("refused", code)
    assert tree(folder) == before


async def test_a_repair_has_no_undo(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The approval names the reason. When the check finds another one, nothing is
    written, and a person decides again."""
    back = ["Invalid config at line 3"]

    async def check(_self: ConfigFiles, _work: Path, _env: Any) -> Json:
        return answer(back=back)

    monkeypatch.setattr(ConfigFiles, "_run_check", check)
    repair = edit("packages/heat.yaml", HEAT, HEAT2)
    found = await files.handle({"op": "check", "files": [repair]}, lambda: True)
    assert "line 3" in found["no_undo"]
    asked = await write(files, repair)
    assert (asked["code"], asked["no_undo"]) == ("undo_changed", found["no_undo"])
    assert (folder / "packages/heat.yaml").read_text() == HEAT
    reason = {"no_undo": found["no_undo"]}
    assert (await write(files, repair, ident="operation-2", **reason))[
        "state"
    ] == "done"


async def test_a_file_that_comes_back_stays_private(
    files: ConfigFiles,
    folder: Path,
    no_check: list[Json],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An undo gives a deleted file its mode and its owner back. When it cannot, no
    other group gets a right."""
    path = folder / "scripts.yaml"

    def refuse(*_args: Any) -> None:
        raise PermissionError

    async def delete_and_undo(number: int) -> int:
        await write(files, edit("scripts.yaml", "{}\n", None), ident=f"delete-{number}")
        assert not path.exists()
        back = edit("scripts.yaml", None, "{}\n")
        done = await write(files, back, ident=f"put-back-{number}", undo=True)
        assert done["state"] == "done"
        assert "owners" not in done
        return path.stat().st_mode & 0o777

    path.chmod(0o640)
    assert await delete_and_undo(1) == 0o640
    monkeypatch.setattr(os, "fchown", refuse)
    owner = os.getgid()
    for number, mode, after in ((2, 0o640, 0o600), (3, 0o644, 0o644)):
        path.chmod(mode)
        with pytest.MonkeyPatch.context() as patch:
            real = config_files.Folder.look

            def look(*args: Any, real: Any = real) -> Any:
                found = real(*args)
                return found and (found[0], (*found[1][:2], owner + 1))

            patch.setattr(config_files.Folder, "look", look)
            assert await delete_and_undo(number) == after


# --------------------------------------------------- a stop in the middle


class Stop(BaseException):
    """The process ends here: no clean-up of the code runs after it."""


@pytest.fixture
def no_sync() -> Iterator[None]:
    """These tests need no real sync, and it is slow on a busy disk."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", lambda _handle: None)
        yield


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
CALLS = ("rename", "unlink", "fsync")


class Broken:
    """Stops the process or refuses the call at one step."""

    def __init__(self, patch: pytest.MonkeyPatch, call: str, first: int, how: str):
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


async def every_step(
    hass: HomeAssistant, base: Path, run: Callable[[Path, int], Awaitable[Broken]]
) -> None:
    """Run ``run`` with a fault at the first step, then at the second one, until a
    run has fewer steps than that."""
    for number in range(1, 100):
        step = await run(make_folder(hass, base / f"step{number}"), number)
        if step.count < number:
            assert number > 2
            return
    pytest.fail("the write has too many steps")


async def test_a_stop_at_each_step(
    hass: HomeAssistant, tmp_path: Path, no_sync: None, no_check: list[Json]
) -> None:
    """After the next start, all files are new or all files are old."""
    call = ""

    async def run(folder: Path, number: int) -> Broken:
        before = tree(folder)
        first = ConfigFiles(hass)
        edits = first._edits(four_edits())
        stopped = False
        with pytest.MonkeyPatch.context() as patch:
            step = Broken(patch, call, number, "stop")
            try:
                first._commit("operation-1", edits, RESULT)
            except Stop:
                stopped = True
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
        return step

    for call in CALLS:
        await every_step(hass, tmp_path / call, run)


async def test_an_error_at_each_step(
    hass: HomeAssistant, tmp_path: Path, no_sync: None, no_check: list[Json]
) -> None:
    """The answer never says more than the disk. An open journal stays, and no other
    write starts. When the disk works again, the next question ends the write."""
    call = how = ""

    async def run(folder: Path, number: int) -> Broken:
        files = ConfigFiles(hass)
        before = tree(folder)
        after = four_new(before)
        edits = files._edits(four_edits())
        with pytest.MonkeyPatch.context() as patch:
            step = Broken(patch, call, number, how)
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
        return step

    for call in CALLS:
        for how in ("once", "after", "always"):
            await every_step(hass, tmp_path / call / how, run)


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
        "files": [e.to_journal() for e in edits],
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
    # Nobody knows what a broken journal said. So it stays, and no write starts.
    (folder / JOURNAL).write_text("{")
    with pytest.raises(RuleError, match=r"journal\.json is broken"):
        await write(second, edit("b.yaml", None, "b: 1\n"), ident="operation-2")
    assert not (folder / "b.yaml").exists()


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


# ------------------------------------------------------------- the check


def read_copy(
    root: Path, text: str, *edits: config_files.Edit
) -> tuple[Any, Any, set[str]]:
    """What the check loads for the changed folder, what HA loads after the write, and
    the tags that the check cannot follow."""
    (root / "configuration.yaml").write_text(text)
    work = root.parent / f"work-{uuid.uuid4().hex}"
    work.mkdir()
    folder, handle = config_files.Folder(str(root)), os.open(work, os.O_RDONLY)
    folder.stage(handle, edits)
    os.close(handle)
    check: Any = config_check
    yaml, read = check.yaml_loader, check.load_yaml_config_file
    with pytest.MonkeyPatch.context() as patch:
        # ``install`` changes the loader of the process. The context puts it back.
        for name in ("load_yaml", "_find_files"):
            patch.setattr(yaml, name, getattr(yaml, name))
        old = check.ha_loader.load_annotated_yaml
        patch.setattr(check.ha_loader, "load_annotated_yaml", old)
        for kind in (yaml.FastSafeLoader, yaml.PythonSafeLoader):
            patch.setattr(kind, "yaml_constructors", dict(kind.yaml_constructors))
        values = config_check.Values(str(root), [e.path for e in edits])
        values.install()
        values.folder = str(work / "after")
        copy = read(str(work / "after/configuration.yaml"))
    for e in edits:
        folder.bring(e)
    return copy, read(str(root / "configuration.yaml")), values.missed


def test_the_check_reads_the_changed_files(tmp_path: Path) -> None:
    """A new, a changed and a deleted file, for each tag of a folder."""
    kinds = ("list", "named", "merge_list", "merge_named")
    for count, (kind, start) in enumerate(product(kinds, ("", "{root}/", "../step"))):
        root = tmp_path / f"config{count}"
        (root / "rows/deep").mkdir(parents=True)
        row = "- a: {}\n" if kind == "merge_list" else "a{0}: {0}\n"
        olds = {n: row.format(i) for i, n in enumerate(("one", "two", "three"))}
        for name, text in olds.items():
            (root / f"rows/{name}.yaml").write_text(text)
        place = start.format(root=root).replace("../step", f"../{root.name}/")
        copy, real, missed = read_copy(
            root,
            f"x: !include_dir_{kind} {place}rows\n",
            config_files.Edit(("rows", "one.yaml"), olds["one"], row.format(7)),
            config_files.Edit(("rows", "two.yaml"), olds["two"], None),
            config_files.Edit(("rows", "deep", "new.yaml"), None, row.format(8)),
        )
        assert missed == set()
        assert copy == real
        assert "7" in str(copy)
        assert "8" in str(copy)
    # HA cannot go through a folder that is not there, also when ".." comes next.
    text = "x: !include {}/../rows/one.yaml\n"
    read_copy(root, text.format("rows"))
    with pytest.raises(HomeAssistantError, match="gone"):
        read_copy(root, text.format("gone"))


@pytest.mark.parametrize("kind", ["folder", "file", "parent"])
def test_a_tag_that_goes_around_the_copy(tmp_path: Path, kind: str) -> None:
    """The check does not see the change there, and it says so."""
    root = tmp_path / "config"
    for name in ("rows", "links", "deep/inner", "deep/rows"):
        (root / name).mkdir(parents=True)
    for name in ("rows/a.yaml", "deep/rows/a.yaml"):
        (root / name).write_text("a: 1\n")
    (root / "folder").symlink_to(root / "rows")
    (root / "links/a.yaml").symlink_to(root / "rows/a.yaml")
    (root / "inner").symlink_to(root / "deep/inner")
    path, place = {
        "folder": ("rows", "folder"),
        "file": ("rows", "links"),
        "parent": ("deep/rows", "inner/../rows"),
    }[kind]
    text = f"x: !include_dir_list {place}\n"
    change = config_files.Edit((*path.split("/"), "a.yaml"), "a: 1\n", "a: 2\n")
    _, _, missed = read_copy(root, text, change)
    assert missed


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


async def test_the_real_check(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HA checks a change in a process of its own. Before the approval, it runs no code
    that HA does not run already."""
    found = {"all": ["homeassistant", "input_boolean", "input_number"], "custom": []}
    monkeypatch.setattr(ConfigFiles, "_loaded", lambda _self: found)
    # HA gives the tag this value, and not the default. The check must do the same. A
    # variable in a comment or in a file that HA does not load is of no interest.
    monkeypatch.setenv("EXAMPLE_MIN", SECRET)
    monkeypatch.setenv("SUPERVISOR_TOKEN", SECRET)
    tag = '!env_var " EXAMPLE_MIN 1"'
    number = f"input_number:\n  a:\n    name: {tag}\n    min: 1\n    max: 5\n"
    (folder / "packages/a.yaml").write_text(number)
    (folder / "old.yaml").write_text("a: !env_var SUPERVISOR_TOKEN\n")
    before, mark = tree(folder), custom(folder, "exampletest")
    new = number.replace("min: 1", f"min: {tag}")
    bad = {"op": "check", "files": [edit("packages/a.yaml", number, new)]}
    with pytest.raises(RuleError) as err:
        await files.handle(bad, lambda: True)
    assert err.value.code == "invalid"
    assert "input_number" in err.value.message
    assert "[secret]" in err.value.message
    assert SECRET not in err.value.message
    assert str(folder) not in err.value.message
    edits = [
        edit("packages/heat.yaml", HEAT, HEAT2),
        edit("packages/new.yaml", None, "exampletest:\n  n: wrong\n"),
        edit("notes.yaml", None, "a: 1\n"),
    ]
    good = await files.handle({"op": "check", "files": edits}, lambda: True)
    assert good["unused"] == ["notes.yaml"]
    assert good["unchecked"] == ["exampletest"]
    assert good["no_undo"] is None
    assert not mark.exists()
    # After the approval, the check loads each integration.
    result = await write(files, *edits)
    assert mark.exists()
    assert (result["state"], result["code"]) == ("refused", "invalid")
    assert "exampletest" in result["message"]
    assert {k: v for k, v in tree(folder).items() if "exampletest" not in k} == before
    assert not list((folder / ".storage/hagent_files").glob("check-*"))


def test_the_code_that_ha_runs(
    files: ConfigFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only what is set up. A dialog of HA imports a module of an integration that a
    person did not add yet. A custom integration can have the name of one of HA."""
    hass = files._hass
    hass.config.components.update({"sensor.exampleplatform", "examplecustom"})
    monkeypatch.setitem(sys.modules, "custom_components.exampledialog", sys)
    for name in ("exampleplatform", "examplecustom", "exampledialog"):
        one = object.__new__(loader.Integration)
        package = (
            "homeassistant.components" if "platform" in name else "custom_components"
        )
        one.pkg_path = f"{package}.{name}"
        hass.data[loader.DATA_INTEGRATIONS][name] = one
    guard = config_check.Guard(files._loaded())
    for domain, built_in, closed in (
        ("exampleplatform", True, False),
        ("exampleplatform", False, True),
        ("examplecustom", False, False),
        ("exampledialog", False, True),
        ("exampleother", True, True),
    ):
        asked: Any = SimpleNamespace(domain=domain, is_built_in=built_in)
        assert guard.closed(asked) is closed, domain


async def test_the_process_gets_no_token(
    files: ConfigFiles, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It gets a few variables, and the ones that the tags of the configuration use."""
    for name in ("SUPERVISOR_TOKEN", "OTHER_KEY", "HEAT_NAME"):
        monkeypatch.setenv(name, SECRET)
    wanted, seen = ["HEAT_NAME", "NOT_THERE"], []

    async def check(_self: ConfigFiles, work: Path, env: Mapping[str, str]) -> Json:
        known = json.loads((work / "request.json").read_text())["known"]
        seen.append([k for k, v in env.items() if v == SECRET])
        return answer() if known == wanted else {"asked": wanted}

    monkeypatch.setattr(ConfigFiles, "_run_check", check)
    await write(files, edit("packages/heat.yaml", HEAT, HEAT2))
    assert seen == [[], ["HEAT_NAME"]]
    # A token never goes to the process. Then there is no check, and no change.
    wanted = ["SUPERVISOR_TOKEN"]
    result = await write(files, edit("notes.yaml", None, "a: 1\n"), ident="operation-2")
    assert result["code"] == "invalid"
    assert SECRET not in result["message"]
    assert seen[2:] == [[]]


def test_the_texts_of_the_problems() -> None:
    """Only a new problem counts, and no text shows a secret value."""
    before = ["bad at line 4", "bad at line 9"]
    after = ["bad at line 5", "bad at line 10", "bad at line 20", "other"]
    assert config_check.new_problems(before, after) == ["bad at line 20", "other"]
    values = config_check.Values("/config")
    values.note({"a": ["it's\nlong", 42], "b": True})
    assert values.clean('got "it\'s\\nlong" and 42, not 142 or True') == (
        'got "[secret]" and [secret], not 142 or True'
    )
