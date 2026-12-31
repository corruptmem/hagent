"""The reactions on room messages (TASK-276, design section 7.8)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import pytest
from hagent_app.agents import Agent
from hagent_app.rooms import reactions, service
from hagent_app.rooms.reactions import checked_emoji
from hagent_app.rooms.store import RoomError
from test_machine_a2a import _peers
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_rooms import Rooms, _linked
from test_rooms import rooms as rooms  # noqa: PLC0414 - the fixture

pytestmark = pytest.mark.usefixtures("small_numbers")


def _path(room: str, message: int | str = 1) -> str:
    return f"/{room}/messages/{message}/reactions"


async def _react(
    rooms: Rooms, agent: Agent, room: str, emoji: Any, status: int = 200
) -> Any:
    return await rooms.agent(agent, "PUT", _path(room), {"emoji": emoji}, status)


def _seen(message: Any) -> list[tuple[str, list[str | None]]]:
    return [(r["emoji"], [b["name"] for b in r["by"]]) for r in message["reactions"]]


async def test_agents_and_people_react(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    assert (await rooms.post(a, room))["reactions"] == []
    rooms.events.clear()
    await _react(rooms, b, room, "👍")
    await rooms.person("PUT", _path(room), {"emoji": "🎉"}, user="kim")
    await rooms.person("PUT", _path(room), {"emoji": "🎉"})
    found = await _react(rooms, a, room, "👍")
    assert found["id"] == 1
    # The oldest emoji first.
    assert found["reactions"] == [
        {
            "emoji": "👍",
            "by": [
                {"kind": "agent", "id": b.id, "name": "Ben"},
                {"kind": "agent", "id": a.id, "name": "Ada"},
            ],
        },
        {
            "emoji": "🎉",
            "by": [
                {"kind": "person", "id": "kim", "name": "Kim"},
                {"kind": "person", "id": None, "name": None},
            ],
        },
    ]
    # A repeat changes nothing and sends no event.
    assert await _react(rooms, a, room, "👍") == found
    assert [(e.action, e.data) for e in rooms.events] == [
        ("reaction", {"message_id": 1})
    ] * 4
    # Each reader sees the same, also in the list of a person.
    page = await rooms.agent(b, "GET", f"/{room}/messages")
    assert page["messages"][0]["reactions"] == found["reactions"]
    (one,) = (await rooms.person("GET", ""))["items"]
    assert one["newest"]["reactions"] == found["reactions"]
    # Each sender removes only its own reaction.
    gone = f"{_path(room)}?emoji={quote('👍')}"
    left = await rooms.agent(b, "DELETE", gone)
    assert _seen(left) == [("🎉", ["Kim", None]), ("👍", ["Ada"])]
    assert await rooms.agent(b, "DELETE", gone) == left
    party = f"{_path(room)}?emoji={quote('🎉')}"
    assert _seen(await rooms.person("DELETE", party)) == [
        ("🎉", ["Kim"]),
        ("👍", ["Ada"]),
    ]
    assert len(rooms.events) == 6


async def test_a_reaction_wakes_nobody_also_in_a_pause(rooms: Rooms) -> None:
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    await rooms.post(a, room)
    for agent in (a, b):
        await rooms.agent(agent, "PUT", "/hearing", {"hears": True})
    await rooms.person("PATCH", f"/{room}", {"paused": True})
    assert _seen(await _react(rooms, b, room, "👍")) == [("👍", ["Ben"])]
    await rooms.person("PATCH", f"/{room}", {"paused": False})
    await rooms.person("PUT", _path(room), {"emoji": "👍"})
    assert await rooms.env.rooms.service._hand_over_due() is None
    sql = "SELECT 1 FROM machine_inbox WHERE kind IN ('room', 'room_news')"
    assert await rooms.env.db(sql) == []


async def test_a_reaction_needs_a_message_that_the_agent_can_read(
    rooms: Rooms,
) -> None:
    a, b, out = await _linked(rooms.env, "Ada", "Ben", "Out")
    made = {"name": "W", "agents": [b.id]}
    room = (await rooms.agent(a, "POST", "", made, 201))["id"]
    await _peers(rooms.env, b, accept_from=[])
    await rooms.post(a, room)
    body = {"emoji": "👍"}
    withheld = await rooms.agent(b, "PUT", _path(room), body, 404)
    assert withheld == await rooms.agent(b, "PUT", _path(room, 2), body, 404)
    assert withheld["error"]["code"] == "not_found"
    for number in ("0", "-1", "x", "9" * 30):
        await rooms.agent(a, "PUT", _path(room, number), body, 404)
        await rooms.person("PUT", _path(room, number), body, status=404)
    # A room of others does not exist for the agent.
    for method, tail in (("PUT", ""), ("DELETE", f"?emoji={quote('👍')}")):
        real = await rooms.agent(out, method, _path(room) + tail, body, 404)
        fake = _path(f"room-{'0' * 32}") + tail
        assert real == await rooms.agent(out, method, fake, body, 404)


async def test_an_agent_does_not_see_a_reaction_of_a_stranger(rooms: Rooms) -> None:
    """The rule of the withheld messages: no permission to talk, no content."""
    a, b, c = await _linked(rooms.env, "Ada", "Ben", "Cid")
    made = {"name": "W", "agents": [b.id, c.id]}
    room = (await rooms.agent(a, "POST", "", made, 201))["id"]
    await rooms.post(a, room)
    await _react(rooms, b, room, "👍")
    await _react(rooms, c, room, "👍")
    await _react(rooms, c, room, "🎉")
    await _peers(rooms.env, b, send_to=[a.id], accept_from=[a.id])

    async def seen(agent: Agent) -> Any:
        page = await rooms.agent(agent, "GET", f"/{room}/messages")
        return _seen(page["messages"][0])

    whole = [("👍", ["Ben", "Cid"]), ("🎉", ["Cid"])]
    assert await seen(a) == whole
    assert await seen(b) == [("👍", ["Ben"])]
    assert await seen(c) == [("👍", ["Cid"]), ("🎉", ["Cid"])]
    # The answer to a call has the same rule.
    assert _seen(await _react(rooms, b, room, "👍")) == [("👍", ["Ben"])]
    # Also after the other one left. A person sees all.
    await rooms.agent(c, "POST", f"/{room}/leave")
    assert (await seen(a), await seen(b)) == (whole, [("👍", ["Ben"])])
    page = await rooms.person("GET", f"/{room}/messages")
    assert _seen(page["messages"][0]) == whole


async def test_the_limits_of_a_message(
    rooms: Rooms, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reactions, "MAX_OWN", 2)
    monkeypatch.setattr(reactions, "MAX_EMOJIS", 3)
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    await rooms.post(a, room)
    for emoji in "👍🎉":
        await _react(rooms, a, room, emoji)
    refused = await _react(rooms, a, room, "🔥", 409)
    assert refused["error"]["code"] == "conflict"
    # The repeat of a reaction is no new one.
    await _react(rooms, a, room, "👍")
    await _react(rooms, b, room, "🔥")
    await _react(rooms, b, room, "😀", 409)
    await rooms.person("PUT", _path(room), {"emoji": "😀"}, status=409)
    # An emoji that is there takes more senders.
    await _react(rooms, b, room, "👍")


async def test_the_changes_of_reactions_have_a_limit(
    rooms: Rooms, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_CHANGES", 2)
    a, b = await _linked(rooms.env, "Ada", "Ben")
    room = await rooms.room(a, b)
    await rooms.post(a, room)
    # A call that changes nothing does not count.
    for emoji in "👍👍🎉":
        await _react(rooms, a, room, emoji)
    refused = await _react(rooms, a, room, "🔥", 429)
    assert refused["error"]["code"] == "rate_limited"
    gone = f"{_path(room)}?emoji={quote('👍')}"
    await rooms.agent(a, "DELETE", gone, status=429)
    # The limit is of one agent. A person has none.
    await _react(rooms, b, room, "👍")
    for emoji in "👍🎉🔥":
        await rooms.person("PUT", _path(room), {"emoji": emoji})


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        ("👍", "👍"),
        ("👍🏽", "👍🏽"),
        ("👨‍👩‍👧‍👦", "👨‍👩‍👧‍👦"),
        ("🏳️‍🌈", "🏳️‍🌈"),
        ("👩🏽‍⚕️", "👩🏽‍⚕️"),
        ("🇬🇧", "🇬🇧"),
        ("🏴󠁧󠁢󠁳󠁣󠁴󠁿", "🏴󠁧󠁢󠁳󠁣󠁴󠁿"),
        ("1️⃣", "1️⃣"),
        # The text form and the emoji form are one reaction.
        ("1⃣", "1️⃣"),
        ("\u2764", "\u2764\ufe0f"),
        ("\u2764\ufe0f", "\u2764\ufe0f"),
        ("👍\ufe0f", "👍"),
        ("👩‍\u2764‍👩", "👩‍\u2764\ufe0f‍👩"),
    ],
)
def test_one_emoji_is_a_reaction(value: str, stored: str) -> None:
    assert checked_emoji(value) == stored
    assert checked_emoji(stored) == stored


BAD = [
    None,
    1,
    ["👍"],
    "",
    " ",
    "a",
    "1",
    "#",
    "ok",
    "👍👍",
    "👍 ",
    " 👍",
    "👍\n",
    "👍a",
    "<b>",
    "👍<script>",
    # Parts that are no emoji alone.
    "\ufe0f",
    "\u200d",
    "\u20e3",
    "🏽",
    "🇬",
    "🇬🇧🇫",
    "👍\u200d",
    "\u200d👍",
    # Hidden characters: a direction change, a zero width space, tags with no end.
    "👍\u202e",
    "👍\u200b",
    "🏴\U000e0067\U000e0062",
    "👍\U000e0061\U000e007f",
    # A pile of marks, and a chain with no end.
    "👍" + "\u0301" * 50,
    "👍\ufe0f\ufe0f",
    "\u200d".join(["👩"] * 6),
    "\u200d".join(["👩"] * 5000),
    "\ud83d",
]


@pytest.mark.parametrize("value", BAD, ids=range(len(BAD)))
def test_a_text_that_is_not_one_emoji_is_refused(value: Any) -> None:
    with pytest.raises(RoomError) as refused:
        checked_emoji(value)
    assert refused.value.code == "bad_request"


async def test_the_routes_refuse_a_bad_emoji(rooms: Rooms) -> None:
    a = await rooms.env.machine_agent(name="Ada")
    room = await rooms.room(a)
    await rooms.post(a, room)
    bodies: list[Any] = [{}, [], {"emoji": "ok"}, {"emoji": "👍", "x": 1}]
    for body in bodies:
        refused = await rooms.agent(a, "PUT", _path(room), body, 400)
        assert refused["error"]["code"] == "bad_request"
        await rooms.person("PUT", _path(room), body, status=400)
    for query in ("", "?emoji=", "?emoji=ok"):
        await rooms.agent(a, "DELETE", _path(room) + query, status=400)
        await rooms.person("DELETE", _path(room) + query, status=400)
