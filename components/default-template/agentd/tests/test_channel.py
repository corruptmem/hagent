"""The connection of the agent to hagent."""

from __future__ import annotations

import pytest
from fake_channel import SPAN, TRACE, TRACEPARENT, FakeChannel
from opentelemetry.sdk.trace import TracerProvider

from agent_cli.channel import ChannelError, ChannelUnavailableError, Item
from agent_cli.trace import trace_context, traceparent


@pytest.fixture
def fake() -> FakeChannel:
    return FakeChannel()


def _item(fake: FakeChannel, kind: str = "message") -> Item:
    fake.put(kind, {"text": "Hi"})
    return fake.channel().read()[0]


def test_a_post_sends_only_the_given_fields(fake: FakeChannel) -> None:
    message = fake.channel().post("The tank is full.")
    assert fake.calls[0].body == {"text": "The tank is full."}
    assert message.state == "final"


def test_a_draft_grows_and_ends(fake: FakeChannel) -> None:
    draft = fake.channel().draft(in_reply_to=_item(fake).id)
    draft.replace("One")
    draft.replace("One two")
    assert fake.messages[draft.id]["text"] == "One two"
    assert draft.finish().state == "final"
    with pytest.raises(ChannelError) as err:
        draft.replace("late")
    assert err.value.code == "conflict"


def test_a_step_is_one_short_line(fake: FakeChannel) -> None:
    fake.channel().step("Read\nthe " + "x" * 300)
    body = fake.calls[0].body
    assert body["kind"] == "step"
    assert len(body["text"]) == 200
    assert "\n" not in body["text"]


def test_a_read_names_no_inbox(fake: FakeChannel) -> None:
    """No name is `default`, also for a hagent that has no other inbox."""
    fake.channel().read(wait=1)
    assert set(fake.calls[0].params) == {"wait", "limit", "lease"}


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


def test_the_trace_context_goes_with_each_call(fake: FakeChannel) -> None:
    item = _item(fake)
    assert traceparent() is None
    with trace_context(item):
        assert traceparent() == TRACEPARENT
        fake.channel().post("x")
        tracer = TracerProvider().get_tracer("t")
        with tracer.start_as_current_span("work") as span:
            fake.channel().post("y")
            own = f"{span.get_span_context().span_id:016x}"
    assert traceparent() is None
    assert fake.calls[-2].traceparent == TRACEPARENT
    assert fake.calls[-1].traceparent == f"00-{TRACE}-{own}-01"
    assert own != SPAN
