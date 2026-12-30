"""The limits of the end of a question, with a fixed clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hagent_app.machine.messages import MessageError, check_fields

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
CHOICES = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]
TICK = timedelta(microseconds=1)


def _ends(after: timedelta) -> str | None:
    body = {"title": "T", "choices": CHOICES, "expires_at": (NOW + after).isoformat()}
    return check_fields(body, NOW).expires_at


def test_a_question_ends_one_minute_to_thirty_days_from_now() -> None:
    """The app takes 10 seconds less, for the time that the call needs."""
    first, last = timedelta(seconds=50), timedelta(days=30)
    assert _ends(first) and _ends(last)
    for after in (first - TICK, last + TICK, timedelta(0), -first):
        with pytest.raises(MessageError, match="1 minute to 30 days") as err:
            _ends(after)
        assert err.value.code == "bad_request"
