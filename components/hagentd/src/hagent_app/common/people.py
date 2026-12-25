"""The person behind a request (TASK-267.2).

A **person** is an HA user who signed in to the UI. The login puts the person
of the session on the request, and ``person_of`` reads it. No other source
makes a ``Person``: a body and a caller of the integration cannot.

A record keeps the name next to the ID, so it still has the name after HA
removed the user. The person chooses the name, so the name is data:
``clean_name`` gives it one line and drops each invisible character.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from aiohttp import web

MAX_NAME: Final = 100


@dataclass(frozen=True, slots=True)
class Person:
    """The HA user who signed in."""

    id: str
    name: str


PERSON: Final = web.RequestKey("person", Person)


def person_of(request: web.Request) -> Person | None:
    """The person who sent the request. ``None`` when the login is off."""
    return request.get(PERSON)


def clean_name(name: object, user_id: str) -> str:
    """The name on one line, with no control, format or direction character,
    at most ``MAX_NAME`` characters. A name with nothing left is the ID."""
    text = "".join(
        # C: control, format (direction, zero width), surrogate, private,
        # unassigned. Z: each kind of space and line end.
        " " if (kind := unicodedata.category(c))[0] == "Z" or kind == "Cc" else c
        for c in (name if isinstance(name, str) else "")
        if unicodedata.category(c) not in ("Cf", "Cs", "Co", "Cn")
    )
    return " ".join(text.split())[:MAX_NAME].rstrip() or user_id


def person_fields(person: Person | None) -> dict[str, str | None]:
    """``user_id`` and ``user_name`` of a record. Both are ``None`` when the
    login is off."""
    if person is None:
        return {"user_id": None, "user_name": None}
    return {"user_id": person.id, "user_name": person.name}


def stored_fields(record: Any) -> dict[str, Any]:
    """``user_id`` and ``user_name`` of a stored JSON record. An old record
    has no name."""
    found = record if isinstance(record, Mapping) else {}
    return {"user_id": found.get("user_id"), "user_name": found.get("user_name")}
