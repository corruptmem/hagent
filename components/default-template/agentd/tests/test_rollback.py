"""The way back to the program from before the sessions, and the next update."""

from __future__ import annotations

from pathlib import Path

import pytest
from older import Older
from pydantic_ai.messages import ModelResponse
from test_context import _open
from test_store import _age, _older, _texts, _turn

from agent_cli import rollback
from agent_cli.delivery import DELIVERED, Deliveries, Delivery
from agent_cli.edit import check_pairs, parse
from agent_cli.history import CUT, NO_HISTORY, open_turn
from agent_cli.store import Store


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state")


def _back(store: Store, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("AGENTD_STATE", str(store.sessions.parent))
    return rollback.main()


def test_an_update_the_way_back_and_the_next_update(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = store.sessions.parent
    _older(root)
    older, results = Older(root), Deliveries(root / "deliveries")

    # The first update, and new work: two results are on their way, one arrived.
    session, inbox = store.session("main"), store.inbox("default")
    _turn(session, "new talk")
    inbox.ended.add("inbox-3")
    results.save(Delivery("inbox-4", "operator", "Wait.", item="inbox-4"))
    results.save(Delivery("inbox-5", "room:room-1", "In a room.", item="inbox-5"))
    results.save(
        Delivery("inbox-6", "operator", "Sent.", item="inbox-6", state=DELIVERED)
    )
    # The older program would post these two in the chat.
    results.save(Delivery("inbox-7", "inbox:private", "Private.", item="inbox-7"))
    results.save(Delivery("main:0001-ab", "inbox:out", "Of a prompt."))
    session.close()
    inbox.close()

    assert _back(store, monkeypatch) == 0
    assert older.texts() == ["old talk", "new talk"]
    assert (root / "threads" / "chat.lost").read_text() == NO_HISTORY
    assert older.ended == ["inbox-1", "inbox-3", "inbox-6"]
    assert older.ready == {
        "inbox-2": "Ready.",
        "inbox-4": "Wait.",
        "inbox-5": "In a room.",
    }
    assert (root / "brief.json").read_text() == '{"last": "brief"}'
    assert (root / "room-reads.json").read_text() == "{}"

    # The older program works: the answer to inbox-4 arrives, and one more waits.
    older.works("old talk again", "inbox-4")
    older.waits("inbox-8", "Later.")

    session, inbox = store.session("main"), store.inbox("default")
    assert _texts(session.history) == ["old talk", "new talk", "old talk again"]
    for ident in ("inbox-1", "inbox-3", "inbox-4", "inbox-6"):
        assert ident in inbox.ended
    assert "inbox-5" not in inbox.ended
    assert results.get("inbox-4") is None
    assert results.get("inbox-6") is None
    waiting = {d.id: (d.place, d.text) for d in results.all()}
    assert waiting == {
        "inbox-2": (None, "Ready."),
        "inbox-5": ("room:room-1", "In a room."),
        "inbox-7": ("inbox:private", "Private."),
        "inbox-8": (None, "Later."),
        "main:0001-ab": ("inbox:out", "Of a prompt."),
    }
    # The history from before the way back is a copy.
    (copy,) = session.folder.glob("context.json.*.old")
    assert "old talk again" not in copy.read_text()
    assert "new talk" in copy.read_text()
    assert not list(root.glob("*.json"))


def test_the_way_back_ends_a_turn_that_a_crash_cut(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older program knows no open turn, so the history must be whole. A change of
    the agent that no check saw stays out."""
    session = store.session("main")
    _open(session.history)
    (session.folder / "context.edit.json").write_bytes(b"{")
    session.close()
    assert _back(store, monkeypatch) == 0
    data = (store.sessions.parent / "threads" / "chat.json").read_bytes()
    messages = parse(data)
    assert open_turn(messages) is None
    assert isinstance(messages[-1], ModelResponse)
    assert messages[-1].text == CUT
    check_pairs(messages)


def test_a_way_back_with_no_work_changes_nothing(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = store.session("main")
    _turn(session, "talk")
    session.close()
    for _ in range(2):
        assert _back(store, monkeypatch) == 0
    session, inbox = store.session("main"), store.inbox("default")
    assert _texts(session.history) == ["talk"]
    assert not list(session.folder.glob("context.json.*.old"))
    assert "base" not in session.facts
    inbox.close()


def test_the_way_back_needs_the_end_of_the_service(
    store: Store, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _back(store, monkeypatch) == 2
    assert "there is no session main" in capsys.readouterr().err
    session = store.session("main")
    assert _back(store, monkeypatch) == 2
    session.close()
    inbox = store.inbox("default")
    assert _back(store, monkeypatch) == 2
    inbox.close()
    assert not (store.sessions.parent / "threads").exists()


def test_an_old_record_of_a_result_goes(store: Store) -> None:
    results = Deliveries(store.sessions.parent / "deliveries")
    for ident in ("inbox-1", "inbox-2"):
        results.save(Delivery(ident, "inbox:out", "x", item=ident))
        file = Path(results.keep_text(ident, "long"))
        if ident == "inbox-1":
            _age(file, 31)
            _age(file.with_suffix(".json"), 31)
    store.tidy()
    assert [d.id for d in results.all()] == ["inbox-2"]
    assert len(list(file.parent.iterdir())) == 2
