"""The settings of the default agent, from the environment of its unit."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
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

    - ``model``: a model key, or empty for the chat model of ``/self``
      (``HAGENT_AGENT_MODEL``).
    - ``instructions``: the file of the starter instructions
      (``HAGENT_AGENT_INSTRUCTIONS``). The default is ``instructions.md`` in
      this package. The agent can change it.
    - ``state``: the folder of the chat history and of the ended items.
    - ``metadata``: the directory that the app fills
      (``HAGENT_AGENT_METADATA``).
    - ``max_tokens``: the output limit of an Anthropic call
      (``HAGENT_AGENT_MAX_TOKENS``). Without it, Pydantic AI asks for the
      full output limit of the model, and the channel reserves its cost
      from the budget: more than the default daily budget of 0.50 USD.
    - ``history_tokens``: the size of the chat history that a model call
      gets (``HAGENT_AGENT_HISTORY_TOKENS``, an estimate in tokens). The
      agent drops the oldest part past it.
    - ``cache``: the lifetime of the prompt cache of an Anthropic model
      (``HAGENT_AGENT_CACHE``: ``1h``, ``5m`` or ``off``). Another value
      counts as the default.
    - ``max_requests`` and ``turn_seconds``: runaway limits of one turn.
    """

    model: str = ""
    instructions: Path = INSTRUCTIONS
    state: Path = Path("/var/lib/hagent-agent")
    metadata: Path = METADATA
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
        cache = env.get("HAGENT_AGENT_CACHE", "").strip()
        known = cache in get_args(CacheLifetime)
        return cls(
            model=env.get("HAGENT_AGENT_MODEL", "").strip(),
            instructions=Path(env.get("HAGENT_AGENT_INSTRUCTIONS", base.instructions)),
            state=Path(env.get("HAGENT_AGENT_STATE", base.state)),
            metadata=Path(env.get("HAGENT_AGENT_METADATA") or base.metadata),
            openai_base_url=env.get("OPENAI_BASE_URL", base.openai_base_url),
            anthropic_base_url=env.get("ANTHROPIC_BASE_URL", base.anthropic_base_url),
            max_tokens=int(env.get("HAGENT_AGENT_MAX_TOKENS", base.max_tokens)),
            history_tokens=int(
                env.get("HAGENT_AGENT_HISTORY_TOKENS", base.history_tokens)
            ),
            cache=cast("CacheLifetime", cache) if known else base.cache,
        )
