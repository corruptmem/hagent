"""The text of a recorded call between two agents (TASK-268.1).

``read`` makes a stored record of the bytes of one body. The steps have this
order, because each one needs the one before it:

1. Unpack a body with a content encoding, at most ``CAPTURE`` bytes. A packed
   secret would pass the next step.
2. Replace each known secret. A cut first could leave a part of a secret.
3. Read the parts of the A2A messages. JSON that is cut does not parse.
4. Cut the raw text to ``MAX_STORED``.

The agents are not trusted. Each step has a bound, and a body that does not
parse gives a record with no summary.
"""

from __future__ import annotations

import codecs
import json
import zlib
from collections.abc import Iterable, Iterator
from compression import zstd
from dataclasses import dataclass
from typing import Any, Final, Self
from urllib.parse import quote, quote_plus, unquote, unquote_plus

from hagent_app.logredact import MIN_SECRET_LENGTH, REDACTED

# The most bytes of an answer that the app keeps in memory for the record.
CAPTURE: Final = 1024 * 1024
# The most characters of the raw text, and of all text parts together.
MAX_STORED: Final = 64 * 1024
MAX_PARTS: Final = 100
MAX_NAME: Final = 200
MAX_ERROR: Final = 500
FORM: Final = "application/x-www-form-urlencoded"
# A shorter start of a secret at the end of a cut text says nothing.
MIN_START: Final = 4


@dataclass(frozen=True, slots=True)
class Raw:
    """The bytes of one body as they passed. ``size`` counts all of them;
    ``cut`` says that ``data`` has only the first ones."""

    data: bytes
    size: int
    content_type: str | None = None
    encoding: str | None = None
    cut: bool = False
    early: bool = False

    @classmethod
    def start_of(cls, data: bytes, content_type: str | None) -> Self:
        """A whole plain body, of which the record needs only the start."""
        cut = len(data) > CAPTURE
        return cls(data[:CAPTURE], len(data), content_type, cut=cut)


@dataclass(frozen=True, slots=True)
class Stored:
    """What the record keeps of a body."""

    cut: bool = False
    summary: str | None = None
    body: str | None = None


# --------------------------------------------------------------- secrets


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
    for form in secret_forms:
        text = text.replace(form, REDACTED)
    return text


def plain_url_text(text: str, secret_forms: list[str]) -> str:
    """The readable form of an encoded path, query or form body, with no known
    secret. A program can encode any character, so only the decoded text shows
    each secret. ``+`` is a space or a plus: both readings must be clean."""
    clean = scrub(unquote(text), secret_forms)
    spaced = unquote_plus(text)
    hidden = scrub(spaced, secret_forms)
    if hidden == spaced:
        return clean
    if clean in (unquote(text), hidden):
        return hidden
    # Each reading shows a secret that the other one hides.
    return REDACTED


def without_start(text: str, secret_forms: Iterable[str]) -> str:
    """The text of a body that broke off, with no start of a secret at its
    end."""
    longest = max(
        (
            size
            for form in secret_forms
            for size in range(MIN_START, min(len(form), len(text) + 1))
            if text.endswith(form[:size])
        ),
        default=0,
    )
    return text[: len(text) - longest]


# ---------------------------------------------------------------- unpack


def _unpack(raw: Raw) -> tuple[bytes, bool] | None:
    """The plain bytes and True when they are above the limit, or ``None`` for
    an encoding that the app does not read."""
    encoding = (raw.encoding or "identity").strip().lower()
    if encoding == "identity":
        return raw.data, raw.cut
    try:
        if encoding == "zstd":
            unzstd = zstd.ZstdDecompressor()
            data = unzstd.decompress(raw.data, CAPTURE)
            return data, raw.cut or not (unzstd.eof or raw.early)
        if encoding in {"gzip", "x-gzip", "deflate"}:
            # 32: read the gzip or the zlib header.
            unzip = zlib.decompressobj(zlib.MAX_WBITS | 32)
            data = unzip.decompress(raw.data, CAPTURE)
            return data, raw.cut or not (unzip.eof or raw.early)
    except zlib.error, zstd.ZstdError:
        return None
    return None


def _text(data: bytes) -> str | None:
    """The text of UTF-8 bytes, or ``None``. The last character can be cut."""
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(data)
    except UnicodeDecodeError:
        return None


# ----------------------------------------------------------------- parts


def _short(value: Any, limit: int = MAX_NAME) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _part(part: Any) -> dict[str, Any] | None:
    """One part of a message (A2A 1.0: ``text``, ``raw``, ``url`` or
    ``data``). A part with no text keeps its name, type and size only."""
    if not isinstance(part, dict):
        return None
    text = part.get("text")
    if isinstance(text, str):
        return {"text": text} if text else None
    kind = "other"
    size: int | None = None
    raw = part.get("raw")
    if isinstance(raw, str):
        kind, size = "file", len(raw.rstrip("=")) * 3 // 4
    elif isinstance(part.get("url"), str):
        kind = "link"
    elif "data" in part:
        kind, size = "data", len(json.dumps(part["data"]))
    return {
        "kind": kind,
        "name": _short(part.get("filename")),
        "type": _short(part.get("mediaType")),
        "size": size,
    }


def _parts(holder: Any) -> list[dict[str, Any]]:
    found = holder.get("parts") if isinstance(holder, dict) else None
    if not isinstance(found, list):
        return []
    return [p for p in map(_part, found) if p is not None]


class _Reader:
    """Collects the parts of the events of one body. An artifact that comes
    again replaces the one before it, so a stream shows each text once."""

    def __init__(self) -> None:
        self.blocks: dict[str, list[dict[str, Any]]] = {}
        self.task_id: str | None = None
        self.state: str | None = None
        self.error: str | None = None
        self.found = False

    def _message(self, message: Any) -> None:
        parts = _parts(message)
        if parts:
            key = _short(message.get("messageId")) or json.dumps(parts)
            self.blocks[f"m:{key}"] = parts

    def _artifact(self, artifact: Any, *, append: bool = False) -> None:
        if not isinstance(artifact, dict):
            return
        key = f"a:{_short(artifact.get('artifactId')) or len(self.blocks)}"
        parts = _parts(artifact)
        before = self.blocks.get(key) if append else None
        if before is None:
            self.blocks[key] = parts
            return
        for part in parts:
            # The chunks of one text are one text again.
            if "text" in part and before and "text" in before[-1]:
                before[-1] = {"text": before[-1]["text"] + part["text"]}
            else:
                before.append(part)

    def _status(self, status: Any) -> None:
        if isinstance(status, dict):
            self.state = _short(status.get("state"), 64) or self.state
            self._message(status.get("message"))

    def _task(self, task: dict[str, Any]) -> None:
        self.task_id = _short(task.get("id")) or self.task_id
        self._status(task.get("status"))
        artifacts = task.get("artifacts")
        for artifact in artifacts if isinstance(artifacts, list) else ():
            self._artifact(artifact)

    def event(self, value: Any) -> None:
        """A request, an answer, an error or one event of a stream."""
        if not isinstance(value, dict):
            return
        known = True
        if isinstance(error := value.get("error"), dict):
            self.error = _short(error.get("message"), MAX_ERROR)
        elif isinstance(task := value.get("task"), dict):
            self._task(task)
        elif "message" in value:
            self._message(value["message"])
        elif isinstance(update := value.get("statusUpdate"), dict):
            self.task_id = _short(update.get("taskId")) or self.task_id
            self._status(update.get("status"))
        elif isinstance(update := value.get("artifactUpdate"), dict):
            self.task_id = _short(update.get("taskId")) or self.task_id
            self._artifact(update.get("artifact"), append=update.get("append") is True)
        elif "id" in value and "status" in value:
            # GetTask and CancelTask answer with the task itself.
            self._task(value)
        else:
            known = False
        self.found = self.found or known

    def summary(self, secret_forms: list[str]) -> tuple[dict[str, Any], bool]:
        """The bounded summary, with each secret replaced again, and True when
        there was one. The scrub of the raw text does not see a secret behind
        a JSON escape, or in two events of a stream."""
        hidden = False

        def clean_text(text: str) -> str:
            nonlocal hidden
            clean = scrub(text, secret_forms)
            hidden = hidden or clean != text
            return clean

        parts: list[dict[str, Any]] = []
        left, cut = MAX_STORED, False
        for part in (p for block in self.blocks.values() for p in block):
            if len(parts) == MAX_PARTS or left <= 0:
                cut = True
                break
            clean = {
                k: clean_text(v) if isinstance(v, str) else v for k, v in part.items()
            }
            if "text" in clean:
                cut = cut or len(clean["text"]) > left
                clean["text"] = clean["text"][:left]
                left -= len(clean["text"])
            parts.append(clean)
        found = {
            "parts": parts,
            "cut": cut,
            "task_id": self.task_id and clean_text(self.task_id),
            "state": self.state and clean_text(self.state),
            "error": self.error and clean_text(self.error),
        }
        return found, hidden


def _events(text: str) -> Iterator[Any]:
    """The JSON values of a body: one, or each ``data`` of an SSE stream. A
    value that does not parse is left out."""
    try:
        yield json.loads(text)
    except ValueError:
        pass
    else:
        return
    for block in text.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(
            line[5:].removeprefix(" ")
            for line in block.split("\n")
            if line.startswith("data:")
        )
        if data:
            try:
                yield json.loads(data)
            except ValueError:
                continue


def read(raw: Raw, secrets: Iterable[str], *, a2a: bool = True) -> Stored:
    """The record of a body. It is CPU work: run it off the event loop. Without
    ``a2a``, the body is of an API call: it has no summary."""
    secret_forms = forms(secrets)
    plain = _unpack(raw)
    text = None if plain is None else _text(plain[0])
    if plain is None or text is None:
        return Stored(cut=raw.cut)
    cut = plain[1]
    text = scrub(text, secret_forms)
    if (raw.content_type or "").lower().startswith(FORM) and (
        REDACTED in (decoded := plain_url_text(text, secret_forms))
    ):
        text = decoded
    if cut or raw.early:
        text = without_start(text, secret_forms)
    reader = _Reader()
    hidden = False
    try:
        for value in _events(text):
            reader.event(value)
            # A secret behind JSON escapes, for example "\u0061".
            shown = json.dumps(value, ensure_ascii=False)
            hidden = hidden or scrub(shown, secret_forms) != shown
        found, split = reader.summary(secret_forms)
        summary = json.dumps(found) if reader.found and a2a else None
        hidden = hidden or split
    except RecursionError:
        # No message is that deep, and the check for secrets did not end.
        summary, hidden = None, True
    if hidden:
        # The raw text still holds the secret.
        return Stored(cut=cut, summary=summary)
    return Stored(cut or len(text) > MAX_STORED, summary, text[:MAX_STORED])
