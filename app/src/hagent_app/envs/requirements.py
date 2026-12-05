"""The rules of one requirement of an agent environment (TASK-66.9.2,
TASK-159).

A code agent changes ``[project].dependencies`` of ``env/pyproject.toml``
(``code/guard_apply.py``). Each new entry must be a package name and an
optional PEP 440 version specifier. These rules refuse:

- a URL, a marker or an extra;
- the packages ``pip`` and ``uv``: the environment must not hold them
  (``envs/builder.py``);
- the client library ``hagent``: the app sets its version
  (design-code-first 10.3).

An error text names the entry by its position, never by its text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from hagent_app.envs.files import normalize

MAX_NAME_CHARS = 100
MAX_SPECIFIER_CHARS = 200
# Packages that the environment must not hold (``envs/builder.py``).
REFUSED_PACKAGES = frozenset({"pip", "uv"})
# Packages that the app installs itself: the client library of code agents.
APP_PACKAGES = frozenset({"hagent"})
# The packages whose entries belong to the app: an agent may not add,
# remove or change an entry of these names (TASK-159).
RESERVED_PACKAGES = REFUSED_PACKAGES | APP_PACKAGES
# PEP 508 name.
PACKAGE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# PEP 440 version specifiers, comma-separated: no URL, no marker, no extra.
_CLAUSE = r"(?:===|~=|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+"
SPECIFIER = re.compile(rf"\s*{_CLAUSE}\s*(?:,\s*{_CLAUSE}\s*)*")
_REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(.*)", re.DOTALL)


class RequirementError(ValueError):
    """A requirement that the app cannot accept. ``problems`` lists each
    reason, as short texts for the agent."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class Package:
    """One requirement: a normalized name and a PEP 440 version specifier,
    or the empty text for any version."""

    name: str
    specifier: str

    @property
    def requirement(self) -> str:
        """The PEP 508 requirement: the name and the specifier."""
        return f"{self.name}{self.specifier}"


def _invalid(text: str) -> RequirementError:
    return RequirementError([text])


def requirement_name(text: str) -> str:
    """The normalized package name at the start of the entry ``text``. The
    function does not check the rest of the entry."""
    text = text.strip()
    end = 0
    while end < len(text) and (text[end].isalnum() or text[end] in "._-"):
        end += 1
    return normalize(text[:end])


def reserved_entries(entries: list[str]) -> list[str]:
    """The entries of ``RESERVED_PACKAGES`` in ``entries``, stripped and
    sorted."""
    return sorted(
        e.strip() for e in entries if requirement_name(e) in RESERVED_PACKAGES
    )


def parse_requirement(index: int, text: str) -> Package:
    """One entry of ``[project].dependencies``. Raise ``RequirementError``."""
    where = f"dependency {index + 1}"
    match = _REQUIREMENT.fullmatch(text.strip())
    if match is None:
        msg = f"{where} must be a package name and a specifier"
        raise _invalid(msg)
    name, specifier = match.group(1), match.group(2)
    if not PACKAGE_NAME.fullmatch(name) or len(name) > MAX_NAME_CHARS:
        msg = f"{where}: name must be a package name"
        raise _invalid(msg)
    if normalize(name) in REFUSED_PACKAGES:
        msg = f"{where}: the environment must not hold {normalize(name)}"
        raise _invalid(msg)
    if normalize(name) in APP_PACKAGES:
        msg = (
            f"{where}: {normalize(name)} is the client library of the app; "
            "the app sets its version"
        )
        raise _invalid(msg)
    if len(specifier) > MAX_SPECIFIER_CHARS:
        msg = f"{where}: the specifier is too long"
        raise _invalid(msg)
    specifier = specifier.strip()
    if specifier and not SPECIFIER.fullmatch(specifier):
        msg = (
            f"{where}: specifier must be version clauses such as '>=1.2,<2' "
            "(no URL, no marker, no extra)"
        )
        raise _invalid(msg)
    return Package(normalize(name), re.sub(r"\s+", "", specifier))
