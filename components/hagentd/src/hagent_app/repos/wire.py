"""The text of a git push: the app reads the command list of a push itself, before
git runs, and writes the answer itself.

Terms:

- **Packet**: a piece of the git protocol. Four hexadecimal digits give its
  length, with these four. ``0000`` is a **flush**: the end of a list.
- **Command**: ``<old ID> <new ID> <ref>``, one change of a ref.
- **Pack**: the file with the new objects. It follows the command list.

A push may do one thing: change one branch. The caller gives the rule for the
branch. Each other push ends here, so git never sees it.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO, Final

ZERO: Final = "0" * 40
HEADS: Final = "refs/heads/"
MAX_BRANCH: Final = 200
# The command list of an allowed push is one short packet.
_MAX_PACKET: Final = 65520
_MAX_BAND: Final = 60_000
_ID = re.compile(r"[0-9a-f]{40}")
# No character that a shell or a terminal reads in its own way: people and agents
# copy the name into a command.
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+/-]*")
_PACK_HEADER: Final = 12


class PushError(Exception):
    """A push that the app refuses. ``ref`` is the ref for the report of git, when
    the app could read it."""

    def __init__(self, message: str, push: Push | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.push = push


@dataclass(frozen=True, slots=True)
class Push:
    """One command. ``objects`` is the number that the pack header names."""

    old: str
    new: str
    ref: str
    capabilities: frozenset[str]
    objects: int = 0

    @property
    def branch(self) -> str:
        return self.ref.removeprefix(HEADS)


def packet(data: bytes) -> bytes:
    return b"%04x" % (len(data) + 4) + data


def name_problem(branch: str) -> str | None:
    """Why the app takes no branch with this name, or ``None``."""
    parts = branch.split("/")
    if (
        not _BRANCH.fullmatch(branch)
        or len(branch) > MAX_BRANCH
        or ".." in branch
        or any(
            not p or p.startswith((".", "-")) or p.endswith((".", ".lock"))
            for p in parts
        )
    ):
        return (
            "a branch name takes a-z, A-Z, 0-9, '_', '-', '.', '+' and '/', at most "
            f"{MAX_BRANCH} characters"
        )
    return None


def _read_packet(body: IO[bytes]) -> bytes | None:
    """The next packet. ``None`` for a flush."""
    head = body.read(4)
    try:
        # int() also takes a sign, a space and an underscore.
        if len(head) != 4 or not head.isalnum():  # noqa: PLR2004
            raise ValueError  # noqa: TRY301 - one refusal
        size = int(head, 16)
    except ValueError:
        msg = "the push has no command list"
        raise PushError(msg) from None
    if size == 0:
        return None
    data = body.read(size - 4) if 4 < size <= _MAX_PACKET else b""  # noqa: PLR2004
    if not data or len(data) != size - 4:
        msg = "the command list is not complete"
        raise PushError(msg)
    return data


def head_size(data: bytes) -> int:
    """How many bytes ``read_push`` needs, as far as ``data`` tells. The caller reads
    more until it has them."""
    size = 0
    for packets in range(2):
        length = data[size : size + 4]
        if len(length) < 4 or not length.isalnum():  # noqa: PLR2004
            return size + 4
        try:
            step = int(length, 16)
        except ValueError:
            return size + 4
        if step == 0:
            # A flush at the start is the try of the sign-in: nothing follows it.
            return size + 4 + (_PACK_HEADER if packets else 1)
        size += min(max(step, 4), _MAX_PACKET)
    return size


def read_push(
    body: IO[bytes], max_objects: int, rule: Callable[[Push], str | None]
) -> Push | None:
    """Read and check the command list and the header of the pack. ``rule`` says why
    the app refuses a change of a branch, or ``None``. ``None``: the list is empty
    (git sends this first to try the sign-in). Raise ``PushError``."""
    first = _read_packet(body)
    if first is None:
        if body.read(1):
            msg = "the push has no command list"
            raise PushError(msg)
        return None
    push = _command(first)
    if _read_packet(body) is not None:
        msg = "push one branch at a time"
        raise PushError(msg, push)
    problem = _problem(push) or rule(push)
    if problem is not None:
        raise PushError(problem, push)
    if push.new == ZERO:
        # A delete has no pack.
        return push
    header = body.read(_PACK_HEADER)
    if len(header) != _PACK_HEADER or header[:4] != b"PACK":
        msg = "the push has no pack"
        raise PushError(msg, push)
    _version, count = struct.unpack(">II", header[4:])
    if count > max_objects:
        msg = f"the push has more than {max_objects} objects"
        raise PushError(msg, push)
    return Push(push.old, push.new, push.ref, push.capabilities, count)


def staged(push: Push, start: bytes, ref: str) -> bytes:
    """``start`` (the bytes until the header of the pack) with a command list of the
    app: make ``ref`` with the commit of the push."""
    pack = start[int(start[:4], 16) + 4 :]
    command = f"{ZERO} {push.new} {ref}\0report-status object-format=sha1"
    return packet(command.encode()) + b"0000" + pack


def _command(line: bytes) -> Push:
    if line.startswith(b"shallow "):
        msg = "the clone has no full history; run 'git fetch --unshallow' first"
        raise PushError(msg)
    command, _, more = line.partition(b"\0")
    try:
        old, new, ref = command.decode("utf-8").rstrip("\n").split(" ", 2)
        capabilities = frozenset(more.decode("utf-8").split())
    except ValueError:
        msg = "the command list is not valid"
        raise PushError(msg) from None
    if not _ID.fullmatch(old) or not _ID.fullmatch(new):
        msg = "hagent takes only SHA-1 object names"
        raise PushError(msg)
    return Push(old, new, ref, capabilities)


def _problem(push: Push) -> str | None:
    if "push-options" in push.capabilities:
        return "hagent takes no push options"
    if any(
        c.startswith("object-format=") and c != "object-format=sha1"
        for c in push.capabilities
    ):
        return "hagent takes only SHA-1 object names"
    if not push.ref.startswith(HEADS):
        return "push a branch; hagent takes no tag and no other ref"
    return None


def _printable(text: str) -> bytes:
    """One line of plain characters: a terminal shows it."""
    return "".join(c if c.isprintable() else " " for c in text).encode()


def report(push: Push, refusal: str | None, note: str = "") -> bytes:
    """The answer to a push: the report of git, and ``note`` for the person."""
    lines = b""
    if push.capabilities & {"report-status", "report-status-v2"}:
        # git compares the name, so a branch that ``name_problem`` takes stays whole.
        ref = _printable(push.ref[: len(HEADS) + MAX_BRANCH])
        lines = packet(b"unpack ok\n") + (
            packet(b"ok " + ref + b"\n")
            if refusal is None
            else packet(b"ng " + ref + b" " + _printable(refusal) + b"\n")
        )
        lines += b"0000"
    if "side-band-64k" not in push.capabilities:
        return lines
    out = b"".join(
        packet(b"\x02" + _printable(line)[:_MAX_BAND] + b"\n")
        for line in note.splitlines()
    )
    if lines:
        out += packet(b"\x01" + lines)
    return out + b"0000"
