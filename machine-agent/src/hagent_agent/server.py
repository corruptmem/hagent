"""The AG-UI server of the default agent.

- The app starts each run with a POST of a ``RunAgentInput`` to the
  ``agui`` port (design-machine section 7.1). Pydantic AI serves it with
  ``AGUIAdapter``.
- The model comes from ``HAGENT_AGENT_MODEL``, else from the first model
  of ``GET /self``. A model key that starts with ``anthropic/`` uses the
  Anthropic API of the channel, each other key the OpenAI API.
- At each start the agent declares its port through ``PUT /ports/chat``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import httpx2
import uvicorn
from pydantic_ai import Agent, Tool
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.run import AgentRunResult
from pydantic_ai.settings import ModelSettings
from pydantic_ai.ui.ag_ui import AGUIAdapter
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from hagent_agent import channel, shell
from hagent_agent.history import History

log = logging.getLogger("hagent_agent")

PORT_NAME = "chat"


@dataclass(frozen=True, slots=True)
class Settings:
    """The settings of the agent, from the environment of its unit.

    - ``port``: the loopback port of the AG-UI server
      (``HAGENT_AGENT_PORT``, default 8700).
    - ``model``: a model key, or empty for the first model of ``/self``
      (``HAGENT_AGENT_MODEL``).
    - ``instructions``: the file of the starter instructions. The agent
      can change it. Without the file, the packaged text applies.
    - ``state``: the folder of the chat history.
    - ``max_tokens``: the output limit of an Anthropic call
      (``HAGENT_AGENT_MAX_TOKENS``). Without it, Pydantic AI asks for the
      full output limit of the model, and the channel reserves its cost
      from the budget: more than the default daily budget of 0.50 USD.
    """

    port: int = 8700
    model: str = ""
    instructions: Path = Path("/etc/hagent-agent/instructions.md")
    state: Path = Path("/var/lib/hagent-agent")
    openai_base_url: str = "http://127.0.0.1:3180/llm/openai/v1"
    anthropic_base_url: str = "http://127.0.0.1:3180/llm/anthropic"
    socket: str = channel.SOCKET
    max_tokens: int = 4096

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        base = cls()
        return cls(
            port=int(env.get("HAGENT_AGENT_PORT", base.port)),
            model=env.get("HAGENT_AGENT_MODEL", "").strip(),
            instructions=Path(env.get("HAGENT_AGENT_INSTRUCTIONS", base.instructions)),
            state=Path(env.get("HAGENT_AGENT_STATE", base.state)),
            openai_base_url=env.get("OPENAI_BASE_URL", base.openai_base_url),
            anthropic_base_url=env.get("ANTHROPIC_BASE_URL", base.anthropic_base_url),
            socket=env.get("HAGENT_SOCKET", base.socket),
            max_tokens=int(env.get("HAGENT_AGENT_MAX_TOKENS", base.max_tokens)),
        )


def build_model(key: str, settings: Settings) -> Model:
    """The Pydantic AI model of ``key`` on the channel. The key is a dummy
    value: the channel adds the key of the app."""
    if key.startswith("anthropic/"):
        return AnthropicModel(
            key,
            provider=AnthropicProvider(
                base_url=settings.anthropic_base_url, api_key="hagent"
            ),
            settings=ModelSettings(max_tokens=settings.max_tokens),
        )
    return OpenAIChatModel(
        key,
        provider=OpenAIProvider(base_url=settings.openai_base_url, api_key="hagent"),
    )


def starter_instructions(path: Path) -> str:
    """The starter instructions: the file in the machine, else the
    packaged text."""
    try:
        return path.read_text()
    except OSError:
        return resources.files("hagent_agent").joinpath("instructions.md").read_text()


async def run_shell(command: str, timeout_seconds: int = shell.DEFAULT_TIMEOUT) -> str:
    """Run a shell command in this machine as root, with `bash -lc`.

    Args:
        command: The command line.
        timeout_seconds: The time limit, at most 600 s.

    Returns:
        The exit code, stdout and stderr. Output past 16 KiB is cut.
    """
    return await shell.run(command, timeout_seconds)


def build_agent(settings: Settings) -> Agent[None, str]:
    agent: Agent[None, str] = Agent(
        name="hagent-agent",
        tools=[Tool(run_shell, name="shell")],
    )

    @agent.instructions
    def _starter() -> str:
        return starter_instructions(settings.instructions)

    return agent


class Server:
    """The AG-UI server and its state."""

    def __init__(
        self,
        settings: Settings,
        *,
        http: httpx2.AsyncClient | None = None,
        agent: Agent[None, str] | None = None,
        models: Callable[[str], Model] | None = None,
    ) -> None:
        self.settings = settings
        self.http = http or channel.client(settings.socket)
        self.agent = agent or build_agent(settings)
        self._models = models or (lambda key: build_model(key, settings))
        self.history = History(settings.state / "threads")
        self._declare: asyncio.Task[None] | None = None

    async def _facts(self) -> dict[str, Any]:
        try:
            return await channel.facts(self.http)
        except (httpx2.HTTPError, ValueError, TypeError) as err:
            log.warning("GET /self failed: %s", err)
            return {}

    def model_key(self, facts: Mapping[str, Any]) -> tuple[str, str]:
        """The model key of a run, and the cause when there is none.

        ``HAGENT_AGENT_MODEL`` wins. Else the agent uses only the chat
        model of ``GET /self``. It never falls back to another model: the
        operator chose the chat model (TASK-210.12)."""
        if self.settings.model:
            return self.settings.model, ""
        if not facts:
            return "", "GET /self of the app failed"
        chat = facts.get("chat_model")
        if not isinstance(chat, Mapping):
            return "", "GET /self of the app names no chat model"
        key = chat.get("key")
        problem = chat.get("problem")
        if problem:
            return "", f"the chat model {key} is not callable: {problem}"
        if not isinstance(key, str) or not key:
            return "", "GET /self of the app names no chat model"
        return key, ""

    async def run(self, request: Request) -> Response:
        """One AG-UI run."""
        body = await request.body()
        try:
            run_input = AGUIAdapter.build_run_input(body)
        except ValueError as err:
            return PlainTextResponse(f"bad AG-UI input: {err}", status_code=400)
        facts = await self._facts()
        key, cause = self.model_key(facts)
        if not key:
            return PlainTextResponse(
                f"no model: {cause}. Change the chat model of the agent or the"
                " provider keys of the app, or set HAGENT_AGENT_MODEL.",
                status_code=503,
            )
        thread = run_input.thread_id
        history = await asyncio.to_thread(self.history.load, thread)

        async def save(result: AgentRunResult[Any]) -> None:
            # ``new_messages`` leaves out the new turn of the client: under
            # ``manage_message_history="server"`` it is part of the input
            # history. So the run adds each message after the loaded ones.
            await self.history.append(thread, result.all_messages()[len(history) :])

        operator = facts.get("operator_instructions")
        extra = f"# Operator instructions\n\n{operator}" if operator else None
        return await AGUIAdapter.dispatch_request(
            request,
            agent=self.agent,
            model=self._models(key),
            message_history=history,
            manage_message_history="server",
            instructions=extra,
            on_complete=save,
        )

    async def health(self, _request: Request) -> Response:
        return PlainTextResponse("ok")

    async def _declare_port(self) -> None:
        try:
            port = await channel.declare_port(self.http, PORT_NAME, self.settings.port)
        except RuntimeError as err:
            log.error("%s", err)  # noqa: TRY400 - the message says it all
            return
        log.info("declared the port: %s", port)

    @contextlib.asynccontextmanager
    async def lifespan(self, _app: Starlette) -> AsyncIterator[None]:
        self._declare = asyncio.create_task(self._declare_port())
        try:
            yield
        finally:
            self._declare.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._declare
            await self.http.aclose()

    def app(self, *, declare: bool = True) -> Starlette:
        routes = [
            Route("/", self.run, methods=["POST"]),
            Route("/", self.health, methods=["GET"]),
        ]
        return Starlette(routes=routes, lifespan=self.lifespan if declare else None)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    settings = Settings.from_env(os.environ)
    server = Server(settings)
    uvicorn.run(server.app(), host="127.0.0.1", port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
