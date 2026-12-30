"""The provider tools that the operator permits for one agent (TASK-293.5).

A **provider tool** is work that the model provider does in a model call, on its own
machines. The program of the agent does not see it, and the egress proxy does not
either. The definition field ``machine.provider_tools`` has the kinds that the agent
can use. It is empty by default:

- ``web_search``: the web search of the provider. It has a fee for each search
  (``prices.MOST_SEARCH_USD``), so the relay sets a limit in the request
  (``json_fields.MAX_SEARCHES``).
- ``mcp``: a remote MCP server that the provider connects to. OpenAI documents no fee
  for it, and the price list of Anthropic has none.
- ``media_url``: media that the provider loads from a URL.

The last two also need the host on the egress list, with port 443. The provider makes
the connection, so the rules of the egress proxy for addresses do not apply.

Each other provider tool stays closed for each agent: the app does not know its price,
or cannot count its use.

Sources (read 2026-12-30): the pricing pages of OpenAI, Anthropic and OpenRouter, and
their pages about the web search and remote MCP servers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from hagent_app.common.egress_hosts import Entry, HostError, covers, parse_host
from hagent_app.json_fields import TOOLSET, Finding, is_web_search, text

type ProviderTool = Literal["web_search", "mcp", "media_url"]

_PORT = 443
# The kind that permits a finding.
_NEEDS = {"mcp": "mcp", "url": "media_url"}
# A tool of the request itself. The limit of the searches covers only these.
_TOP = re.compile(r"tools\[\d+\]|tool_choice")
# OpenAI bills the results of a search as a fixed count of tokens for these models. Its
# documents do not say that the usage of the answer has them.
_FIXED = re.compile(r"gpt-4(?:o|\.1)-mini(?:-\d{4}-\d{2}-\d{2})?")


@dataclass(frozen=True, slots=True)
class ProviderAccess:
    """What the definition of one agent permits."""

    tools: frozenset[str] = frozenset()
    egress: tuple[Entry, ...] = ()


def _needs(finding: Finding, form: str, model: str) -> str | None:
    """The kind that permits ``finding``, or ``None`` when nothing does."""
    kind, where, value = finding
    provider = form.partition("/")[0]
    if kind == "tool" and _TOP.fullmatch(where):
        if is_web_search(form, value):
            fixed = provider == "openai" and _FIXED.fullmatch(model)
            return None if fixed else "web_search"
        # ``tool_choice`` names a server of ``tools``.
        named = where == "tool_choice" and value == "mcp" and provider == "openai"
        return "mcp" if named else None
    if kind == "mcp" and provider == "openrouter":
        return None
    return _NEEDS.get(kind)


def _reached(host: str, egress: Sequence[Entry]) -> bool:
    try:
        return covers(egress, parse_host(host), _PORT)
    except HostError:
        return False


def problem(
    findings: Sequence[Finding], form: str, model: str, access: ProviderAccess
) -> str | None:
    """The refusal for the first finding that ``access`` does not permit, or
    ``None``. ``form`` is the provider and the API family."""
    for finding in findings:
        kind, where, host = finding
        needed = _needs(finding, form, model)
        if needed is None:
            return text(finding)
        if needed not in access.tools:
            return (
                f"{text(finding)}. The operator can permit it for this agent: the"
                f" provider tool {needed!r} in the permissions"
            )
        if kind == "tool" or host == TOOLSET:
            continue
        if not host:
            return (
                f"the field {where!r} needs a URL with https, a plain host name and"
                " the port 443, and no other place of the server"
            )
        if not _reached(host, access.egress):
            return (
                f"the field {where!r} names the host {host}, and the egress list of"
                f" the agent does not have {host}:{_PORT}"
            )
    return None
