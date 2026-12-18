"""Budgets, cost reservation and call records.

Terms:

- **Reservation**: the expected cost of a call, held against the budgets
  before the call starts. Parallel calls see each other's reservations, so
  they cannot spend more than the budget together.
- **Budget day**: the local date. The Supervisor sets the time zone of the
  app to the time zone of HA, so budgets reset at local midnight in the
  home. The ``clock`` argument replaces the time source in tests.

Each adapter wraps a provider call in ``Meter.call``:

```python
async with meter.call(spec, estimate) as call:
    response = await send()
    call.complete(usage, provider_cost_usd=...)
```

``call`` reserves the cost first. It raises ``BudgetExceededError`` when the
reservation does not fit. On exit it writes one ``provider_calls`` row and
deletes the reservation in one transaction. The row of a failed call keeps
the provider request ID of the error (``request_id``, TASK-91), when the
response had one (``errors.provider_request_id``).

The reservation check and insert run in one ``BEGIN IMMEDIATE`` transaction
on the single database thread, so two reservations never interleave.

**Payers** (TASK-208.4). A payer is a budget that a call pays from:

- an agent: its ID. Its budget is ``budget.daily_usd`` of its definition,
  else the default agent budget of its harness.
- the harness of an agent: ``harness:<kind>`` (``harness_payer``). Its
  budget is the daily budget of the harness, and its spend is the spend of
  all agents of that kind (``agents.kind``). The API and the link call it
  the ``installation`` scope, with the kind in ``harness``.

A call of no agent (for example the index of a document that a person
uploads) names the harness that pays (``CallSpec.harness``, TASK-231.6). It
pays from the budget of that harness only. The meter refuses a call with no
agent and no harness before any request, so no paid call is without a
budget.

A call of an agent pays from the agent, each ancestor and its harness.
So the budget of one harness never stops an agent of another harness.

**Operator turns** (TASK-142). An operator turn is a turn that a person
starts from the management UI or API: a chat message or a manual
compaction. The entry point of such a turn sets ``current_operator`` to an
``OperatorTurn`` with the agent ID. A reservation of that agent then skips
the daily budget of the agent and of its ancestors. The installation budget
still applies. The call is still reserved and recorded, so its cost counts
toward the spend of the agent and of the installation. ``spent_budgets``
does not change: a spent budget stays spent.

A call can cost more than its reservation. The meter records the real cost.
The next reservation then sees the higher spend.

**Failed calls** (TASK-169). A call with no usage gets one of these costs
(``cost_source``):

- ``refused``: the provider refused the request before it processed it
  (``errors.provider_refused``: a spent quota, a rate limit, a rejected
  request or another HTTP 4xx status except 408). Cost 0: the provider
  bills nothing.
- ``estimated``: the call ran, but its usage is not known
  (``MeteredCall.usage_unknown``: a stream that a cancel, a timeout or a
  cut connection ended, an error event inside an open stream, a stream
  with no usage event, or a request that a cancel, a timeout or a
  transport error after the send ended; ``errors.billed_unknown``,
  TASK-175).
  The cost is an estimate: the input tokens of the reservation at the
  uncached input rate, plus the streamed output estimate
  (``estimated_output_tokens`` of the stream statistics), at most the
  reservation. An Anthropic stream of a machine names its input at its
  start, so the estimate then uses these tokens, with the cache reads and
  writes at their own rates (TASK-210.37). The stream statistics keep the
  token counts of the estimate (``estimate``). The token columns stay 0:
  they hold reported usage only. With no price, the reservation counts (``reserved``).
- ``none``: any other failure, for example an HTTP error or a connection
  that never sent the request. Cost 0.

**Holds** (TASK-131, TASK-164). A refused reservation stores a hold
(``budget_holds``): the payer, the amount that did not fit and the time.
While the rest of the budget is smaller than that amount, the budget
counts as spent (``spent_budgets``), and the waker starts no turn. Every
``HOLD_CHECK_INTERVAL`` the waker checks each hold with rest: it estimates
the next call of each held agent, and ``settle_hold`` deletes the hold when
the sum of the estimates fits the rest, or stores that sum and the time.
``settle_hold`` is a compare and set on ``held_at``, so a refusal during
the check is not lost. An app start deletes all holds.

Two refusals store no hold: a refused call of no agent, and a refused call of
the embedding queue (``hold=False``, TASK-235). The queue tries again each
minute, so it would set a new hold time before each check, and the check would
never run. Its estimate also says nothing about the next turn of an agent.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import anyio

# A module import, not a name import: guardrails.runtime imports the
# providers package, which imports this module (an import cycle).
from hagent_app.common.traces import TraceContext, current_trace, touch
from hagent_app.guardrails import runtime as guardrails_runtime
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import UNKNOWN_AGENT_KIND
from hagent_app.providers.cache import CacheUse
from hagent_app.providers.config import KeySource, ProvidersConfig, redact
from hagent_app.providers.errors import (
    BudgetExceededError,
    PriceUnknownError,
    billed_unknown,
    payment_required,
    provider_refused,
    provider_request_id,
)
from hagent_app.providers.prices import (
    PricedCost,
    PriceTable,
    TokenUsage,
    from_pusd,
    to_pusd,
)
from hagent_app.storage import Database, transaction

_LOG = logging.getLogger(__name__)

# The time from a refusal of a daily budget (``budget_holds.held_at``) to
# the next budget check of the hold (TASK-164, ``settle_hold``). The check
# runs while the rest is more than 0. It estimates the next call of each
# held agent with no turn and no provider call. So a hold from an older,
# higher estimate cannot hold an agent for the rest of the day.
HOLD_CHECK_INTERVAL = timedelta(minutes=30)

# The invocation that causes the current provider calls (task-12). The
# router sets it inside each invocation task. ``Meter`` records it in
# ``provider_calls.invocation_id``, so that the router can report the cost
# of an invocation. Tasks that an invocation starts inherit the value.
current_invocation: ContextVar[str | None] = ContextVar(
    "hagent_current_invocation", default=None
)

# Why the current provider calls happen (task-30), for example "summary".
# A caller sets it around a block of calls. ``CallSpec.purpose`` wins over
# it. ``Meter`` records the purpose in ``provider_calls.purpose``.
current_purpose: ContextVar[str | None] = ContextVar(
    "hagent_current_purpose", default=None
)


@dataclass(frozen=True, slots=True)
class OperatorTurn:
    """A turn that a person started (TASK-142). ``agent_id`` is the agent
    of the turn: only its own calls skip its daily budget."""

    agent_id: str


# The operator turn of the current provider calls, or None (TASK-142). Only
# the entry points of person-started turns set it: the waker for a turn of
# chat messages, the router for a chat invocation, and the chat route for a
# manual compaction. Each entry point of agent work sets it explicitly (to
# None when no person started the work), so a task that inherits the
# context does not keep the value.
current_operator: ContextVar[OperatorTurn | None] = ContextVar(
    "hagent_current_operator", default=None
)

Clock = Callable[[], datetime]
# An async function: agent ID -> budget.daily_usd of its definition, or None.
type BudgetLookup = Callable[[str], Awaitable[float | None]]


def local_now() -> datetime:
    """The current time in the local time zone of the app."""
    return datetime.now().astimezone()


def next_budget_day(now: datetime) -> datetime:
    """The start of the budget day after ``now``: the next local midnight."""
    naive = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    if isinstance(now.tzinfo, ZoneInfo):
        return naive.replace(tzinfo=now.tzinfo)
    if now.utcoffset() == now.astimezone().utcoffset():
        # The clock is the system clock with a fixed offset. The system
        # zone gives midnight its own offset, also across a clock change.
        return naive.astimezone()
    return naive.replace(tzinfo=now.tzinfo)


@dataclass(frozen=True, slots=True)
class CallSpec:
    """What a call is: who pays, which provider, which model.

    ``agent_id`` is ``None`` for a cost that belongs to no agent. ``harness``
    then names the agent type that pays (TASK-231.6). A call of an agent
    leaves it ``None``: the type follows from the agent.
    ``price_provider`` is the provider name of the price table (see
    ``prices``). ``purpose`` says why the app makes the call. ``None``
    takes ``current_purpose``. ``cache`` is the prompt cache lifetime of the
    call (``cache.py``). The price table uses it for the cache-write rate.
    ``reasoning_effort`` is the reasoning effort of the model reference
    (``reasoning.py``), and ``reasoning_effort_sent`` is true when the
    request carries it.
    """

    agent_id: str | None
    provider: str
    call_type: str
    model: str
    price_provider: str
    purpose: str | None = None
    cache: CacheUse | None = None
    reasoning_effort: str | None = None
    reasoning_effort_sent: bool = False
    harness: str | None = None


@dataclass(frozen=True, slots=True)
class Reservation:
    """A reservation row."""

    id: int
    day: str
    agent_id: str | None
    amount_pusd: int
    priced: bool


@dataclass(frozen=True, slots=True)
class BudgetState:
    """Spend, reservations and budget of one agent or the installation."""

    day: str
    spent_usd: Decimal
    reserved_usd: Decimal
    budget_usd: Decimal

    @property
    def remaining_usd(self) -> Decimal:
        return self.budget_usd - self.spent_usd - self.reserved_usd


@dataclass(frozen=True, slots=True)
class SpentBudget:
    """A spent daily budget (TASK-131).

    ``scope`` is ``agent`` (the budget of ``agent_id``), ``installation``
    (the budget of the harness ``harness``, TASK-208.4; ``agent_id`` is
    ``None``). ``payer`` is the payer of the budget (see the module
    docstring). ``needed_usd`` is the reservation that the budget refused
    today, or ``None`` when its rest is 0 or less with no refusal.
    ``resets_at`` is the start of the next budget day.
    """

    scope: str
    agent_id: str | None
    day: str
    budget_usd: Decimal
    spent_usd: Decimal
    needed_usd: Decimal | None
    resets_at: datetime
    payer: str | None = None
    harness: str | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        data: dict[str, Any] = {
            "scope": self.scope,
            "budget_usd": float(self.budget_usd),
            "spent_usd": float(self.spent_usd),
            "resets_at": self.resets_at.isoformat(),
        }
        if self.agent_id is not None:
            data["agent_id"] = self.agent_id
        if self.harness is not None:
            data["harness"] = self.harness
        return data

    def wait_data(self) -> dict[str, Any]:
        """The JSON form for a chat message that waits for this budget
        (TASK-199): ``to_data`` and the amount that the next call needs,
        when the meter knows it."""
        data = self.to_data()
        if self.needed_usd is not None:
            data["needed_usd"] = float(self.needed_usd)
        return data


# The spent budget that blocks a waiting chat message (TASK-199): the agent
# ID and the operator flag of the message give the JSON form of
# ``SpentBudget.wait_data``, or ``None`` when no budget blocks it.
type BudgetWait = Callable[[str, bool], Awaitable[dict[str, Any] | None]]


def blocking_budget(
    spent: Sequence[SpentBudget], *, operator: bool
) -> SpentBudget | None:
    """The spent budget that a waiting chat message shows (TASK-199). The
    installation budget wins over an agent budget. An operator message
    skips the agent budgets (TASK-142): only the installation budget
    blocks it. ``None`` when no budget blocks the message."""
    for budget in spent:
        if budget.scope == "installation":
            return budget
    if operator:
        return None
    return spent[0] if spent else None


@dataclass(slots=True)
class MeteredCall:
    """A call in progress. The adapter calls ``complete`` on success."""

    spec: CallSpec
    reservation: Reservation
    started_at: datetime
    usage: TokenUsage | None = None
    provider_cost_usd: Decimal | None = None
    charge_reservation: bool = False
    invocation_id: str | None = None
    purpose: str | None = None
    # The stream statistics of the call (``chat.py``, TASK-110), or None.
    stream: dict[str, Any] | None = None
    # The token estimate of the reservation (TASK-169).
    estimate: TokenUsage | None = None
    # The provider refused the request (``errors.provider_refused``).
    refused: bool = False
    # The upstream provider that served an OpenRouter call, as OpenRouter
    # names it (``chat.upstream_of``, TASK-198), or None.
    upstream: str | None = None
    # The trace context of a call from the channel of a machine. It only
    # groups the records: no budget reads it (``common/traces.py``).
    trace: TraceContext | None = None

    def complete(
        self, usage: TokenUsage, provider_cost_usd: Decimal | float | None = None
    ) -> None:
        """Record the token counts and the cost that the provider reported."""
        self.usage = usage
        self.provider_cost_usd = (
            None if provider_cost_usd is None else Decimal(str(provider_cost_usd))
        )

    def usage_unknown(self) -> None:
        """The call ran, but its usage is not known (for example, a stream
        that stopped before its usage event). The provider still bills the
        call, so the meter records an estimate (module docstring)."""
        self.charge_reservation = True


class Meter:
    """Budgets and call records. See the module docstring."""

    def __init__(
        self,
        db: Database,
        config: ProvidersConfig,
        prices: PriceTable,
        keys: KeySource,
        clock: Clock = local_now,
    ) -> None:
        self._db = db
        self._config = config
        self.prices = prices
        self._keys = keys
        self._clock = clock
        self._agent_budgets: dict[str, float] = dict(config.agent_budgets_usd)
        # Gives budget.daily_usd of an agent definition, or None (task-20).
        self.budget_lookup: BudgetLookup | None = None
        # The budgets of the settings (TASK-208.4). ``harness_budget`` gives
        # the daily budget of the harness of a kind, ``agent_default`` the
        # default agent budget of a kind. Unset: the option values.
        self.harness_budget: Callable[[str], float] | None = None
        self.agent_default: Callable[[str], float] | None = None
        # Runs with the provider of a call that failed with HTTP 402
        # (TASK-186): the credit watcher then reads the balance soon.
        self.on_payment_required: Callable[[str], None] | None = None

    # Budgets

    async def agent_budget_usd(self, agent_id: str) -> Decimal:
        """The daily budget of ``agent_id``.

        The order: ``budget.daily_usd`` of the current agent definition (from
        ``budget_lookup``), then the ``agent_budgets_usd`` option, then the
        default agent budget of the harness of the agent (settings, else the
        option).
        """
        value: float | None = None
        if self.budget_lookup is not None:
            value = await self.budget_lookup(agent_id)
        if value is None:
            value = self._agent_budgets.get(agent_id)
        if value is None:
            kind = await self.kind_of(agent_id)
            value = (
                self.agent_default(kind)
                if self.agent_default is not None
                else self._config.agent_daily_budget_usd
            )
        return Decimal(str(value))

    def set_config(self, config: ProvidersConfig) -> None:
        """Replace the budgets and limits (a settings change)."""
        self._config = config

    def set_agent_budgets(self, budgets: Mapping[str, float]) -> None:
        """Replace the per-agent budgets (for the agent definitions)."""
        self._agent_budgets = dict(budgets)

    def harness_budget_usd(self, kind: str) -> Decimal:
        """The daily budget of the harness of ``kind`` (TASK-208.4)."""
        value = (
            self.harness_budget(kind)
            if self.harness_budget is not None
            else self._config.installation_daily_budget_usd
        )
        return Decimal(str(value))

    async def kind_of(self, agent_id: str) -> str:
        """The kind of ``agent_id`` (``agents.kind``). An unknown agent is
        of ``UNKNOWN_AGENT_KIND``."""
        row = await self._db.run(
            lambda c: c.execute(
                "SELECT kind FROM agents WHERE id = ?", (agent_id,)
            ).fetchone()
        )
        return UNKNOWN_AGENT_KIND if row is None else str(row[0])

    async def harness_payer_of(self, agent_id: str) -> str:
        """The harness payer of ``agent_id``."""
        return harness_payer(await self.kind_of(agent_id))

    async def harness_state(self, agent_id: str, day: str | None = None) -> BudgetState:
        """Today's state of the budget of the harness of ``agent_id``."""
        return await self.budget_state(await self.harness_payer_of(agent_id), day)

    def today(self) -> str:
        """The current budget day as an ISO date."""
        return self._clock().date().isoformat()

    async def budget_state(self, payer: str, day: str | None = None) -> BudgetState:
        """Today's state of the budget of ``payer``: an agent ID or a harness
        payer (``harness_payer``).

        ``day`` fixes the budget day, so that several reads agree.
        """
        day = self.today() if day is None else day
        spent, reserved = await self._db.run(lambda c: _totals(c, day, payer))
        budget = from_pusd(await self._budget_of(payer))
        return BudgetState(day, from_pusd(spent), from_pusd(reserved), budget)

    async def usage_today(self, agent_id: str) -> dict[str, Any] | None:
        """Today's budgets and use of one agent (TASK-162), or ``None`` for
        an unknown or deleted agent.

        The budgets are those of ``budget_state``: the agent with its
        sub-agents, and the installation. The use sums the provider calls
        of the same agents on the same budget day, so both agree.
        """
        # One clock read: the use, both budgets and the reset time are of
        # the same day, also at midnight.
        now = self._clock()
        day = now.date().isoformat()

        def run(conn: sqlite3.Connection) -> dict[str, int] | None:
            live = conn.execute(
                "SELECT 1 FROM agents WHERE id = ? AND deleted_at IS NULL",
                (agent_id,),
            ).fetchone()
            if live is None:
                return None
            sums = ", ".join(f"COALESCE(SUM({k}), 0)" for k in _USE_TOKENS)
            row = conn.execute(
                f"SELECT COUNT(*), {sums} FROM provider_calls WHERE budget_day = ? AND {_SUBTREE}",  # noqa: S608, E501 - fixed clauses
                (day, agent_id),
            ).fetchone()
            keys = ("model_calls", *_USE_TOKENS)
            return {k: int(v or 0) for k, v in zip(keys, row, strict=True)}

        usage = await self._db.run(run)
        if usage is None:
            return None
        agent = await self.budget_state(agent_id, day)
        kind = await self.kind_of(agent_id)
        harness = await self.budget_state(harness_payer(kind), day)
        return {
            "agent_id": agent_id,
            "day": day,
            "resets_at": self.resets_at(now).isoformat(),
            "agent": _budget_data(agent),
            # TASK-208.4: the budget of the harness of the agent.
            "harness": {"kind": kind, **_budget_data(harness)},
            "usage": usage,
        }

    async def usage_week(self, agent_id: str) -> dict[str, Any] | None:
        """The spend of one agent on the last ``WEEK`` budget days and the
        sources of the spend of today (TASK-210.23), or ``None`` for an
        unknown or deleted agent.

        The days and the sources sum the same calls as ``budget_state``: the
        agent with its sub-agents, by budget day. One read gives all of them,
        so the sources always add up to the spend of today.
        """
        now = self._clock()
        today = now.date()
        days = [(today - timedelta(days=n)).isoformat() for n in range(WEEK)][::-1]
        noon = now.replace(hour=12, minute=0, second=0, microsecond=0)
        start = next_budget_day(noon - timedelta(days=1)).astimezone(UTC)

        def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            live = conn.execute(
                "SELECT 1 FROM agents WHERE id = ? AND deleted_at IS NULL",
                (agent_id,),
            ).fetchone()
            if live is None:
                return None
            by_day = {
                str(r[0]): (int(r[1]), int(r[2]))
                for r in conn.execute(
                    "SELECT budget_day, COUNT(*), SUM(cost_pusd) FROM provider_calls"  # noqa: S608 - fixed clauses
                    f" WHERE budget_day BETWEEN ? AND ? AND {_SUBTREE}"
                    " GROUP BY budget_day",
                    (days[0], days[-1], agent_id),
                )
            }
            return {
                "agent_id": agent_id,
                "day": days[-1],
                "days": [
                    {"day": d, "calls": calls, "cost_usd": float(from_pusd(cost))}
                    for d in days
                    for calls, cost in (by_day.get(d, (0, 0)),)
                ],
                "sources": _sources(conn, agent_id, days[-1], start.isoformat()),
                # A deleted one counts while its spend is in the numbers.
                "sub_agents": conn.execute(
                    "SELECT 1 FROM agents WHERE parent_agent_id = ?"  # noqa: S608 - fixed clauses
                    " AND deleted_at IS NULL UNION ALL"
                    " SELECT 1 FROM provider_calls WHERE budget_day BETWEEN ? AND ?"
                    f" AND agent_id != ? AND {_SUBTREE} LIMIT 1",
                    (agent_id, days[0], days[-1], agent_id, agent_id),
                ).fetchone()
                is not None,
            }

        return await self._db.run(run)

    async def budgets_today(self) -> dict[str, Any]:
        """Today's budget of each live agent and of the installation
        (TASK-182), for the agent list.

        Each agent budget is that of ``budget_state``, as in
        ``usage_today``: the agent with its sub-agents, and the
        reservations of the calls that run now.
        """
        now = self._clock()
        day = now.date().isoformat()
        rows: list[tuple[str, str]] = await self._db.run(
            lambda c: [
                (str(r[0]), str(r[1]))
                for r in c.execute(
                    "SELECT id, kind FROM agents WHERE deleted_at IS NULL ORDER BY id"
                )
            ]
        )
        agents = []
        for agent_id, kind in rows:
            state = await self.budget_state(agent_id, day)
            agents.append({"agent_id": agent_id, "kind": kind, **_budget_data(state)})
        # TASK-208.4: the budget of each harness.
        harnesses = {
            kind: _budget_data(await self.budget_state(harness_payer(kind), day))
            for kind in DESCRIPTORS.kinds()
        }
        return {
            "day": day,
            "resets_at": self.resets_at(now).isoformat(),
            "harnesses": harnesses,
            "agents": agents,
        }

    # Reservations

    def estimate(self, spec: CallSpec, usage: TokenUsage) -> tuple[int, bool]:
        """Return the amount to reserve in pico-USD and whether it is priced.

        Raise ``PriceUnknownError`` when no price is known and no
        ``unknown_price_reserve_usd`` is set.

        With a prompt cache (``spec.cache``), a cold cache makes each
        uncached input token a cache write. A cache write can cost more
        than an uncached input token (for example 2.5x the input rate for
        an OpenAI 12h lifetime). So the amount is the higher of two prices:
        the uncached input as given, and the same input as cache writes
        (TASK-163).
        """
        try:
            priced = self.prices.cost(
                spec.price_provider, spec.model, usage, spec.cache
            )
            if spec.cache is not None and usage.uncached_input_tokens > 0:
                cold = replace(
                    usage,
                    cache_write_tokens=usage.cache_write_tokens
                    + usage.uncached_input_tokens,
                )
                written = self.prices.cost(
                    spec.price_provider, spec.model, cold, spec.cache
                )
                priced = max(priced, written, key=lambda p: p.usd)
        except PriceUnknownError:
            fallback = self._config.unknown_price_reserve_usd
            if fallback is None:
                raise
            return to_pusd(fallback), False
        return to_pusd(priced.usd), True

    async def _budgets(self, spec: CallSpec) -> list[tuple[str, int]]:
        """The payers of a call and their budgets, the harness last."""
        operator = current_operator.get()
        # The agent and its ancestors (task-51.5): the spend of a sub-agent
        # counts toward the budget of each ancestor too. Then the harness of
        # the agent (TASK-208.4). A call of no agent pays from the harness
        # that it names (TASK-231.6).
        payers: list[str] = []
        if spec.agent_id is None:
            if spec.harness is None:
                msg = "a call of no agent must name the agent type that pays"
                raise ValueError(msg)
            payers = [harness_payer(spec.harness)]
        else:
            agent_id = spec.agent_id
            if operator is None or operator.agent_id != agent_id:
                payers = [
                    agent_id,
                    *await self._db.run(lambda c: _ancestors(c, agent_id)),
                ]
            payers.append(await self.harness_payer_of(agent_id))
        return [(p, await self._budget_of(p)) for p in payers]

    async def fits(self, spec: CallSpec, estimate: TokenUsage) -> bool:
        """True when the budgets have room for the reservation of a call now. It
        reserves nothing, and a refusal leaves no hold (TASK-210.37). A call with
        no price fits: ``call`` raises the error."""
        try:
            amount, _priced = self.estimate(spec, estimate)
        except PriceUnknownError:
            return True
        day, budgets = self.today(), await self._budgets(spec)
        refused = await self._db.run(
            lambda c: _refused(c, day, budgets, amount, spec.agent_id)
        )
        return refused is None

    async def reserve(
        self,
        spec: CallSpec,
        amount_pusd: int,
        priced: bool,
        needed_pusd: int | None = None,
        *,
        hold: bool = True,
    ) -> Reservation:
        """Reserve ``amount_pusd``. Raise ``BudgetExceededError``. The hold of a
        refusal has ``needed_pusd``, when the caller can make a cheaper call,
        else the amount. With ``hold`` false, a refusal stores no hold.

        In an operator turn of ``spec.agent_id`` (``current_operator``),
        only the installation budget applies (TASK-142).
        """
        day = self.today()
        budgets = await self._budgets(spec)
        needed = amount_pusd if needed_pusd is None else needed_pusd
        now = self._clock().isoformat()

        def run(conn: sqlite3.Connection) -> Reservation | BudgetExceededError:
            with transaction(conn):
                refused = _refused(conn, day, budgets, amount_pusd, spec.agent_id)
                if refused is not None:
                    return refused
                cur = conn.execute(
                    "INSERT INTO budget_reservations"
                    " (created_at, budget_day, agent_id, harness, amount_pusd)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (now, day, spec.agent_id, _harness_of(spec), amount_pusd),
                )
                assert cur.lastrowid is not None  # noqa: S101 - sqlite always sets it
                return Reservation(
                    cur.lastrowid, day, spec.agent_id, amount_pusd, priced
                )

        found = await self._db.run(run)
        if isinstance(found, BudgetExceededError):
            if not hold or spec.agent_id is None or found.payer is None:
                # A refused call of no agent stores no refusal: one large
                # upload must not stop the turns of the agents of the type
                # while its budget still has money for them (TASK-231.6).
                # The same applies to the text of an agent in the embedding
                # queue (TASK-235).
                raise found
            # After the transaction: a row inside it would roll back with
            # the refusal (TASK-131).
            key = _payer_key(found.payer)
            try:
                await self._db.run(lambda c: _put_hold(c, key, day, needed, now))
            except Exception:
                # The refusal still reaches the caller.
                _LOG.warning(
                    "cannot store the refusal of budget %s", key, exc_info=True
                )
            raise found
        return found

    async def spent_budgets(self, agent_id: str) -> list[SpentBudget]:
        """The spent daily budgets that stop the calls of ``agent_id``
        (TASK-131): the budget of the agent, of each ancestor and of the
        installation. A budget is spent while its rest is 0 or less. A new
        budget day, a higher budget or freed reservations make it free
        again. A budget is also spent while a refusal of today
        (``budget_holds``) needed more than the rest, until a budget check
        deletes the hold (``settle_hold``, TASK-164). Empty when every
        budget is free."""
        return await self._spent(await self.payers(agent_id))

    async def installation_spent(self) -> list[SpentBudget]:
        """The spent budgets that are not the budget of one agent
        (TASK-208.6): the budget of each harness that has an agent, of each
        harness that paid for a call of no agent today (TASK-231.6), and of
        the default harness (a call of an agent ID with no agents row counts
        there). Empty when each of these budgets is free."""
        day = self.today()
        kinds = await self._db.run(
            lambda c: {
                str(row[0])
                for row in c.execute(
                    "SELECT kind FROM agents UNION SELECT harness FROM provider_calls "
                    "WHERE budget_day = ? AND harness IS NOT NULL",
                    (day,),
                )
            }
        )
        # Only the registered harnesses: a stored agent of a removed kind
        # (TASK-255.3) has no budget to show.
        known = (kinds | {UNKNOWN_AGENT_KIND}) & set(DESCRIPTORS.kinds())
        payers = [harness_payer(k) for k in sorted(known)]
        return await self._spent(payers)

    async def _spent(self, payers: Sequence[str]) -> list[SpentBudget]:
        """The spent budgets of ``payers``, in their order."""
        day = self.today()
        budgets = [(p, await self._budget_of(p)) for p in payers]
        resets_at = self.resets_at()

        def run(conn: sqlite3.Connection) -> list[SpentBudget]:
            found: list[SpentBudget] = []
            for payer, budget in budgets:
                spent, held = _totals(conn, day, payer)
                rest = budget - spent - held
                row = conn.execute(
                    "SELECT needed_pusd FROM budget_holds"
                    " WHERE payer = ? AND budget_day = ?",
                    (_payer_key(payer), day),
                ).fetchone()
                needed = None if row is None else int(row[0])
                if rest > 0 and (needed is None or rest >= needed):
                    continue
                kind = harness_kind(payer)
                scope = "agent" if kind is None else "installation"
                found.append(
                    SpentBudget(
                        scope=scope,
                        agent_id=payer if scope == "agent" else None,
                        day=day,
                        budget_usd=from_pusd(budget),
                        spent_usd=from_pusd(spent),
                        needed_usd=None if needed is None else from_pusd(needed),
                        resets_at=resets_at,
                        payer=payer,
                        harness=kind,
                    )
                )
            return found

        return await self._db.run(run)

    async def payers(self, agent_id: str) -> list[str]:
        """The budgets that the calls of ``agent_id`` pay from: the agent,
        each ancestor (the parent first), then the harness of the agent
        (``harness_payer``, TASK-208.4)."""
        ancestors = await self._db.run(lambda c: _ancestors(c, agent_id))
        return [agent_id, *ancestors, await self.harness_payer_of(agent_id)]

    async def agent_budget_left(self, agent_id: str) -> Decimal:
        """What ``agent_id`` can still spend today in USD: the lowest rest of
        its budget and the budget of each ancestor. Open reservations do not
        count, because they end in a short time."""
        states = [
            await self.budget_state(payer)
            for payer in await self.payers(agent_id)
            if harness_kind(payer) is None
        ]
        return min(s.budget_usd - s.spent_usd for s in states)

    async def _budget_of(self, payer: str) -> int:
        """The daily budget of ``payer`` in pico-USD: an agent or a harness."""
        kind = harness_kind(payer)
        if kind is not None:
            return to_pusd(self.harness_budget_usd(kind))
        return to_pusd(await self.agent_budget_usd(payer))

    async def due_holds(self) -> list[DueHold]:
        """The holds of today that are due for a budget check (TASK-164):
        the hold is ``HOLD_CHECK_INTERVAL`` old or older, and the rest of
        the budget is more than 0. A budget with no rest stays spent with no
        check. A hold time that the app cannot read is due."""
        day = self.today()
        now = self._clock()
        rows = await self._db.run(
            lambda c: c.execute(
                "SELECT payer, held_at FROM budget_holds WHERE budget_day = ?",
                (day,),
            ).fetchall()
        )
        due = [
            DueHold(_payer_of(key), str(held_at))
            for key, held_at in rows
            if _hold_due(held_at, now)
        ]
        budgets = [(h, await self._budget_of(h.payer)) for h in due]

        def run(conn: sqlite3.Connection) -> list[DueHold]:
            found: list[DueHold] = []
            for hold, budget in budgets:
                spent, held = _totals(conn, day, hold.payer)
                if budget - spent - held > 0:
                    found.append(hold)
            return found

        return await self._db.run(run)

    async def settle_hold(self, hold: DueHold, needed_pusd: int | None) -> bool | None:
        """The budget check of ``hold`` (TASK-164, from ``due_holds``).
        ``needed_pusd`` is the sum of the known estimates of the next call
        of the agents that the hold stops, or ``None`` for a plain expiry.
        Delete the hold when there is no estimate or when the estimate fits
        the rest, and return True. Else store the estimate and the time of
        the check, and return False.

        Compare and set: the meter changes the hold only while its
        ``held_at`` is still the time that ``due_holds`` read. A refusal
        after that read sets a newer hold, and the check then changes
        nothing and returns ``None``."""
        day = self.today()
        now = self._clock().isoformat()
        budget = await self._budget_of(hold.payer)
        key = _payer_key(hold.payer)
        args = (key, day, hold.held_at)

        def run(conn: sqlite3.Connection) -> bool | None:
            with transaction(conn):
                spent, held = _totals(conn, day, hold.payer)
                if needed_pusd is None or spent + held + needed_pusd <= budget:
                    cur = conn.execute(
                        "DELETE FROM budget_holds"
                        " WHERE payer = ? AND budget_day = ? AND held_at = ?",
                        args,
                    )
                    return True if cur.rowcount else None
                cur = conn.execute(
                    "UPDATE budget_holds SET needed_pusd = ?, held_at = ?"
                    " WHERE payer = ? AND budget_day = ? AND held_at = ?",
                    (needed_pusd, now, *args),
                )
                return False if cur.rowcount else None

        return await self._db.run(run)

    def resets_at(self, now: datetime | None = None) -> datetime:
        """The start of the next budget day: the next local midnight."""
        return next_budget_day(self._clock() if now is None else now)

    async def clear_reservations(self) -> int:
        """Delete all reservations and all refusals (``budget_holds``). Call
        it on start: no call survives a restart. A refusal of the last run
        can come from an older estimate (TASK-164): the next call refuses
        again if it still does not fit."""

        def run(conn: sqlite3.Connection) -> int:
            with transaction(conn):
                conn.execute("DELETE FROM budget_holds")
                return conn.execute("DELETE FROM budget_reservations").rowcount

        return await self._db.run(run)

    # Calls

    @asynccontextmanager
    async def call(
        self,
        spec: CallSpec,
        estimate: TokenUsage,
        *,
        needed_pusd: int | None = None,
        hold: bool = True,
    ) -> AsyncIterator[MeteredCall]:
        """Reserve, run the block, then record the call. See the module docstring
        and ``reserve`` (``needed_pusd``, ``hold``).

        Inside the handler stage, the guardrails of the core check the call
        first (``guardrails/runtime.py``). A refused call raises
        ``GuardrailError`` before the reservation and leaves no record.
        """
        guardrails_runtime.check_call(
            spec.call_type,
            spec.provider,
            spec.model,
            price_provider=spec.price_provider,
            estimate=estimate,
            prices=self.prices,
        )
        amount, priced = self.estimate(spec, estimate)
        reservation = await self.reserve(spec, amount, priced, needed_pusd, hold=hold)
        call = MeteredCall(
            spec,
            reservation,
            self._clock(),
            invocation_id=current_invocation.get(),
            purpose=spec.purpose or current_purpose.get(),
            estimate=estimate,
            trace=current_trace.get(),
        )
        try:
            yield call
        except BaseException as err:
            error = redact(f"{type(err).__name__}: {err}", self._keys)
            request_id = provider_request_id(err)
            call.refused = provider_refused(err)
            if call.usage is None and billed_unknown(err):
                # The provider can have read the request (TASK-175).
                call.usage_unknown()
            if self.on_payment_required is not None and payment_required(err):
                self.on_payment_required(spec.provider)
            # Shield the record, so a cancelled call still frees its
            # reservation. An anyio scope, because an anyio deadline
            # (``request_timeout``) cancels each await again until its scope
            # ends, and ``asyncio.shield`` would then detach the record.
            with anyio.CancelScope(shield=True):
                await self._finish(call, error=error, request_id=request_id)
            raise
        if call.usage is None:
            await self._finish(call, error="the provider did not report usage")
        else:
            await self._finish(call, error=None)

    def _estimated(self, call: MeteredCall) -> tuple[int, str]:
        """The cost of a call that ran with no known usage (module
        docstring): the estimate, at most the reservation, and its source.
        The stream statistics of the call, when it has them, get the token
        counts of the estimate."""
        spec = call.spec
        reserved = call.reservation.amount_pusd
        stats = call.stream if call.stream is not None else {}
        output = stats.get("estimated_output_tokens")
        tokens = replace(
            call.estimate or TokenUsage(),
            output_tokens=output if isinstance(output, int) and output > 0 else 0,
        )
        if call.stream is not None:
            call.stream = {
                **stats,
                "estimate": {
                    "input_tokens": tokens.input_tokens,
                    "output_tokens": tokens.output_tokens,
                },
            }
        try:
            # The uncached input rate, but for the cache tokens that the
            # provider reported before the cut (``relay.ModelRelay._complete``).
            priced = self.prices.cost(
                spec.price_provider, spec.model, tokens, spec.cache
            )
        except PriceUnknownError:
            return reserved, "reserved"
        return min(to_pusd(priced.usd), reserved), "estimated"

    async def _finish(
        self, call: MeteredCall, error: str | None, request_id: str | None = None
    ) -> None:
        spec = call.spec
        usage = call.usage or TokenUsage()
        computed: PricedCost | None = None
        if call.usage is not None:
            try:
                computed = self.prices.cost(
                    spec.price_provider, spec.model, usage, spec.cache
                )
            except PriceUnknownError:
                computed = None
        computed_pusd = None if computed is None else to_pusd(computed.usd)
        provider_pusd = (
            None if call.provider_cost_usd is None else to_pusd(call.provider_cost_usd)
        )
        if provider_pusd is not None:
            cost, source = provider_pusd, "provider"
        elif computed_pusd is not None:
            cost, source = computed_pusd, "price_table"
        elif call.usage is not None:
            # No price: count the reservation, so the budget still holds.
            cost, source = call.reservation.amount_pusd, "reserved"
        elif call.charge_reservation:
            cost, source = self._estimated(call)
        elif call.refused:
            cost, source = 0, "refused"
        else:
            cost, source = 0, "none"
        rates = None if computed is None else computed.rates
        rate_columns = (
            (None, None, None, None)
            if rates is None
            else (
                to_pusd(rates.input),
                to_pusd(rates.cache_read_rate),
                to_pusd(rates.cache_write_rate),
                to_pusd(rates.output),
            )
        )
        drift = None
        if provider_pusd is not None and computed_pusd:
            drift = (provider_pusd - computed_pusd) / computed_pusd
            if abs(drift) > self._config.drift_warn_ratio:
                _LOG.warning(
                    "cost drift %.1f%% for %s %s: reported %s USD, computed %s USD",
                    drift * 100,
                    spec.provider,
                    spec.model,
                    from_pusd(provider_pusd),
                    from_pusd(computed_pusd),
                )
        row = (
            call.started_at.isoformat(),
            self._clock().isoformat(),
            call.reservation.day,
            spec.agent_id,
            spec.provider,
            spec.call_type,
            spec.model,
            "error" if error else "ok",
            error,
            usage.input_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            usage.output_tokens,
            cost,
            source,
            computed_pusd,
            provider_pusd,
            drift,
            None if computed is None else computed.source,
            None if computed is None else computed.version,
            call.reservation.amount_pusd,
            call.invocation_id,
            usage.reasoning_tokens,
            call.purpose,
            *rate_columns,
            None if spec.cache is None else spec.cache.lifetime,
            int(spec.cache is not None and spec.cache.sent),
            spec.reasoning_effort,
            int(spec.reasoning_effort_sent),
            request_id,
            None if call.stream is None else json.dumps(call.stream),
            call.upstream,
            *(call.trace or (None, None)),
            _harness_of(spec),
        )
        reservation_id = call.reservation.id

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.execute(
                    "DELETE FROM budget_reservations WHERE id = ?", (reservation_id,)
                )
                conn.execute(_INSERT_CALL, row)
                if call.trace is not None and spec.agent_id is not None:
                    touch(conn, spec.agent_id, call.trace[0], call.started_at)

        await self._db.run(run)


_INSERT_CALL = (
    "INSERT INTO provider_calls (started_at, finished_at, budget_day, agent_id,"
    " provider, call_type, model, status, error, input_tokens, cache_read_tokens,"
    " cache_write_tokens, output_tokens, cost_pusd, cost_source,"
    " computed_cost_pusd, provider_cost_pusd, drift, price_source, price_version,"
    " reserved_pusd, invocation_id, reasoning_tokens, purpose, input_rate_pusd,"
    " cache_read_rate_pusd, cache_write_rate_pusd, output_rate_pusd,"
    " cache_lifetime, cache_lifetime_sent, reasoning_effort, reasoning_effort_sent,"
    " request_id, stream_stats, upstream, trace_id, span_id, harness)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
    " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _harness_of(spec: CallSpec) -> str | None:
    """The agent type in the record of a call of no agent, else ``None``."""
    return spec.harness if spec.agent_id is None else None


def _refusal(name: str, budget: int, spent: int, held: int, needed: int) -> str:
    """The text of a refusal (TASK-163): the budget, its spend, its open
    reservations and the reservation that did not fit, in USD."""

    def usd(pusd: int) -> str:
        return f"{from_pusd(pusd):.2f}"

    return (
        f"{name} is spent: {usd(spent)} USD spent and {usd(held)} USD"
        f" reserved of {usd(budget)} USD; the call needs {usd(needed)} USD"
    )


_HARNESS_PREFIX = "harness:"


def harness_payer(kind: str) -> str:
    """The payer of the budget of the harness of ``kind`` (TASK-208.4). An
    agent ID never holds a colon, so it never looks like this."""
    return _HARNESS_PREFIX + kind


def harness_kind(payer: str) -> str | None:
    """The kind of a harness payer, or ``None`` for another payer."""
    if not payer.startswith(_HARNESS_PREFIX):
        return None
    return payer.removeprefix(_HARNESS_PREFIX)


def _payer_key(payer: str) -> str:
    """The ``budget_holds.payer`` of a payer: ``agent:<id>``,
    ``harness:<kind>``."""
    if harness_kind(payer) is not None:
        return payer
    return f"agent:{payer}"


@dataclass(frozen=True, slots=True)
class DueHold:
    """A hold that is due for a budget check (TASK-164): the payer (an
    agent ID or a harness payer) and ``held_at`` as stored."""

    payer: str
    held_at: str


def _payer_of(key: str) -> str:
    """The payer of a ``budget_holds.payer`` (``_payer_key``)."""
    if harness_kind(key) is not None:
        return key
    return key.removeprefix("agent:")


def _hold_due(held_at: str, now: datetime) -> bool:
    """True when a hold of ``held_at`` is due for a budget check
    (``HOLD_CHECK_INTERVAL``). A time that the app cannot read or compare
    is due."""
    try:
        return now - datetime.fromisoformat(held_at) >= HOLD_CHECK_INTERVAL
    except TypeError, ValueError:
        return True


def _refused(
    conn: sqlite3.Connection,
    day: str,
    budgets: list[tuple[str, int]],
    amount: int,
    agent_id: str | None,
) -> BudgetExceededError | None:
    """The refusal of a reservation of ``amount`` pico-USD, or ``None`` when
    it fits. ``budgets`` are the payers and their budgets, the harness last.
    The first budget that it does not fit refuses it."""
    for payer, budget in budgets:
        spent, held = _totals(conn, day, payer)
        if spent + held + amount <= budget:
            continue
        reserved = spent + amount <= budget
        kind = harness_kind(payer)
        if kind is not None:
            msg = _refusal(
                f"daily budget of the {kind} harness", budget, spent, held, amount
            )
            return BudgetExceededError(
                msg, "installation", payer=payer, reserved=reserved
            )
        name = (
            f"daily budget of agent {agent_id}"
            if payer == agent_id
            else f"daily budget of the parent agent {payer}"
        )
        msg = _refusal(name, budget, spent, held, amount)
        return BudgetExceededError(msg, "agent", payer=payer, reserved=reserved)
    return None


def _put_hold(
    conn: sqlite3.Connection, payer: str, day: str, needed: int, now: str
) -> None:
    """Store a refusal of a daily budget (TASK-131). The rows of an older
    budget day go."""
    with transaction(conn):
        conn.execute("DELETE FROM budget_holds WHERE budget_day != ?", (day,))
        conn.execute(
            "INSERT INTO budget_holds (payer, budget_day, needed_pusd, held_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (payer) DO UPDATE SET"
            " budget_day = excluded.budget_day,"
            " needed_pusd = excluded.needed_pusd, held_at = excluded.held_at",
            (payer, day, needed, now),
        )


def _ancestors(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    """The IDs of the ancestors of a sub-agent, the parent first (task-51.5)."""
    found: list[str] = []
    current: str | None = agent_id
    while current is not None:
        row = conn.execute(
            "SELECT parent_agent_id FROM agents WHERE id = ?", (current,)
        ).fetchone()
        current = None if row is None else row[0]
        if current is None or current in found or current == agent_id:
            break
        found.append(current)
    return found


# The agent and every sub-agent below it, also deleted ones (task-51.5).
_SUBTREE = (
    "agent_id IN (WITH RECURSIVE tree(id) AS (SELECT ?"
    " UNION SELECT a.id FROM agents a JOIN tree t ON a.parent_agent_id = t.id)"
    " SELECT id FROM tree)"
)


# The token columns of the use of today (TASK-162).
_USE_TOKENS = ("input_tokens", "cache_read_tokens", "output_tokens", "reasoning_tokens")


# The budget days of ``usage_week``, with today.
WEEK = 7


def _sources(
    conn: sqlite3.Connection, agent_id: str, day: str, start: str
) -> list[dict[str, Any]]:
    """What made the spend of ``day`` (TASK-210.23), the highest cost first:

    - ``model``: one row for each model that the agent itself called.
    - ``sub_agents``: each call of a sub-agent.
    - ``embeddings``: the embeddings of the agent itself.
    - ``home_assistant``: the HA calls since ``start``, the start of the day.
      HA costs nothing, so its cost is always 0.

    Each provider call is in exactly one row. A kind with no call has no row.
    """
    rows = [
        {
            "kind": str(r["kind"]),
            "name": r["name"],
            "calls": int(r["calls"]),
            "cost_usd": float(from_pusd(int(r["cost"]))),
        }
        for r in conn.execute(
            "SELECT CASE WHEN agent_id != ? THEN 'sub_agents'"  # noqa: S608 - fixed clauses
            " WHEN call_type = 'embedding' THEN 'embeddings' ELSE 'model' END AS kind,"
            " CASE WHEN agent_id = ? AND call_type != 'embedding'"
            " THEN provider || '/' || model END AS name,"
            " COUNT(*) AS calls, SUM(cost_pusd) AS cost FROM provider_calls"
            f" WHERE budget_day = ? AND {_SUBTREE}"
            " GROUP BY 1, 2 ORDER BY cost DESC, calls DESC, name",
            (agent_id, agent_id, day, agent_id),
        )
    ]
    ha = conn.execute(
        "SELECT COUNT(*) FROM tool_audit"
        " WHERE agent_id = ? AND created_at >= ? AND tool LIKE 'ha.%'",
        (agent_id, start),
    ).fetchone()[0]
    if ha:
        rows.append(
            {"kind": "home_assistant", "name": None, "calls": int(ha), "cost_usd": 0.0}
        )
    return rows


def _budget_data(state: BudgetState) -> dict[str, float]:
    """A budget state as the JSON of the usage routes."""
    return {
        "spent_usd": float(state.spent_usd),
        "reserved_usd": float(state.reserved_usd),
        "budget_usd": float(state.budget_usd),
    }


def _totals(conn: sqlite3.Connection, day: str, payer: str) -> tuple[int, int]:
    """Return (spent, reserved) in pico-USD of one payer: an agent, a
    harness (all agents of its kind, TASK-208.4, and the calls of no agent
    that name the kind, TASK-231.6).

    The totals of an agent include its sub-agents at every depth, because
    their spend counts toward its budget (task-51.5).
    """
    where, args = ("budget_day = ?", [day])
    kind = harness_kind(payer)
    if kind is not None:
        # An agent ID with no agents row reads as ``UNKNOWN_AGENT_KIND``.
        where += (
            " AND CASE WHEN agent_id IS NULL THEN harness ELSE COALESCE("
            "(SELECT a.kind FROM agents AS a WHERE a.id = agent_id), ?) END = ?"
        )
        args.extend([UNKNOWN_AGENT_KIND, kind])
    else:
        where += " AND " + _SUBTREE
        args.append(payer)
    spent = conn.execute(
        f"SELECT COALESCE(SUM(cost_pusd), 0) FROM provider_calls WHERE {where}",  # noqa: S608 - fixed clauses
        args,
    ).fetchone()[0]
    held = conn.execute(
        f"SELECT COALESCE(SUM(amount_pusd), 0) FROM budget_reservations WHERE {where}",  # noqa: S608 - fixed clauses
        args,
    ).fetchone()[0]
    return int(spent), int(held)
