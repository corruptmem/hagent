"""Test helpers for the knowledge area: a fake embedding model and a started
``KnowledgeComponent`` with a real tool executor."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.http import ChangeEvent, ChangeEvents, HttpServer
from hagent_app.knowledge import KnowledgeComponent
from hagent_app.knowledge.embedder import Embedder, EmbeddingModel
from hagent_app.providers.config import Provider
from hagent_app.providers.embeddings import EmbeddingResult
from hagent_app.providers.errors import BudgetExceededError, PriceUnknownError
from hagent_app.providers.prices import TokenUsage
from hagent_app.tools import AuditLog, ToolContext, ToolExecutor, ToolResult
from hagent_app.tools.base import ToolEnv

from helpers.tools import Harness, harness
from helpers.wait import wait_until

DIMS = 32
# Words in one group get the same vector direction: a toy "meaning".
SYNONYMS = [
    {"boiler", "furnace", "heater"},
    {"warm", "heat", "hot", "heating"},
    {"cold", "chilly", "freezing"},
    {"radiator", "rad"},
    {"lamp", "light", "bulb"},
    {"bedroom", "sleeping"},
]
_CANON = {w: sorted(group)[0] for group in SYNONYMS for w in group}
_WORD = re.compile(r"[a-z]+")


def fake_vector(text: str) -> list[float]:
    """A unit vector from the canonical words of ``text``."""
    vector = [0.0] * DIMS
    for word in _WORD.findall(text.lower()):
        canon = _CANON.get(word, word)
        digest = hashlib.sha256(canon.encode()).digest()
        vector[digest[0] % DIMS] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


@dataclass
class FakeEmbeddings:
    """An ``EmbeddingClient`` that records each call."""

    calls: list[tuple[str, tuple[str, ...], str | None]] = field(default_factory=list)
    fail: bool = False
    # Agents whose budget refuses each call.
    over_budget: set[str] = field(default_factory=set)
    # Agents whose budget other calls hold with open reservations.
    reserved: set[str] = field(default_factory=set)
    # Payers whose texts the budget of the type refuses. None is the type.
    type_refuses: set[str | None] = field(default_factory=set)
    # The payer of each call that the budget of the type refused.
    refusals: list[str | None] = field(default_factory=list)
    # Models whose calls fail, with the error. None is each model.
    errors: dict[str | None, Exception] = field(default_factory=dict)
    # The purpose of each call, in call order.
    purposes: list[str] = field(default_factory=list)
    # The agent type of each call, in call order (TASK-231.6).
    harnesses: list[str | None] = field(default_factory=list)

    async def embed(  # noqa: PLR0913
        self,
        provider: Provider,
        model: str,
        texts: Sequence[str],
        *,
        agent_id: str | None,
        harness: str | None = None,
        dimensions: int | None = None,
        purpose: str = "embedding",
    ) -> EmbeddingResult:
        if self.fail:
            msg = "the fake provider is down"
            raise RuntimeError(msg)
        error = self.errors.get(model) or self.errors.get(None)
        if error is not None:
            raise error
        if agent_id in self.type_refuses:
            self.refusals.append(agent_id)
            msg = "the type budget is spent"
            raise BudgetExceededError(msg, "installation")
        if agent_id in self.reserved:
            msg = "the agent budget is reserved"
            raise BudgetExceededError(msg, "agent", reserved=True)
        if agent_id in self.over_budget:
            msg = "the agent budget is spent"
            raise BudgetExceededError(msg, "agent")
        self.calls.append((model, tuple(texts), agent_id))
        self.purposes.append(purpose)
        self.harnesses.append(harness)
        return EmbeddingResult(model, [fake_vector(t) for t in texts], TokenUsage())

    def embedded_texts(self) -> list[str]:
        """Every text of every call, queries included."""
        return [t for _, texts, _ in self.calls for t in texts]


@dataclass
class FakeCosts:
    """The part of ``ProvidersComponent`` that an estimate reads: USD 1 for
    each million tokens."""

    keys: set[str] = field(default_factory=lambda: {"openai", "openrouter"})
    priced: bool = True
    # The option ``unknown_price_reserve_usd`` is set.
    reserve: bool = False
    # What an agent can still spend today. The default is USD 1.
    agent_left: dict[str, Decimal] = field(default_factory=dict)

    def has_key(self, provider: str) -> bool:
        return provider in self.keys

    def embedding_cost(self, provider: str, model: str, tokens: int) -> Decimal | None:
        if self.priced:
            return Decimal(tokens) / 1_000_000
        if self.reserve:
            return None
        raise PriceUnknownError(model)

    async def type_budget(self, kind: str) -> tuple[Decimal, Decimal]:
        return Decimal(10), Decimal(4)

    async def agent_budget_left(self, agent_id: str) -> Decimal:
        return self.agent_left.get(agent_id, Decimal(1))


class FakeTools:
    """The part of ``ToolsComponent`` that the knowledge component reads."""

    def __init__(self, h: Harness) -> None:
        self.registry = h.registry


@dataclass
class KnowledgeEnv:
    """A started knowledge component, a tool executor and an API client."""

    h: Harness
    component: KnowledgeComponent
    executor: ToolExecutor
    api: TestClient[Any, Any]
    embeddings: FakeEmbeddings
    events: list[ChangeEvent]
    costs: FakeCosts
    hub: ChangeEvents

    @property
    def service(self) -> Any:
        return self.component.service()

    async def idle(self) -> None:
        """Wait until no embedder has work."""
        for embedder in self.component.type_models().embedders.values():
            await embedder.wait_idle()

    def embedder(self, kind: str = "pipeline") -> Embedder:
        """The embedder of an agent type."""
        return self.component.type_models().embedders[kind]

    async def set_model(self, model: EmbeddingModel | None, *kinds: str) -> None:
        """Choose the model of the types ``kinds``, or of each type."""
        models = self.component.type_models()
        for kind in kinds or tuple(models.embedders):
            await models.select(kind, model)

    async def agent(
        self, name: str, knowledge: list[dict[str, Any]] | None = None, **changes: Any
    ) -> Agent:
        """Create an agent. ``knowledge`` adds attachments to the private store."""
        agent = await self.h.agent(name=name, **changes)
        # The agent service of the harness has its own events.
        self.hub.publish("agents", "created", agent.id)
        if knowledge:
            data = agent.definition.to_data()
            data["knowledge"] = [*data["knowledge"], *knowledge]
            agent = await self.h.agents.update(
                agent.id, AgentDefinition.from_json(json.dumps(data))
            )
        return agent

    async def call(
        self, agent: Agent, tool: str, arguments: Mapping[str, Any]
    ) -> ToolResult:
        ctx = ToolContext(agent, invocation_id="inv-k")
        return await self.executor.execute(ctx, tool, arguments)

    async def request(
        self, method: str, path: str, body: Any = None, **kwargs: Any
    ) -> tuple[int, Any]:
        if body is not None:
            kwargs["json"] = body
        async with self.api.request(method, path, **kwargs) as resp:
            return resp.status, await resp.json()

    async def rows(self, sql: str, *params: Any) -> list[Any]:
        return await self.h.db.run(lambda c: c.execute(sql, params).fetchall())


@asynccontextmanager
async def knowledge_env(  # noqa: PLR0913 - one option for each part
    tmp_path: Path,
    *,
    options: Mapping[str, Any] | None = None,
    model: EmbeddingModel | None = None,
    history: Any = None,
    providers: Mapping[str, Any] | None = None,
    over_budget: Iterable[str] = (),
) -> AsyncIterator[KnowledgeEnv]:
    """Start the knowledge component on the tool harness database.

    The agents of ``over_budget`` have no budget from the start: the embedder
    can ask for a text before this function returns."""
    async with harness(tmp_path) as h:
        events = ChangeEvents()
        seen: list[ChangeEvent] = []
        events.subscribe(seen.append)
        fake = FakeEmbeddings()
        fake.over_budget = set(over_budget)
        costs = FakeCosts()
        component = KnowledgeComponent(
            events,
            registry=cast(Any, FakeTools(h)),
            embedding_client=fake,
            embedding_costs=costs,
        )
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={
                "knowledge": dict(options or {"embed_retry_seconds": 0.05}),
                "providers": dict(providers or {}),
            },
        )
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        await component.start(ctx)
        if model is not None:
            for kind in component.type_models().embedders:
                await component.type_models().select(kind, model)
        env = ToolEnv(
            ha=h.client,
            states=h.states,
            registry=h.registry,
            knowledge=component.tools_store,
            history=history if history is not None else h.history,
            entities=component.entity_search,
        )
        executor = ToolExecutor(env, AuditLog(h.db))
        http = HttpServer()
        http.add_routes(component.routes())
        client: TestClient[Any, Any] = TestClient(TestServer(http.make_app()))
        await client.start_server()
        try:
            await wait_until(lambda: component.catalog is not None)
            yield KnowledgeEnv(
                h, component, executor, client, fake, seen, costs, events
            )
        finally:
            await client.close()
            await component.stop()


MODEL = EmbeddingModel("openai", "text-embedding-3-small", 32)
# A confirmation that covers each cost in the tests (``confirm_estimate``).
ANY_COST = {"texts": 10**6, "cost_usd": 1000.0}
