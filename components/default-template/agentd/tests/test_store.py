"""The sessions and the inboxes of the agent on the disk."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelRequest, UserPromptPart

from agent_cli import store as stores
from agent_cli.delivery import DELIVERED, READY, Deliveries, Delivery
from agent_cli.history import NO_HISTORY, EndedItems, History
from agent_cli.store import (
    Fork,
    Session,
    Store,
    StoreError,
    TurnFolder,
    safe_name,
    turn_folders,
)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state")


def _said(*texts: str) -> list[ModelMessage]:
    return [ModelRequest(parts=[UserPromptPart(t)]) for t in texts]


def _texts(history: History) -> list[str]:
    return [str(m.parts[0].content) for m in history.load()]  # type: ignore[union-attr]


def _turn(session: Session, text: str, output: bytes = b"") -> TurnFolder:
    """One finished turn. The history then has the prompts of all turns."""
    turn = session.begin({"text": text})
    turn.write({"type": "turn_started"})
    if output:
        turn.keep_output("shell.txt", output)
    session.history.save([*session.history.load(), *_said(text)])
    turn.close("finished", session.history.path)
    session.save()
    return turn


def _state(turn: Path | None) -> str:
    assert turn is not None
    return str(json.loads((turn / "end.json").read_text())["state"])


def _age(path: Path, days: float) -> None:
    then = time.time() - days * 86400
    os.utime(path, (then, then))


# ----------------------------------------------------------------------- names


@pytest.mark.parametrize(
    "name", ["", "..", ".new-1", "a/b", "/etc", "A", "ä", "-x", "x" * 65, "a\n", "a b"]
)
def test_a_name_from_outside_never_leaves_its_folder(store: Store, name: str) -> None:
    for use in (store.new, store.existing, store.session, store.inbox):
        with pytest.raises(StoreError, match="is no name of a"):
            use(name)
    with pytest.raises(StoreError, match="is no name of a"):
        store.new("fork", Fork(name))
    assert list(store.sessions.glob("*")) == []


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("plan.pdf", "plan.pdf"),
        ("../../etc/passwd", "passwd"),
        ("..\\..\\boot.ini", "boot.ini"),
        (".bashrc", "bashrc"),
        ("..", "file"),
        ("", "file"),
        ("-rf", "rf"),
        ("a\x00b\n;$(id).txt", "a_b_id_.txt"),
        ("grüße.txt", "grüße.txt"),
    ],
)
def test_a_file_name_from_outside_is_safe(name: str, safe: str) -> None:
    assert safe_name(name) == safe


def test_a_long_file_name_keeps_its_ending() -> None:
    name = safe_name("ü" * 300 + ".pdf")
    assert name.endswith(".pdf")
    assert len(name.encode()) <= 100


# -------------------------------------------------------------------- sessions


def test_new_continue_and_session(store: Store) -> None:
    with pytest.raises(StoreError, match="there is no session work"):
        store.existing("work")
    first = store.new("work")
    first.history.save(_said("one"))
    first.close()
    with pytest.raises(StoreError, match="the session work exists"):
        store.new("work")
    again = store.existing("work")
    assert _texts(again.history) == ["one"]
    again.close()
    store.session("work").close()
    store.session("other").close()
    made = store.new()
    assert (store.sessions / made.name).is_dir()
    assert {p.name for p in store.sessions.iterdir()} == {"work", "other", made.name}


def test_only_root_can_open_the_store(store: Store) -> None:
    store.inbox("default")
    session = store.new("work")
    turn = _turn(session, "one", b"x")
    turn.keep_text("prompt.txt", "long")
    for path in [store.sessions, store.inboxes, *store.sessions.rglob("*")]:
        assert path.stat().st_mode & 0o077 == 0, path
    # A change by hand does not stay.
    session.close()
    store.sessions.chmod(0o755)
    store.existing("work")
    assert store.sessions.stat().st_mode & 0o777 == 0o700


def test_one_process_uses_a_session_and_an_inbox(store: Store) -> None:
    session, inbox = store.new("work"), store.inbox("jobs")
    text = f"the session work is in use by the process {os.getpid()}"
    with pytest.raises(StoreError, match=text):
        store.existing("work")
    with pytest.raises(StoreError, match="the inbox jobs is in use"):
        store.inbox("jobs")
    store.inbox("other").close()
    session.close()
    inbox.close()
    store.existing("work").close()
    store.inbox("jobs").close()


def test_a_crash_leaves_the_lock_free_and_a_cut_turn(store: Store) -> None:
    code = f"""
import os, time
from pathlib import Path
from agent_cli.store import Store
session = Store(Path({str(store.sessions.parent)!r})).new("work")
turn = session.begin({{"text": "one"}})
turn.write({{"type": "turn_started"}})
turn._steps.write(b'{{"type": "mess')
turn._steps.flush()
# A command of the agent must not keep the lock.
import subprocess
child = subprocess.Popen(["sleep", "30"], start_new_session=True)
print(child.pid, flush=True)
time.sleep(30)
"""
    with subprocess.Popen(  # noqa: S603 - the code of this test
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True
    ) as process:
        assert process.stdout is not None
        child = int(process.stdout.readline())
        with pytest.raises(StoreError, match=f"by the process {process.pid}"):
            store.existing("work")
        process.kill()
    try:
        session = store.existing("work")
    finally:
        os.kill(child, signal.SIGKILL)
    (turn,) = turn_folders(session.folder)
    # The valid steps stay, and the turn never counts as finished.
    lines = [json.loads(x) for x in (turn / "turn.jsonl").read_text().splitlines()]
    assert [x["type"] for x in lines] == ["turn_started", "turn_failed"]
    assert lines[1]["reason"] == "the process ended before the turn"
    assert _state(turn) == "interrupted"
    # The next turn has a number of its own.
    assert session.begin({}).name.startswith("0002-")


def test_an_ephemeral_session_leaves_nothing(store: Store) -> None:
    session = store.ephemeral()
    _turn(session, "one", b"x")
    assert session.folder.is_dir()
    session.close()
    assert list(store.sessions.iterdir()) == []


# ----------------------------------------------------------------------- turns


def test_a_turn_has_its_input_its_steps_and_its_outputs(store: Store) -> None:
    session = store.new("work")
    turn = session.begin({"kind": "message", "data": {"text": "Grüße"}})
    assert turn.path is not None
    assert turn.path.parent.parent == session.folder / "turns"
    assert not (turn.path / "end.json").exists()
    turn.write({"type": "tool_call", "text": "x" * 100_000})
    first = turn.keep_output("../shell", b"one")
    second = turn.keep_output("shell", b"two")
    turn.close("finished")
    assert _state(turn.path) == "finished"
    data = json.loads((turn.path / "input.json").read_text())
    assert data["data"]["text"] == "Grüße"
    (line,) = (turn.path / "turn.jsonl").read_text().splitlines()
    assert len(json.loads(line)["text"]) == 100_000
    assert first is not None
    assert second is not None
    assert (first.read_bytes(), second.read_bytes()) == (b"one", b"two")
    assert {p.name for p in (turn.path / "outputs").iterdir()} == {"1-shell", "2-shell"}


def test_a_large_output_keeps_its_ends(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stores, "MAX_OUTPUT", 10)
    turn = store.new("work").begin({})
    data = b"start" + b"-" * 1000 + b"final"
    log = tmp_path / "log"
    log.write_bytes(data)
    for source in (data, log):
        path = turn.keep_output("out", source)
        assert path is not None
        text = path.read_text()
        assert text.startswith("start\n[... 1000 bytes of the middle")
        assert text.endswith("final")


def test_the_outputs_of_one_turn_have_a_limit(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stores, "MAX_TURN_OUTPUTS", 10)
    turn = store.new("work").begin({})
    assert turn.keep_output("a", b"123456") is not None
    assert turn.keep_output("b", b"123456") is None
    assert turn.keep_output("c", b"1234") is not None


def test_a_full_disk_never_stops_a_turn(
    store: Store, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    session = store.new("work")

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    turn = session.begin({"text": "private"})
    monkeypatch.setattr(stores, "_create", full)
    turn.write({"text": "private"})
    assert turn.keep_output("out", b"private") is None
    assert turn.keep_text("in", "private") is None
    turn.close("finished")
    assert _state(turn.path) == "incomplete"
    monkeypatch.setattr(stores, "_make", full)
    none = session.begin({"text": "private"})
    assert none.path is None
    none.write({"text": "private"})
    assert none.keep_output("out", b"private") is None
    none.close("finished", session.history.path)
    assert "No space left" in caplog.text
    assert "private" not in caplog.text


# ------------------------------------------------------------- the older files


def _older(root: Path) -> None:
    """The files of the program from before the sessions."""
    History(root).save(_said("old talk"), NO_HISTORY)
    (root / "threads").mkdir()
    for end in ("json", "lost", "bad"):
        source = root / f"context.{end}"
        if source.exists():
            source.rename(root / "threads" / f"chat.{end}")
    EndedItems(root).add("inbox-1")
    (root / "ready-answers.json").write_text('{"inbox-2": "Ready."}')
    (root / "brief.json").write_text('{"last": "brief"}')
    (root / "room-reads.json").write_text("{}")


def test_the_older_files_become_main_and_default(store: Store) -> None:
    root = store.sessions.parent
    _older(root)
    # A test start of another session leaves the files of a program that runs.
    store.session("probe").close()
    store.inbox("jobs").close()
    assert (root / "threads" / "chat.json").exists()
    assert (root / "ended-items.json").exists()

    session, inbox = store.session("main"), store.inbox("default")
    assert _texts(session.history) == ["old talk"]
    assert session.history.lost == NO_HISTORY
    assert "inbox-1" in inbox.ended
    ready = Deliveries(root / "deliveries").get("inbox-2")
    assert ready is not None
    assert (ready.text, ready.place, ready.item) == ("Ready.", None, "inbox-2")
    assert (session.folder / "brief.json").read_text() == '{"last": "brief"}'
    assert (session.folder / "room-reads.json").exists()
    assert [p for p in root.rglob("*") if p.is_file() and p.parent == root] == []


def test_a_cut_move_goes_on_at_the_next_start(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = store.sessions.parent
    _older(root)
    real = Path.replace
    moves = 0

    class StopError(BaseException):
        pass

    def cut(self: Path, target: Path) -> Path:
        nonlocal moves
        if "sessions" in str(target) or "inboxes" in str(target):
            moves += 1
            raise StopError
        return real(self, target)

    for step in range(8):
        # One more move works at each start.
        left = step

        def some(self: Path, target: Path) -> Path:
            nonlocal left
            if left == 0:
                return cut(self, target)
            left -= 1
            return real(self, target)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", some)
            for use in (lambda: store.session("main"), lambda: store.inbox("default")):
                with contextlib.suppress(StopError):
                    use().close()
    assert moves > 3
    session, inbox = store.session("main"), store.inbox("default")
    assert _texts(session.history) == ["old talk"]
    assert session.history.lost == NO_HISTORY
    assert "inbox-1" in inbox.ended
    ready = Deliveries(root / "deliveries").get("inbox-2")
    assert ready is not None
    assert (ready.text, ready.place, ready.item) == ("Ready.", None, "inbox-2")


def test_the_newer_file_wins_and_no_file_gets_lost(store: Store) -> None:
    """An older program ran again after the move, and then the new one starts."""
    root = store.sessions.parent
    session = store.session("main")
    session.history.save(_said("new talk"))
    session.close()
    History(root).save(_said("later old talk"))
    (root / "threads").mkdir()
    old = (root / "context.json").rename(root / "threads" / "chat.json")
    _age(session.history.path, 1)
    session = store.session("main")
    assert _texts(session.history) == ["later old talk"]
    (aside,) = session.folder.glob("context.json.*.old")
    assert "new talk" in aside.read_text()
    session.close()

    old.parent.mkdir(exist_ok=True)
    old.write_text("[]")
    _age(old, 2)
    assert _texts(store.session("main").history) == ["later old talk"]
    copies = [p.read_text() for p in session.folder.glob("context.json.*.old")]
    # A second conflict leaves the first copy.
    assert len(copies) == 2
    assert "[]" in copies
    assert any("new talk" in c for c in copies)


# ------------------------------------------------------------------------ fork


def test_a_fork_has_the_talk_up_to_its_turn(store: Store) -> None:
    session = store.new("work")
    turns = [_turn(session, text, b"output") for text in ("one", "two", "three")]
    # The old session is in use, also by a turn that runs.
    session.begin({"text": "four"})
    whole = store.new("whole", Fork("work"))
    assert _texts(whole.history) == ["one", "two", "three"]
    assert whole.facts["forked_from"] == {"session": "work", "turn": turns[2].name}
    assert whole.begin({}).name.startswith("0004-")
    number, _, ident = turns[1].name.partition("-")
    for index, named in enumerate((number, "2", ident, turns[1].name)):
        fork = store.new(f"part-{index}", Fork("work", named))
        assert _texts(fork.history) == ["one", "two"]
        assert [t.name for t in turn_folders(fork.folder)] == [
            t.name for t in turns[:2]
        ]
    with pytest.raises(StoreError, match="no finished turn 9"):
        store.new("bad", Fork("work", "9"))
    with pytest.raises(StoreError, match="there is no session none"):
        store.new("bad", Fork("none"))
    assert not (store.sessions / "bad").exists()
    assert not list(store.sessions.glob(".*"))


def test_a_fork_lives_without_the_old_session(store: Store) -> None:
    session = store.new("work")
    turn = _turn(session, "one", b"output")
    assert turn.path is not None
    output = turn.path / "outputs" / "1-shell.txt"
    session.history.save(_said(f"The result is in {output}."))
    second = session.begin({})
    second.close("finished", session.history.path)
    fork = store.new("fork", Fork("work"))
    session.close()
    shutil.rmtree(session.folder)
    (text,) = _texts(fork.history)
    path = Path(text.removeprefix("The result is in ").removesuffix("."))
    assert path.is_relative_to(fork.folder)
    assert path.read_bytes() == b"output"


def test_a_fork_keeps_the_signed_reasoning(store: Store) -> None:
    session = store.new("work")
    turn = _turn(session, "one")
    old = f"{turn.path}/outputs/1-x"
    parts = [
        {"part_kind": "thinking", "content": old, "signature": "s"},
        {"part_kind": "text", "content": old},
    ]
    session.history.path.write_text(json.dumps([{"parts": parts}]))
    session.begin({}).close("finished", session.history.path)
    fork = store.new("fork", Fork("work"))
    data = json.loads(fork.history.path.read_text())
    assert data[0]["parts"][0]["content"] == old
    assert data[0]["parts"][1]["content"].startswith(f"{fork.folder}/turns/")


def test_a_fork_never_starts_in_a_turn_that_runs(store: Store) -> None:
    """The turn saves its history before its answer arrives."""
    session = store.new("work")
    first = _turn(session, "one")
    session.begin({"text": "two"})
    session.history.save(_said("one", "two"))
    fork = store.new("live", Fork("work"))
    assert _texts(fork.history) == ["one"]
    assert fork.facts["forked_from"]["turn"] == first.name

    # The same after a crash, also with a broken last line.
    session.close()
    session = store.existing("work")
    fork = store.new("cut", Fork("work"))
    assert _texts(fork.history) == ["one"]
    assert [t.name for t in turn_folders(fork.folder)] == [first.name]
    with pytest.raises(StoreError, match="no finished turn 2"):
        store.new("bad", Fork("work", "2"))


def test_a_fork_skips_a_turn_with_no_history(store: Store) -> None:
    """The turn of an invocation has none, and it runs beside the chat."""
    session = store.new("work")
    first = _turn(session, "one")
    session.begin({"text": "invocation"}).close("finished")
    fork = store.new("fork", Fork("work"))
    assert fork.facts["forked_from"]["turn"] == first.name


def test_a_fork_of_a_moved_chat_before_its_first_turn(store: Store) -> None:
    root = store.sessions.parent
    _older(root)
    session = store.session("main")
    fork = store.new("first", Fork("main"))
    assert _texts(fork.history) == ["old talk"]
    session.begin({"text": "one"})
    session.history.save(_said("old talk", "one"))
    assert _texts(store.new("second", Fork("main")).history) == ["old talk"]
    # A fork has a start of its own.
    fork.close()
    assert _texts(store.new("third", Fork("first")).history) == ["old talk"]


def test_a_new_session_has_an_empty_start(store: Store) -> None:
    session = store.new("work")
    assert _texts(store.new("empty", Fork("work")).history) == []
    session.begin({})
    session.history.save(_said("one"))
    with pytest.raises(StoreError, match="no finished turn with a saved history"):
        store.new("fork", Fork("work"))


# -------------------------------------------------------------------- clean-up


def test_an_unused_session_goes_but_never_main(store: Store) -> None:
    for name in ("main", "old", "used", "open"):
        store.session(name).close()
    kept = store.existing("open")
    (store.sessions / ".new-1").mkdir()
    for name in ("main", "old", "open"):
        _age(store.sessions / name / "session.json", 31)
    _age(store.sessions / "used" / "session.json", 29)
    _age(store.sessions / ".new-1", 1)
    ephemeral = store.ephemeral()
    _age(ephemeral.folder, 1)
    store.tidy()
    names = {p.name for p in store.sessions.iterdir()}
    assert names == {"main", "used", "open", ephemeral.name}
    kept.close()


def _files(session: Session, part: str) -> list[str]:
    return [t.name[:4] for t in turn_folders(session.folder) if (t / part).exists()]


def test_outputs_go_before_inputs_and_the_oldest_first(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = store.new("work")
    for number in range(4):
        turn = _turn(session, f"{number}", b"x" * 100_000)
        turn.keep_text("prompt.txt", "y" * 50_000)
        assert turn.path is not None
        _age(turn.path / "input.json", 10 - number)
    running = session.begin({})
    running.keep_output("shell.txt", b"x" * 100_000)
    newest = _turn(session, "last", b"x" * 100_000)
    # 600,000 bytes of results and 200,000 of inputs, with some small files.
    monkeypatch.setattr(stores, "MAX_STORE", 720_000)
    store.tidy()
    assert _files(session, "outputs") == ["0002", "0003", "0004", "0005", "0006"]
    assert _files(session, "context.json.gz") == ["0002", "0003", "0004", "0006"]
    assert len(_files(session, "inputs")) == 4
    with pytest.raises(StoreError, match=r"the turn 0001-\w+ has no saved history"):
        store.new("fork", Fork("work", "1"))

    monkeypatch.setattr(stores, "MAX_STORE", 220_000)
    store.tidy()
    assert _files(session, "inputs") == ["0003", "0004"]
    assert _files(session, "input.json") == ["0003", "0004", "0005", "0006"]
    # Only the running turn stays above the limit.
    monkeypatch.setattr(stores, "MAX_STORE", 1)
    store.tidy()
    assert _files(session, "input.json") == [running.name[:4]]
    assert newest.name[:4] not in _files(session, "outputs")


def test_the_limit_counts_a_shared_file_once(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = store.new("work")
    for text in ("one", "two"):
        _turn(session, text, b"x" * 100_000)
    fork = store.new("fork", Fork("work"))
    monkeypatch.setattr(stores, "MAX_STORE", 250_000)
    store.tidy()
    for each in (session, fork):
        assert _files(each, "outputs") == ["0001", "0002"]


def test_the_saved_history_of_a_turn_is_small(store: Store) -> None:
    turn = _turn(store.new("work"), "word " * 10_000)
    assert turn.path is not None
    data = (turn.path / "context.json.gz").read_bytes()
    assert len(data) < 5000
    assert "word word" in gzip.decompress(data).decode()


def test_the_limit_holds_with_only_closed_sessions(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each one-shot sub-agent leaves a session with one turn."""
    for number in range(4):
        session = store.session("main" if number == 0 else f"job-{number}")
        turn = _turn(session, "one", b"x" * 7000)
        turn_folder = turn.path
        assert turn_folder is not None
        _age(turn_folder / "input.json", 10 - number)
        session.close()
    monkeypatch.setattr(stores, "MAX_STORE", 16_000)
    store.tidy()
    kept = [
        name
        for name in ("main", "job-1", "job-2", "job-3")
        if any((store.sessions / name).rglob("outputs/*"))
    ]
    assert kept == ["main", "job-3"]
    # The results go first, over all sessions.
    assert all(turn_folders(store.sessions / f"job-{n}") for n in (1, 2, 3))
    monkeypatch.setattr(stores, "MAX_STORE", 1)
    store.tidy()
    assert [p.name for p in store.sessions.iterdir() if turn_folders(p)] == ["main"]


def test_a_cut_turn_of_a_closed_session_can_go(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = store.new("work")
    session.begin({}).keep_output("a", b"x" * 7000)
    monkeypatch.setattr(stores, "MAX_STORE", 1)
    store.tidy()
    assert turn_folders(session.folder)
    session.close()
    store.tidy()
    assert not turn_folders(session.folder)


def test_running_turns_alone_never_pass_the_limit(
    store: Store, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    session = store.new("work")
    old = _turn(session, "one", b"x" * 7000)
    monkeypatch.setattr(stores, "MAX_STORE", 15_000)
    turn = session.begin({})
    # The old results make room, and then there is no more.
    assert turn.keep_output("a", b"x" * 7000) is not None
    assert turn.keep_output("b", b"x" * 7000) is not None
    assert old.path is not None
    assert not (old.path / "outputs").exists()
    assert turn.keep_output("c", b"x" * 7000) is None
    assert turn.keep_text("d", "x" * 7000) is None
    assert "no room" in caplog.text


def test_the_texts_of_arrived_replies_make_room(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They were in the way of each new file for 30 days. The turns stay."""
    session = store.new("work")
    turn = _turn(session, "one", b"x" * 500)
    results = session.deliveries
    paths = []
    for number, state in enumerate(["gone", DELIVERED, READY, DELIVERED]):
        ident = f"inbox-{number}"
        paths.append(Path(results.keep_text(ident, "x" * 5000)))
        _age(paths[-1], 10 - number)
        if state != "gone":
            results.save(Delivery(ident, "inbox:out", "x", item=ident, state=state))
    assert turn.path is not None
    _age(turn.path / "input.json", 5)
    monkeypatch.setattr(stores, "MAX_STORE", 14_000)
    store.tidy()
    assert [p.exists() for p in paths] == [False, False, True, True]
    assert _files(session, "outputs") == ["0001"]
    assert session.begin({}).keep_output("out.txt", b"y" * 100) is not None
    # A new long reply makes its own room, and one that did not arrive stays.
    new = Path(results.keep_text("inbox-9", "x" * 5000))
    assert new.exists()
    assert [p.exists() for p in paths] == [False, False, True, False]
    monkeypatch.setattr(stores, "MAX_STORE", 1)
    store.tidy()
    assert paths[2].exists()
    assert results.keep_text("inbox-10", "x") == ""


def test_an_unused_inbox_goes_but_never_the_default_one(store: Store) -> None:
    for name in ("default", "old", "used", "open"):
        store.inbox(name).close()
    held = store.inbox("open")
    for name in ("default", "old", "open"):
        for path in (*(store.inboxes / name).glob("*"), store.inboxes / name):
            _age(path, 31)
    store.tidy()
    assert {p.name for p in store.inboxes.iterdir()} == {"default", "used", "open"}
    held.close()


def test_the_folder_of_a_month_goes_with_its_last_turn(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = store.new("work")
    _turn(session, "one", b"x" * 7000)
    monkeypatch.setattr(stores, "MAX_STORE", 1)
    store.tidy()
    assert list((session.folder / "turns").iterdir()) == []
    assert session.begin({}).path is not None


def test_the_end_of_a_turn_does_not_measure_the_store_each_time(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = 0
    shrink = Store._shrink

    def counted(self: Store, more: int = 0) -> int:
        nonlocal looks
        looks += 1
        return shrink(self, more)

    monkeypatch.setattr(Store, "_shrink", counted)
    session = store.new("work")
    for number in range(5):
        session.end(session.begin({"text": f"{number}"}), "finished", None)
    assert looks == 1
    monkeypatch.setattr(stores, "SIZE_SECONDS", 0.0)
    session.end(session.begin({}), "finished", None)
    assert looks == 2
