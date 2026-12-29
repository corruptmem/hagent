"""The settings of the default agent, from the environment of its unit."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast, get_args

# How long Anthropic keeps the prompt cache of a chat, or no cache at all.
CacheLifetime = Literal["5m", "1h", "off"]
# The read-only folder that hagent fills: the brief, the skills, the limits.
METADATA = Path("/hagent/run")
# The instructions are a file of this repository, so a change of the agent is
# a commit.
INSTRUCTIONS = Path(__file__).parent / "instructions.md"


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
      (``AGENTD_INSTRUCTIONS``). The default is ``instructions.md`` in
      this package. The agent can change it.
    - ``state``: the folder of the chat history and of the ended items.
    - ``metadata``: the directory that the app fills
      (``AGENTD_METADATA``).
    - ``workspace``: the folder where a command starts. It is the folder where
      the agent started.
    - ``max_tokens``: the output limit of an Anthropic call
      (``AGENTD_MAX_TOKENS``). Without it, Pydantic AI asks for the
      full output limit of the model, and the channel reserves its cost
      from the budget: more than the default daily budget of 0.50 USD.
    - ``history_tokens``: the size of the chat history that a model call
      gets (``AGENTD_HISTORY_TOKENS``, an estimate in tokens). The
      agent drops the oldest part past it.
    - ``cache``: the lifetime of the prompt cache of an Anthropic model
      (``AGENTD_CACHE``: ``1h``, ``5m`` or ``off``). Another value
      counts as the default.
    - ``max_requests`` and ``turn_seconds``: runaway limits of one turn.
    """

    model: str = ""
    effort: str = ""
    small_model: str = ""
    instructions: Path = INSTRUCTIONS
    state: Path = Path("/var/lib/agentd")
    metadata: Path = METADATA
    workspace: Path = field(default_factory=Path.cwd)
    openai_base_url: str = "http://127.0.0.1:3180/llm/openai/v1"
    anthropic_base_url: str = "http://127.0.0.1:3180/llm/anthropic"
    max_tokens: int = 4096
    history_tokens: int = 60_000
    cache: CacheLifetime = "1h"
    max_requests: int = 500
    turn_seconds: int = 7200

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        base = cls()
        cache = env.get("AGENTD_CACHE", "").strip()
        known = cache in get_args(CacheLifetime)
        return cls(
            model=env.get("AGENTD_MODEL", "").strip(),
            effort=env.get("AGENTD_EFFORT", "").strip(),
            small_model=env.get("AGENTD_SMALL_MODEL", "").strip(),
            instructions=Path(env.get("AGENTD_INSTRUCTIONS", base.instructions)),
            state=Path(env.get("AGENTD_STATE", base.state)),
            metadata=Path(env.get("AGENTD_METADATA") or base.metadata),
            openai_base_url=env.get("OPENAI_BASE_URL", base.openai_base_url),
            anthropic_base_url=env.get("ANTHROPIC_BASE_URL", base.anthropic_base_url),
            max_tokens=int(env.get("AGENTD_MAX_TOKENS", base.max_tokens)),
            history_tokens=int(env.get("AGENTD_HISTORY_TOKENS", base.history_tokens)),
            cache=cast("CacheLifetime", cache) if known else base.cache,
        )
