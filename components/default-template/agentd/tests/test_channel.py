"""The connection of the agent to hagent."""

from __future__ import annotations

import pytest
from fake_channel import FakeChannel

from agent_cli.channel import ChannelError, ChannelUnavailableError, Item


@pytest.fixture
def fake() -> FakeChannel:
    return FakeChannel()


def _item(fake: FakeChannel, kind: str = "message") -> Item:
    fake.put(kind, {"text": "Hi"})
    return fake.channel().read()[0]


def test_a_draft_grows_and_ends(fake: FakeChannel) -> None:
    draft = fake.channel().draft(in_reply_to=_item(fake).id)
    draft.replace("One")
    draft.replace("One two")
    assert fake.messages[draft.id]["text"] == "One two"
    assert draft.finish().state == "final"
    with pytest.raises(ChannelError) as err:
        draft.replace("late")
    assert err.value.code == "conflict"


def test_an_item_ends_with_an_ack_or_a_result(fake: FakeChannel) -> None:
    item = _item(fake)
    item.channel.renew(item.id, 60)
    item.ack()
    assert fake.state(item.id) == "acked"
    other = _item(fake, "invocation")
    other.result({"on": True})
    assert fake.results == {other.id: {"on": True}}


def test_a_refused_ack_is_an_error(fake: FakeChannel) -> None:
    item = _item(fake)
    fake.items[item.id]["state"] = "expired"
    with pytest.raises(ChannelError, match="expired") as err:
        item.ack()
    assert err.value.code == "conflict"
    with pytest.raises(ChannelError) as missing:
        fake.channel().ack("inbox-99")
    assert missing.value.code == "not_found"


def test_errors_carry_the_hagent_code(fake: FakeChannel) -> None:
    fake.refuse["POST /messages"] = (403, "request_not_allowed")
    with pytest.raises(ChannelError) as err:
        fake.channel().post("x")
    assert (err.value.code, err.value.status) == ("request_not_allowed", 403)
    assert not isinstance(err.value, ChannelUnavailableError)
    fake.refuse["GET /self"] = (502, "upstream_error")
    with pytest.raises(ChannelUnavailableError):
        fake.channel().facts()
    fake.down = 1
    with pytest.raises(ChannelUnavailableError, match="no socket yet"):
        fake.channel().post("x")
