"""The channel library ``hagent_machine``."""

from __future__ import annotations

import pytest
from fake_channel import SPAN, TRACE, TRACEPARENT, FakeChannel
from opentelemetry.sdk.trace import TracerProvider

import hagent_machine
from hagent_machine import (
    ChannelError,
    ChannelUnavailableError,
    Item,
    trace_context,
    traceparent,
)
from hagent_machine import trace as trace_module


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
    fake.channel().post("Line one\nline two", pin=True, notify="normal")
    assert fake.calls[1].body == {
        "text": "Line one\nline two",
        "pin": True,
        "title": "Line one line two",
        "notify": "normal",
    }


def test_a_draft_grows_and_ends(fake: FakeChannel) -> None:
    draft = fake.channel().draft(in_reply_to="inbox-1")
    draft.append("One")
    draft.append(" two")
    assert fake.messages[draft.id]["text"] == "One two"
    assert draft.finish(title="T").state == "final"
    with pytest.raises(ChannelError) as err:
        draft.append("late")
    assert err.value.code == "conflict"


def test_a_question_takes_labels_or_pairs(fake: FakeChannel) -> None:
    fake.channel().ask("Heat now?", ["Yes", ("later", "In an hour")], title="Heat")
    assert fake.calls[0].body == {
        "text": "Heat now?",
        "title": "Heat",
        "choices": [
            {"id": "choice-1", "label": "Yes"},
            {"id": "later", "label": "In an hour"},
        ],
    }


def test_a_step_is_one_short_line(fake: FakeChannel) -> None:
    fake.channel().step("Read\nthe " + "x" * 300)
    body = fake.calls[0].body
    assert body["kind"] == "step"
    assert len(body["text"]) == 200
    assert "\n" not in body["text"]


def test_a_scope_request_splits_entities_and_domains(fake: FakeChannel) -> None:
    channel = fake.channel()
    channel.request_ha_scope("Plan the heating.", read=["sensor.outdoor", "weather"])
    assert fake.calls[0].body == {
        "kind": "ha_scope",
        "reason": "Plan the heating.",
        "ha": {
            "read": {"entities": ["sensor.outdoor"], "domains": ["weather"]},
            "control": {"entities": [], "domains": []},
            "services": {"any": False, "allow": []},
        },
    }
    channel.request_ha_scope("x", control=["light.*"], services=["light.turn_on"])
    ha = fake.calls[1].body["ha"]
    assert "level" not in ha
    assert ha["control"] == {"entities": [], "domains": ["light"]}
    assert ha["services"] == {"any": False, "allow": ["light.turn_on"]}
    channel.request_ha_scope("x", control=["light.hall"], any_service=True)
    assert fake.calls[2].body["ha"]["services"] == {"any": True, "allow": []}


def test_the_module_helper_asks_for_any_service(
    fake: FakeChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review L3: the module helper takes ``any_service`` too."""
    monkeypatch.setattr(hagent_machine, "channel", fake.channel)
    hagent_machine.request_ha_scope("x", control=["light.hall"], any_service=True)
    hagent_machine.request_ha_scope("x", control=["light.hall"])
    assert [c.body["ha"]["services"] for c in fake.calls] == [
        {"any": True, "allow": []},
        {"any": False, "allow": []},
    ]


def test_an_item_ends_with_an_ack_or_a_result(fake: FakeChannel) -> None:
    item = _item(fake)
    item.renew(60)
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
    fake.refuse["POST /requests"] = (403, "request_not_allowed")
    with pytest.raises(ChannelError) as err:
        fake.channel().request_ha_scope("x", read=["a.b"])
    assert (err.value.code, err.value.status) == ("request_not_allowed", 403)
    assert not isinstance(err.value, ChannelUnavailableError)
    fake.refuse["GET /self"] = (502, "upstream_error")
    with pytest.raises(ChannelUnavailableError):
        fake.channel().facts()
    fake.down = 1
    with pytest.raises(ChannelUnavailableError, match="no socket yet"):
        fake.channel().post("x")


def test_the_trace_context_goes_with_each_call(
    fake: FakeChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    # A script of a shell command gets the context from its environment.
    monkeypatch.setenv("TRACEPARENT", TRACEPARENT)
    fake.channel().post("z")
    assert fake.calls[-1].traceparent == TRACEPARENT
    monkeypatch.setenv("TRACEPARENT", "bad\nvalue")
    assert traceparent() is None


def test_the_library_works_without_opentelemetry(
    fake: FakeChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trace_module, "HAS_OTEL", False)
    with trace_context(_item(fake)):
        fake.channel().post("x")
    assert fake.calls[-1].traceparent == TRACEPARENT
