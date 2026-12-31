"""The settings of the default agent, from the environment of its unit.

``template.py`` adds the choices of the operator and names the settings that they can
choose."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast, get_args

log = logging.getLogger(__name__)
# How long Anthropic keeps the prompt cache of a chat, or no cache at all.
CacheLifetime = Literal["5m", "1h", "off"]
# The read-only folder that hagent fills: the brief, the skills, the limits.
METADATA = Path("/hagent/run")
# ``AGENTD_HISTORY_TOKENS`` with this value: the agent takes the size from its model.
AUTO = "auto"
# The instructions are a file of this repository, so a change of the agent is
# a commit.
INSTRUCTIONS = Path(__file__).parent / "instructions.md"
# The skills of this template: ``/srv/agent/skills`` in the machine.
SKILLS = Path(__file__).parents[2] / "skills"


def _number[D](env: Mapping[str, str], name: str, default: D) -> int | D:
    """A whole number above 0. The agent can edit its settings, and a wrong value
    must not stop its start."""
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value > 0:
        return value
    log.warning("%s is %r, not a whole number above 0; using %s", name, raw, default)
    return default


@dataclass(frozen=True, slots=True)
class Settings:
    """The settings.

    - ``model``: a model key, or empty for the first allowed model of ``/self``
      (``AGENTD_MODEL``).
    - ``effort``: the reasoning effort (``AGENTD_EFFORT``).
    - ``small_model``: the model key of the quick check of a room
      (``AGENTD_SMALL_MODEL``). Empty: ``models.small_model`` finds one. ``off``:
      no check, so the chat model reads all new messages.
    - ``instructions``: the file of the starter instructions
      (``--instructions``), or ``None`` for none. ``agentd`` gives the main session
      ``instructions.md`` of this package, or the file of ``AGENTD_INSTRUCTIONS``.
      The agent can change it.
    - ``state``: the folder of the chat history and of the ended items.
    - ``metadata``: the directory that the app fills
      (``AGENTD_METADATA``).
    - ``skills``: the folder with the skills of this template.
    - ``workspace``: the folder where a command starts. It is the folder where
      the agent started.
    - ``max_tokens``: the output limit of an Anthropic call
      (``AGENTD_MAX_TOKENS``). Without it, Pydantic AI asks for the
      full output limit of the model, and the channel reserves its cost
      from the budget: more than the default daily budget of 0.50 USD.
    - ``history_tokens``: the size of the chat history that a model call
      gets (``AGENTD_HISTORY_TOKENS``, an estimate in tokens). The
      agent drops the oldest part past it. ``None`` (``auto``):
      ``context.target_tokens`` takes it from the context window of the model.
    - ``cache``: the lifetime of the prompt cache of an Anthropic model
      (``AGENTD_CACHE``: ``1h``, ``5m`` or ``off``). Another value
      counts as the default.
    - ``max_requests`` and ``turn_seconds``: runaway limits of one turn, with all its
      checks and repairs.
    - ``invocation_seconds``: the time limit of an invocation (``--max-time``). The
      deadline of the caller also counts, and the earlier one wins.
    """

    model: str = ""
    effort: str = ""
    small_model: str = ""
    instructions: Path | None = INSTRUCTIONS
    state: Path = Path("/var/lib/agentd")
    metadata: Path = METADATA
    skills: Path = SKILLS
    workspace: Path = field(default_factory=Path.cwd)
    openai_base_url: str = "http://127.0.0.1:3180/llm/openai/v1"
    anthropic_base_url: str = "http://127.0.0.1:3180/llm/anthropic"
    max_tokens: int = 4096
    history_tokens: int | None = None
    cache: CacheLifetime = "1h"
    max_requests: int = 500
    turn_seconds: int = 7200
    invocation_seconds: int | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        base = cls()
        cache = env.get("AGENTD_CACHE", "").strip()
        known = cache in get_args(CacheLifetime)
        return cls(
            model=env.get("AGENTD_MODEL", "").strip(),
            effort=env.get("AGENTD_EFFORT", "").strip(),
            small_model=env.get("AGENTD_SMALL_MODEL", "").strip(),
            instructions=Path(env.get("AGENTD_INSTRUCTIONS") or INSTRUCTIONS),
            state=Path(env.get("AGENTD_STATE", base.state)),
            metadata=Path(env.get("AGENTD_METADATA") or base.metadata),
            openai_base_url=env.get("OPENAI_BASE_URL", base.openai_base_url),
            anthropic_base_url=env.get("ANTHROPIC_BASE_URL", base.anthropic_base_url),
            max_tokens=_number(env, "AGENTD_MAX_TOKENS", base.max_tokens),
            history_tokens=None
            if env.get("AGENTD_HISTORY_TOKENS", "").strip() == AUTO
            else _number(env, "AGENTD_HISTORY_TOKENS", base.history_tokens),
            cache=cast("CacheLifetime", cache) if known else base.cache,
        )
