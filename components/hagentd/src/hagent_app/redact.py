"""The one filter for the secrets that the app knows (TASK-292.32).

The app knows these values: the HA token, the API keys, the link secret, and the
keys of GitHub and Web Push. A text of an agent can hold one of them. Each route
and each record that shows such a text calls this module.

A value that is shorter than ``MIN_SECRET_LENGTH`` is no secret. It also occurs
in normal text, for example in an ID or a field name of a JSON answer. So its
replacement would break the answer, and it would hide nothing.

``scheduler/redact.py`` is another filter: it finds the old approval IDs by their
form.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, Final
from urllib.parse import quote, quote_plus

from hagent_app import json_text

REDACTED: Final = "[redacted]"
MIN_SECRET_LENGTH: Final = 8
# The secrets of a connected program (``outside/access.py``). The app stores only
# their hashes, so the form finds them.
PROGRAM_SECRET: Final = re.compile(r"hagent_(?:at|rt|pat)_[A-Za-z0-9_-]+")


_JSON_STRING = re.compile(rb'"[^"\\]*+(?:\\.[^"\\]*+)*+"', re.DOTALL)


def forms(secrets: Iterable[str]) -> list[str]:
    """Each form of each secret in a text: as it is, in a JSON string with and
    without ASCII escapes, and in a URL. The longest is first, so that no short
    secret breaks a longer one."""
    found = {
        form
        for s in secrets
        if len(s) >= MIN_SECRET_LENGTH
        for form in (
            s,
            json.dumps(s)[1:-1],
            json.dumps(s, ensure_ascii=False)[1:-1],
            quote(s, safe=""),
            quote_plus(s),
        )
    }
    return sorted(found, key=len, reverse=True)


def scrub(text: str, secret_forms: Iterable[str]) -> str:
    """``text`` with no known secret. ``secret_forms`` comes from ``forms``: one
    call of it can serve many texts."""
    for form in secret_forms:
        text = text.replace(form, REDACTED)
    return text


def scrub_json(data: bytes, secret_forms: Iterable[str]) -> bytes:
    """The UTF-8 bytes of a JSON text, with no known secret in its strings. The
    result is JSON again: a number, a name such as ``true`` and the quotes of a
    string stay, also when a secret has the same characters.

    A trace can hold many MiB. So only a text with a secret in it needs a second
    look, and only its strings with a secret are decoded."""
    shown = list(secret_forms)
    # A string of the JSON text holds each form once more in its JSON form.
    written = {
        text.encode("utf-8", "replace")
        for form in shown
        for text in (
            form,
            json.dumps(form)[1:-1],
            json.dumps(form, ensure_ascii=False)[1:-1],
        )
    }
    if not any(text in data for text in written):
        return data

    def cleaned(match: re.Match[bytes]) -> bytes:
        found = match[0]
        if not any(text in found for text in written):
            return found
        try:
            text = json.loads(found.decode("utf-8", "replace"), strict=False)
        except ValueError:
            return json.dumps(REDACTED).encode()
        shorter = scrub(text, shown)
        return found if shorter == text else json.dumps(shorter).encode()

    return _JSON_STRING.sub(cleaned, data)


def clean(text: str, secrets: Iterable[str]) -> str:
    """``text`` with no known secret."""
    return scrub(text, forms(secrets))


def dumps_clean(data: Any, secrets: Iterable[str]) -> str:
    """The JSON text of ``data`` with no known secret. It is ASCII, because a
    text of an agent can hold half of a character that UTF-8 cannot write."""
    text = json_text.dumps(data, default=str)
    return scrub_json(text.encode(), forms(secrets)).decode()
