"""The settings of the default agent, from the environment of its unit."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast, get_args

# How long Anthropic keeps the prompt cache of a chat, or no cache at all.
CacheLifetime = Literal["5m", "1h", "off"]
# The metadata directory, and the one of the layout before TASK-256. A
# machine of an older image uses the old one until its next start. Remove
# it when no machine has the old layout.
METADATA = Path("/hagent/run")
OLD_METADATA = Path("/hagent")


def metadata_dir(new: Path = METADATA, old: Path = OLD_METADATA) -> Path:
    """``new``, or ``old`` when only ``old`` holds the brief."""
    if not new.is_dir() and (old / "brief.md").exists():
        return old
    return new


@dataclass(frozen=True, slots=True)
class Settings:
    """The settings.

    - ``model``: a model key, or empty for the chat model of ``/self``
      (``HAGENT_AGENT_MODEL``).
    - ``instructions``: the file of the starter instructions. The agent
      can change it. Without the file, the packaged text applies.
    - ``state``: the folder of the chat history and of the ended items.
    - ``metadata``: the directory that the app fills (section 3.6):
      ``/hagent/run``, or ``/hagent`` in a machine of the layout before
      TASK-256 (``HAGENT_AGENT_METADATA``).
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
    instructions: Path = Path("/etc/hagent-agent/instructions.md")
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
            metadata=Path(env.get("HAGENT_AGENT_METADATA") or metadata_dir()),
            openai_base_url=env.get("OPENAI_BASE_URL", base.openai_base_url),
            anthropic_base_url=env.get("ANTHROPIC_BASE_URL", base.anthropic_base_url),
            max_tokens=int(env.get("HAGENT_AGENT_MAX_TOKENS", base.max_tokens)),
            history_tokens=int(
                env.get("HAGENT_AGENT_HISTORY_TOKENS", base.history_tokens)
            ),
            cache=cast("CacheLifetime", cache) if known else base.cache,
        )
