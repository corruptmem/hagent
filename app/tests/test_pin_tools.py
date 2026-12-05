"""The pin tools of code agents (TASK-158): ``self.pin``, ``self.unpin`` and
``self.list_pins``, with the real pins component on the test database.

The scope tests prove that an agent never pins, unpins or reads a message
or a pin of another agent: the call fails, and no row changes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from hagent_app.pins import component, store
from hagent_app.pins.notify import PinNotice
from hagent_app.tools import ToolContext
from helpers.tools import Harness, harness


@asynccontextmanager
async def _harness(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        yield h


class SpyNotifier:
    """Records each pin notice."""

    def __init__(self) -> None:
        self.notices: list[PinNotice] = []

    async def pin_added(self, notice: PinNotice) -> None:
        self.notices.append(notice)


async def _rows(h: Harness, table: str) -> list[dict[str, Any]]:
    return await h.db.run(
        lambda c: [dict(r) for r in c.execute(f"SELECT * FROM {table}")]  # noqa: S608
    )


async def _turn(h: Harness, agent_id: str, turn_id: int, reply: str) -> None:
    def run(conn: Any) -> None:
        conn.execute(
            "INSERT INTO code_turns (id, agent_id, started_at, ended_at, reasons, "
            "wake, status, reply) VALUES (?, ?, 't', 't', '[]', '{}', 'ok', ?)",
            (turn_id, agent_id, reply),
        )

    await h.db.run(run)


async def _settle() -> None:
    import asyncio  # noqa: PLC0415

    for _ in range(3):
        await asyncio.sleep(0)


async def test_post_and_pin_in_one_call(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        assert h.pins is not None
        spy = SpyNotifier()
        h.pins.notifier = spy
        agent = await h.agent(kind="code", name="Heating")
        result = await h.call(
            agent, "self.pin", {"text": "Which room first?", "title": "Room order"}
        )
        assert result.ok, result.error
        pin_id = result.data["pin_id"]
        assert result.data["message_id"].startswith("post-")
        assert result.data["new"] is True
        await _settle()
        assert [(n.agent_name, n.title, n.pin_id) for n in spy.notices] == [
            ("Heating", "Room order", pin_id)
        ]
        listed = await h.call(agent, "self.list_pins", {})
        assert listed.ok
        [item] = listed.data["pins"]
        assert item["title"] == "Room order"
        assert item["message"] == "Which room first?"
        assert item["replies"] == []
        # The same message again keeps the open pin and sends no notice.
        again = await h.call(
            agent,
            "self.pin",
            {"message_id": result.data["message_id"], "title": "Other"},
        )
        assert again.ok
        assert again.data["pin_id"] == pin_id
        assert again.data["new"] is False
        await _settle()
        assert len(spy.notices) == 1
        # The agent unpins its own pin.
        unpinned = await h.call(agent, "self.unpin", {"pin_id": pin_id})
        assert unpinned.ok
        assert unpinned.data["changed"] is True
        [row] = await _rows(h, "code_pins")
        assert row["unpinned_by"] == store.AGENT_UNPIN
        listed = await h.call(agent, "self.list_pins", {})
        assert listed.data["pins"] == []


async def test_pin_a_turn_reply(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent(kind="code")
        await _turn(h, agent.id, 7, "Shall I lower the hall setpoint?")
        result = await h.call(
            agent, "self.pin", {"message_id": "turn-7", "title": "Hall setpoint"}
        )
        assert result.ok, result.error
        listed = await h.call(agent, "self.list_pins", {})
        assert listed.data["pins"][0]["message"] == "Shall I lower the hall setpoint?"
        missing = await h.call(
            agent, "self.pin", {"message_id": "turn-8", "title": "x"}
        )
        assert not missing.ok
        assert missing.error_code == "not_found"


async def test_an_agent_cannot_touch_pins_of_another_agent(tmp_path: Path) -> None:
    """AGENTS.md scope rule: an out-of-scope call never reaches the store."""
    async with _harness(tmp_path) as h:
        owner = await h.agent(kind="code", name="Owner")
        other = await h.agent(kind="code", name="Other")
        await _turn(h, owner.id, 3, "A reply of the owner")
        pinned = await h.call(owner, "self.pin", {"text": "Q?", "title": "Q"})
        assert pinned.ok
        pin_id, message_id = pinned.data["pin_id"], pinned.data["message_id"]
        before = (await _rows(h, "code_pins"), await _rows(h, "code_chat_posts"))

        unpin = await h.call(other, "self.unpin", {"pin_id": pin_id})
        assert not unpin.ok
        assert unpin.error_code == "not_found"
        post = await h.call(
            other, "self.pin", {"message_id": message_id, "title": "Mine now"}
        )
        assert not post.ok
        assert post.error_code == "not_found"
        turn = await h.call(other, "self.pin", {"message_id": "turn-3", "title": "x"})
        assert not turn.ok
        assert turn.error_code == "not_found"
        listed = await h.call(other, "self.list_pins", {})
        assert listed.data["pins"] == []

        after = (await _rows(h, "code_pins"), await _rows(h, "code_chat_posts"))
        assert after == before


async def test_only_code_agents_have_the_tools(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent()
        result = await h.call(agent, "self.pin", {"text": "Q?", "title": "Q"})
        assert not result.ok
        assert result.error_code == "tool_off"
        assert await _rows(h, "code_chat_posts") == []


async def test_the_limit_of_open_pins(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent(kind="code")
        for n in range(store.MAX_OPEN_PINS):
            done = await h.call(agent, "self.pin", {"text": f"Q{n}", "title": "t"})
            assert done.ok
        over = await h.call(agent, "self.pin", {"text": "One more", "title": "t"})
        assert not over.ok
        assert over.error_code == "pin_limit"
        assert "self.unpin" in (over.error or "")
        # The refused call posts nothing.
        assert len(await _rows(h, "code_chat_posts")) == store.MAX_OPEN_PINS


async def test_the_stall_pin_goes_over_the_limit(tmp_path: Path) -> None:
    """TASK-159 review N3: at the pin limit, the app still pins the stall
    question of a goal."""
    async with _harness(tmp_path) as h:
        assert h.pins is not None
        agent = await h.agent(kind="code")
        for n in range(store.MAX_OPEN_PINS):
            done = await h.call(agent, "self.pin", {"text": f"Q{n}", "title": "t"})
            assert done.ok
        pin_id = await h.pins.ask(agent, None, "Stalled. Go on?", store.STALL_TITLE)
        open_pins = [r for r in await _rows(h, "code_pins") if r["unpinned_at"] is None]
        assert len(open_pins) == store.MAX_OPEN_PINS + 1
        assert pin_id in {r["id"] for r in open_pins}


async def test_the_agent_cannot_unpin_the_stall_pin(tmp_path: Path) -> None:
    """TASK-159 review N3: only the operator (an unpin or a reply) or
    "Resume goal" ends the stall pin. The agent cannot use its title."""
    async with _harness(tmp_path) as h:
        assert h.pins is not None
        agent = await h.agent(kind="code")
        pin_id = await h.pins.ask(agent, None, "Stalled. Go on?", store.STALL_TITLE)
        refused = await h.call(agent, "self.unpin", {"pin_id": pin_id})
        assert not refused.ok
        assert refused.error_code == "stall_pin"
        [row] = await _rows(h, "code_pins")
        assert row["unpinned_at"] is None
        assert await h.pins.answered(agent.id, pin_id) is False
        # The operator unpins it.
        await h.pins.unpin_by_operator(agent.id, pin_id, None)
        assert await h.pins.answered(agent.id, pin_id) is True
        # "Resume goal" withdraws a second stall pin.
        second = await h.pins.ask(agent, None, "Stalled again.", store.STALL_TITLE)
        await h.pins.withdraw(agent.id, second)
        rows = {r["id"]: r for r in await _rows(h, "code_pins")}
        assert rows[second]["unpinned_at"] is not None
        # The agent cannot make a pin with the stall title.
        fake = await h.call(
            agent, "self.pin", {"text": "Q?", "title": store.STALL_TITLE}
        )
        assert not fake.ok
        assert fake.error_code == "invalid_arguments"


async def test_a_dry_run_pins_nothing(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent(kind="code")
        result = await h.call(
            agent, "self.pin", {"text": "Q?", "title": "Q"}, dry_run=True
        )
        assert result.ok
        assert await _rows(h, "code_pins") == []
        assert await _rows(h, "code_chat_posts") == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"title": "Q"},
        {"title": "Q", "text": "Q?", "message_id": "turn-1"},
        {"title": "x" * 121, "text": "Q?"},
        {"title": "Q", "text": "   "},
        {"title": "Q", "message_id": "post-xyz"},
    ],
)
async def test_bad_arguments(tmp_path: Path, arguments: dict[str, Any]) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent(kind="code")
        result = await h.call(agent, "self.pin", arguments)
        assert not result.ok
        assert result.error_code == "invalid_arguments"
        assert await _rows(h, "code_pins") == []


async def test_a_post_of_a_turn_keeps_the_turn(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent(kind="code")
        ctx = ToolContext(
            agent, invocation_id=f"code-{agent.id}-42", source="code_turn"
        )
        result = await h.executor.execute(ctx, "self.pin", {"text": "Q?", "title": "Q"})
        assert result.ok, result.error
        [post] = await _rows(h, "code_chat_posts")
        assert post["turn_id"] == 42
        assert post["origin"] == "turn"


async def test_operator_ask_is_retired(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        agent = await h.agent(kind="code")
        result = await h.call(agent, "operator.ask", {"question": "Which room?"})
        assert not result.ok
        assert result.error_code == "tool_removed"
        assert "self.pin" in (result.error or "")


async def test_a_pin_loop_sends_at_most_the_notice_limit(tmp_path: Path) -> None:
    async with _harness(tmp_path) as h:
        assert h.pins is not None
        spy = SpyNotifier()
        h.pins.notifier = spy
        now = [1000.0]
        h.pins.clock = lambda: now[0]
        agent = await h.agent(kind="code", name="Loop")
        other = await h.agent(kind="code", name="Calm")
        for n in range(component.MAX_NOTICES + 1):
            result = await h.call(
                agent, "self.pin", {"text": f"Again {n}", "title": f"Loop {n}"}
            )
            # The pin itself works above the limit.
            assert result.ok, result.error
            assert result.data["new"] is True
            unpinned = await h.call(
                agent, "self.unpin", {"pin_id": result.data["pin_id"]}
            )
            assert unpinned.ok
        await _settle()
        assert len(spy.notices) == component.MAX_NOTICES
        # The guard counts each agent apart.
        calm = await h.call(other, "self.pin", {"text": "Hi", "title": "Calm"})
        assert calm.ok
        await _settle()
        assert spy.notices[-1].agent_name == "Calm"
        # After the window, the notices of the agent go out again.
        now[0] += component.NOTICE_WINDOW
        later = await h.call(agent, "self.pin", {"text": "Later", "title": "Later"})
        assert later.ok
        await _settle()
        assert spy.notices[-1].title == "Later"


async def test_the_title_hides_secrets_in_the_notice_and_the_sensor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _harness(tmp_path) as h:
        assert h.pins is not None
        spy = SpyNotifier()
        h.pins.notifier = spy
        monkeypatch.setattr(h.pins, "secrets", lambda: ["sk-test-12345678"])
        agent = await h.agent(kind="code", name="Leaky")
        result = await h.call(
            agent, "self.pin", {"text": "Key?", "title": "Is sk-test-12345678 ok"}
        )
        assert result.ok, result.error
        await _settle()
        assert [n.title for n in spy.notices] == ["Is [redacted] ok"]
        link = await h.pins.link_pins(agent.id)
        assert link == {"open": 1, "titles": ["Is [redacted] ok"]}
