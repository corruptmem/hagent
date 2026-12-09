"""The redaction of secret values in the brain files of code agents
(TASK-176).

The brain git of an agent keeps the files of its history folder: the
snapshots, the step events, the tool effect ledger, the run records, the
work log and the steps file (``.hagent/history/<run>/``), and the chat
transcript (``.hagent/chat.jsonl``). These files hold tool results and
model messages. A tool result can hold a secret value, for example a
configuration dump. Each writer of these files replaces each secret value
before it writes, so no secret reaches a brain commit. The transcript of
the chat screen uses the same functions when it reads.

Terms:

- **Secret value**: a value that the app knows and that a response must
  never show: the link secret, the HA access token and each API key
  (``inspect_secrets`` in ``app.py``). The app binds the list once at
  start (``CodeComponent.secrets``). A writer calls it for each write, so
  a key that the operator adds during a run is replaced from the next
  write on.
- **Form**: a text that the redaction replaces for one secret value: the
  value as it is, the value as a JSON string escapes it (with and without
  ASCII escapes), and the value escaped twice (a JSON text inside a JSON
  string). A value with no character to escape has one form.

Rules:

- A value shorter than ``MIN_SECRET_CHARS`` is not replaced: a short value
  would replace common words.
- The redaction works on the parsed value (``redact``), before the writer
  makes its JSON. It replaces longer forms first. A writer that cuts a
  text cuts it after the redaction, so a cut never keeps the start of a
  secret.
- The redaction replaces a form in a dict key too.
- ``SecretRedactor.value`` first looks for the JSON escape of each form in
  the JSON text of the value: a value with no form (the usual case) is
  returned with no walk.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

REDACTED = "[redacted]"
# The shortest secret value that the redaction replaces (as the chat routes).
MIN_SECRET_CHARS = 8


def secret_forms(secrets: Iterable[str]) -> tuple[str, ...]:
    """The texts to replace for ``secrets``: each value of at least
    ``MIN_SECRET_CHARS`` characters as it is, as a JSON string escapes it
    (with and with no ASCII escapes) and escaped twice, longest first."""
    forms: set[str] = set()
    for secret in secrets:
        if len(secret) < MIN_SECRET_CHARS:
            continue
        forms.add(secret)
        for ascii_only in (True, False):
            once = json.dumps(secret, ensure_ascii=ascii_only)[1:-1]
            forms.add(once)
            forms.add(json.dumps(once, ensure_ascii=ascii_only)[1:-1])
    return tuple(sorted(forms, key=lambda f: (-len(f), f)))


def redact(value: Any, forms: Sequence[str]) -> Any:
    """A copy of ``value`` with each form of a secret replaced in each text,
    also in nested dicts and lists."""
    if not forms:
        return value
    if isinstance(value, str):
        for form in forms:
            if form in value:
                value = value.replace(form, REDACTED)
        return value
    if isinstance(value, Mapping):
        return {
            (redact(k, forms) if isinstance(k, str) else k): redact(v, forms)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(v, forms) for v in value]
    return value


def has_form(text: str, forms: Sequence[str]) -> bool:
    """True when ``text`` holds a form of ``forms``."""
    return any(form in text for form in forms)


def _probes(forms: Iterable[str]) -> tuple[str, ...]:
    """The texts that the JSON text of a value holds when a string of the
    value holds a form: the JSON escape of each form. JSON escapes each
    character on its own, so the escape of a form is in the escape of each
    string that holds it."""
    return tuple({json.dumps(f, ensure_ascii=False)[1:-1] for f in forms})


class SecretRedactor:
    """The redaction of one writer. ``secrets`` gives the secret values at
    the time of each call. The forms are made again only when the values
    change. Writers in more than one thread can share a redactor: the cache
    is one tuple, which a thread reads and replaces in one step."""

    def __init__(self, secrets: Callable[[], Iterable[str]] = tuple) -> None:
        self._secrets = secrets
        # The secret values, their forms and the probes of the forms.
        self._cache: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]] = (
            (),
            (),
            (),
        )

    def _now(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The forms and the probes of the secret values now."""
        key = tuple(self._secrets())
        cache = self._cache
        if key != cache[0]:
            forms = secret_forms(key)
            cache = (key, forms, _probes(forms))
            self._cache = cache
        return cache[1], cache[2]

    def forms(self) -> tuple[str, ...]:
        """The forms of the secret values now."""
        return self._now()[0]

    def text(self, text: str) -> str:
        """``text`` with each form replaced."""
        return redact(text, self.forms())  # type: ignore[no-any-return]

    def value(self, value: Any) -> Any:
        """``value`` with each form replaced in each text and each dict key.
        A value whose JSON text holds no probe is returned as it is. A value
        that is not JSON is walked."""
        forms, probes = self._now()
        if not forms:
            return value
        try:
            text = json.dumps(value, ensure_ascii=False)
        except TypeError, ValueError:
            return redact(value, forms)
        if not has_form(text, probes):
            return value
        return redact(value, forms)
