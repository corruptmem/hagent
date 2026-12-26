"""The restricted pattern of a text input (TASK-272).

An agent is not trusted, and HA Core runs the pattern of a text entity in its
event loop. Python has no time limit for a pattern, and a normal pattern can take
exponential time. So the app permits a small grammar with a bounded cost:

- an **item** is a literal character, an escape (``\\d``, ``\\w``, ``\\s`` or a
  backslash before punctuation), a character class ``[...]``, or ``.``;
- a **quantifier** follows one item: ``?``, ``*``, ``+``, ``{m}`` or ``{m,n}``;
- no groups, no alternation, no anchors and no flags. The match always covers the
  full text.

A quantifier is **open** when it permits more than one count, also ``?``. At most
two quantifiers are open: then the match tries at most n * n splits of a text of
n characters. A row of ``?`` has no such bound.
"""

from __future__ import annotations

import re
import string
import warnings

MAX_PATTERN_CHARS = 100
MAX_OPEN = 2
# The longest text of HA.
MAX_REPEAT = 255
_META = frozenset("()|^$*+?{}[]\\")
_ESCAPES = frozenset("dws") | frozenset(string.punctuation)
# Python can give these another meaning in a character class later. The integration
# refuses them too.
_SET_OPERATION = re.compile(r"--|&&|\|\||~~")
_REPEAT = re.compile(r"\{([0-9]{1,3})(?:,([0-9]{1,3}))?\}")


def _escape(pattern: str, at: int) -> int:
    """The end of the escape at ``at``."""
    if at + 1 >= len(pattern) or pattern[at + 1] not in _ESCAPES:
        msg = "the pattern permits only \\d, \\w, \\s and escaped punctuation"
        raise ValueError(msg)
    return at + 2


def _class(pattern: str, at: int) -> int:
    """The end of the character class at ``at``."""
    at += 1
    if pattern[at : at + 1] == "^":
        at += 1
    start = at
    while at < len(pattern) and pattern[at] != "]":
        if pattern[at] == "[":
            msg = "the pattern needs \\[ for a bracket in a character class"
            raise ValueError(msg)
        at = _escape(pattern, at) if pattern[at] == "\\" else at + 1
    if at >= len(pattern) or at == start:
        msg = "the pattern has a character class that is empty or has no end"
        raise ValueError(msg)
    if found := _SET_OPERATION.search(pattern, start, at):
        msg = f"the pattern does not permit {found[0]} in a character class"
        raise ValueError(msg)
    return at + 1


def _quantifier(pattern: str, at: int) -> tuple[int, bool]:
    """The end of the quantifier at ``at``, if there is one, and true when it is
    open."""
    char = pattern[at : at + 1]
    if char in {"?", "*", "+"}:
        return at + 1, True
    if char != "{":
        return at, False
    found = _REPEAT.match(pattern, at)
    if found is None:
        msg = "the pattern permits only {m} and {m,n} in braces"
        raise ValueError(msg)
    low = int(found[1])
    high = low if found[2] is None else int(found[2])
    if not low <= high <= MAX_REPEAT or high == 0:
        msg = f"a count of the pattern is from 1 to {MAX_REPEAT}, the lower one first"
        raise ValueError(msg)
    return found.end(), low != high


def check_pattern(pattern: str) -> str:
    """Return ``pattern``. Raise ``ValueError`` when it is not in the grammar."""
    if not 1 <= len(pattern) <= MAX_PATTERN_CHARS:
        msg = f"the pattern has 1 to {MAX_PATTERN_CHARS} characters"
        raise ValueError(msg)
    at = opened = 0
    while at < len(pattern):
        char = pattern[at]
        if char == "\\":
            at = _escape(pattern, at)
        elif char == "[":
            at = _class(pattern, at)
        elif char in _META:
            msg = (
                f"the pattern does not permit {char!r} here: no groups, no "
                "alternatives, no anchors (the match covers the full text) and one "
                f"quantifier for each item; write \\{char} for the character"
            )
            raise ValueError(msg)
        else:
            at += 1
        at, is_open = _quantifier(pattern, at)
        opened += is_open
    if opened > MAX_OPEN:
        msg = f"the pattern has at most {MAX_OPEN} of ?, *, + and {{m,n}}"
        raise ValueError(msg)
    try:
        with warnings.catch_warnings():
            # A set operation such as ``--`` can get another meaning later.
            warnings.simplefilter("error")
            re.compile(pattern)
    except (re.error, Warning) as err:
        msg = f"the pattern is not valid: {err}"
        raise ValueError(msg) from None
    return pattern


def matches(pattern: str, text: str) -> bool:
    """True when the checked ``pattern`` covers the full ``text``."""
    return re.fullmatch(pattern, text) is not None
