"""The wake service of code agents (design-code-first 11.1, 12 and 13).

The service collects the wake reasons of each code agent and starts a
conversation turn only for them:

- **Intake.** The runtime reports each invocation record (``record``), each
  reload point that did not start (``failure``), each invalid
  ``agent.toml`` and each restored protected file. The chat reports each
  message (``chat``), and the scheduler each fire of a trigger with
  ``deliver = "conversation"`` (``trigger``, TASK-160). No invocation
  starts a turn: an intake only merges a reason into the pending wake of
  the agent (``wakes.Wake``). A turn starts at the next ``tick``, so a
  burst of failures merges into one turn.
  Only a chat message starts a turn at once: a person waits.
- **Timers.** ``tick`` checks the pending wakes against the pacing. The
  service has no wake schedule of its own: a conversation trigger of the
  agent is the only timed cause of a turn (TASK-160). ``check_attempts``
  closes the fix attempts that stayed quiet. ``check_dirty`` adds
  the ``commit_reminder`` reason for a tree that stays dirty for the
  reminder interval. ``check_stale_outputs`` adds one ``error`` reason for
  each new set of stale required outputs (TASK-126, see
  ``outputs/staleness.py``). It checks nothing during an HA outage and its
  grace time (TASK-136): the invocations that write the outputs wait for
  HA then.
- **HA outage** (TASK-136). A record with the failure ``ha_unavailable``
  adds no failure and no warnings: the handler failed because the HA state
  data was not current. It does not count toward a fix attempt or a repair
  issue. Its attention request still merges.
- **Turns.** A turn goes to the bound ``TurnStarter``. One turn runs at a
  time for each agent. Reasons that arrive during a turn join it before
  its next model request (``deliver``, TASK-80.3). A reason that arrives
  after its last request starts the next turn. With no starter bound, the
  wakes stay pending, and nothing counts against the limits.
- **Issues turns** (TASK-82.4). Errors, invalid results, attention
  requests and warnings wait in the pending wake, merged by fingerprint.
  ``wakes.admit`` paces them with fixed values: at most one issues turn in
  10 minutes, a backoff for a fingerprint that an issues turn already took
  (x1.5 for each delivery, from 10 minutes, at most 2 hours), and at most
  one turn of warnings alone in 24 hours. Warnings join any turn. Each
  delivery counts in the fingerprint row (``wake_store.mark_shown``).
- **Fix attempts.** The runtime reports each reload point with its reason
  (``reload_point``), and the time when the new worker takes over
  (``adopted``). Only a reload that the turn makes (``TURN_RELOADS``)
  starts a fix attempt for each fingerprint of the turn. The same
  fingerprint from the reload itself after the reload point fails the
  attempt. The same fingerprint from an invocation fails it only when the
  invocation started after the new worker took over: an invocation of the
  old worker does not count. One turn fails at most one attempt of a
  fingerprint. An attempt with no such failure for ``QUIET_RESET`` (24
  hours) after the new worker took over ends as a success, and its row
  goes.
- **Repair issue.** The app counts each issues turn that took a
  fingerprint and after which the fingerprint failed again: a failed fix
  attempt, or, with no open attempt, any failure after the last delivery.
  So an issues turn that does not change the code counts too. Each turn
  counts once. After ``REPAIR_AFTER`` (3) such turns, the app raises an
  HA repair issue for the fingerprint (``blocked`` on the link): a
  notification only. The failures still wake the agent. The issue clears
  when the row goes after 24 quiet hours, or when the operator clears it
  (``unblock``).
- **Fingerprint churn** (TASK-202). Agent code that changes its failure
  fingerprint after each reload never reaches the count above. At the
  start of each issues turn, the app reads the issues turns of the last
  ``QUIET_RESET`` (``churn_streak``). After ``REPAIR_AFTER`` turns in a row
  that reloaded the code, each followed by an issues turn with no fewer
  failure fingerprints and a new one, the app raises the repair issue for
  the agent: the reserved fingerprint ``CHURN_FINGERPRINT`` gets a repair
  issue. Each later issues turn keeps it. It clears after ``QUIET_RESET``
  with no issues turn, or by ``unblock``. After ``unblock`` the count
  starts again after the turn that raised the issue (``failed_turn``).
- **Lost turns.** A turn that fails or that the app stop interrupts puts
  its chat messages back into the pending wake: they
  come only once. The next tick retries them, not the end of the failed
  turn. After ``MAX_REQUEUES`` failed turns in a row with such items, the
  app drops them and logs a warning, so a provider that is down cannot
  loop. Failed turns of other reasons do not count.
- **Chat tickets.** The chat of the management UI sends each message of a
  code agent with its invocation ID (``send_chat``, TASK-68). The message
  merges into the pending wake once: a second send of the same ID (after
  an app restart) only waits again. When a turn that ended ok holds the
  ID, the second send ends at once with the reply of that turn
  (``code_turns.reply``), so the message never runs twice. The ticket of
  a waiting message ends with an error when the agent or ``code_agents``
  goes off (``check_chats``), and a cancel removes the message from the
  wake (``drop_chat``). The ticket of the message ends when a
  turn that holds it ends ok (with the final text of the turn as the
  reply), or when the app drops it after ``MAX_REQUEUES`` failed turns. A
  turn that fails or stops puts the message back, and its ticket waits
  again. ``chat_state`` tells the chat if the message waits (and why) or
  if its turn runs.
- **Budget.** With ``budget_left``, no turn starts while a daily budget
  that the agent pays from is spent (the agent, an ancestor or the
  installation): the wake stays pending, so a chat message is not
  dropped. The next tick tries again. A turn that the budget stops during
  the run does not count toward ``MAX_REQUEUES`` (its error starts with
  ``budget: ``). The refusal of the meter keeps the budget spent until
  it is free again (TASK-131): a new budget day, a higher budget or freed
  reservations. So no turn row starts while the budget stays spent, and
  the ``resume`` of the stopped turn starts one turn when it is free.
  A change of an agent or of the settings checks the pending wakes at once
  (``code/component.py``), so a budget increase does not wait for the
  tick.
- **Provider wait** (TASK-169). A turn that fails on a spent provider
  quota or spend limit, or on a provider rate limit
  (``errors.provider_unavailable``), keeps its wake reasons by the
  restore rule below. It gets the ``resume`` reason with the cause
  ``provider``, the count of such stops in a row (``retries``) and the
  earliest time of the next turn (``retry_at``). The wait is
  ``PROVIDER_WAIT_START`` times 2 to the power
  ``retries - 1``, at most ``PROVIDER_WAIT_CAP``, or the ``retry_after``
  of the provider when that is longer (also at most the cap). No turn
  starts before ``retry_at``, also not for a new reason: the provider
  refuses the calls of each turn. The next turn after ``retry_at`` is the
  probe. A refused call costs nothing (``meter.py``). Such a turn does not
  count toward ``MAX_REQUEUES`` (its error starts with ``provider: ``),
  and it adds no resume attempt: the wait has no end, as a spent budget.
  When the app stops during the probe turn, the ``interrupted`` resume
  replaces the ``provider`` resume, so ``retries`` starts at 1 again.
- **Restore rule** (review B1 of TASK-169). A provider stop and a budget
  stop choose by ``TurnOutcome.snapshot``. A snapshot is a complete
  snapshot of the history that the run of the stopped turn left. With a
  snapshot, the next turn continues from it, and that history already
  holds the prompt and the tool calls of the stopped turn. So only the
  chat messages go back, for their reply tickets. Without a snapshot
  (the first model request failed), each reason of the turn goes back
  into the pending wake (``Wake.restore``): triggers, failures,
  attention, warnings, the commit reminder and chat. So the agent gets
  each reason one time.
- **Budget check** (TASK-164). With ``holds`` and an ``estimator``, each
  tick checks the holds of the meter that are due
  (``meter.HOLD_CHECK_INTERVAL``, 30 minutes from the refusal or the last
  check) and whose budget has rest. The check starts no turn, makes no
  provider call and writes no chat message. For each due hold, the
  estimator estimates the first model call of the next turn of each
  agent with a pending wake that pays from the budget
  (``ConversationRunner.next_call_pusd``), with the model of the oldest
  chat message of the wake (``first_model``), else the model of the
  definition. The waker adds ``NEXT_CALL_MARGIN_PERCENT`` to each estimate:
  the next turn prompt can be larger than the prompt of the known request.
  The check classifies the agents first. It estimates only the pending
  agents of a hold that can settle. It settles the hold of an agent before
  the holds of its ancestors and of the installation. A pending agent is
  ready when no other spent budget stops it: a budget with no rest, a hold
  that is not due, or a hold that this check keeps. Per hold:

  - An enabled code agent that pays from the budget runs a turn: the hold
    stays as it is until the next tick.
  - One or more known estimates of ready agents: their sum decides. The
    same tick starts all ready agents, and they can all reserve before
    the first call of one ends. The meter deletes the hold when the sum
    fits the rest. Else the hold stays with the sum and the time of the
    check. An agent with no known estimate (after an app start, before its
    first turn) does not end a hold that a known estimate keeps.
  - Only ready agents with no known estimate: the hold ends, as a plain
    expiry.
  - Code agents pay from the budget, but none is ready (no pending wake,
    or another budget stops it): the hold stays as it is. It stays due, so
    the first tick with a ready agent checks it.
  - No enabled code agent pays from the budget (a pipeline or router
    refusal): the hold ends, as a plain expiry.

  The meter changes a hold only while its ``held_at`` is the time that the
  check read (compare and set), so a refusal during the check is not lost.
  The hold stays in ``spent_budgets`` until a check deletes it, so the
  repair issue does not flap.
- **Operator turns** (TASK-142). While only the budget of the agent or of
  an ancestor is spent and the installation budget is free
  (``operator_left``), the flagged chat messages start an operator turn.
  The chat route sets the typed flag ``operator`` of the invocation, and
  ``send_chat`` stores it in the message. The turn takes the flagged chat
  messages only, and ``deliver`` adds only flagged chat messages to it. A
  message with no flag (for example from before the upgrade) waits. Each
  other reason (an event, a schedule, an error, a ``resume``, a goal
  follow-up) stays pending until
  the budget is free. The turn runs under ``current_operator`` of the
  meter, so its calls skip the budget of the agent and of its ancestors.
  The meter still records them. Each turn and each compaction sets the
  value explicitly, so a later turn never inherits it.
- **Held chat messages** (TASK-151). The router sends the chat messages of
  an agent one at a time. When the budget or a provider wait holds a
  message (its reason is ``BUDGET_HELD`` or ``PROVIDER_HELD``), its
  ticket calls ``on_held``, and the router frees the
  chat queue. When a turn takes the held message, its ticket calls
  ``on_taken``, and the router holds the chat queue again. A message that
  arrives after the budget is free, but before the turn of the held
  messages starts (at most one tick), can join that turn, as a message
  joins any turn that starts with it. A held message keeps its place
  in the pending wake, so the held messages run in their order when the
  budget is free. A later flagged message reaches the waker and starts an
  operator turn. A provider wait (``PROVIDER_HELD``) starts no operator
  turn: no turn starts before ``retry_at``. The later messages join the
  next turn after ``retry_at``.

With the setting ``code_agents`` off, each intake and each timer does
nothing, and ``blocked`` returns nothing. ``blocked`` lists the
fingerprints with a repair issue.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, tzinfo
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app import json_text
from hagent_app.agents import store as agent_store
from hagent_app.agents.models import AgentNotFoundError
from hagent_app.agents.service import AgentReader
from hagent_app.code import history, wake_store
from hagent_app.code.contract import fingerprint_part
from hagent_app.code.message_model import (
    MODEL_KEY,
    first_model,
    hold_other_models,
    wake_model,
)
from hagent_app.code.wake_store import FingerprintRow
from hagent_app.code.wakes import DAY, Failure, Wake, WarningEntry, admit
from hagent_app.harness.kinds import CODE
from hagent_app.providers.errors import provider_request_id
from hagent_app.providers.meter import (
    DueHold,
    OperatorTurn,
    SpentBudget,
    current_operator,
)
from hagent_app.settings.model import DEFAULT_COMMIT_REMINDER_HOURS
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    import sqlite3
    from decimal import Decimal

    from hagent_app.agents.definition import TurnLimits
    from hagent_app.agents.models import Agent
    from hagent_app.code.precompaction import Plan
    from hagent_app.code.records import CodeRecord
    from hagent_app.ha.state_cache import OutageView
    from hagent_app.http.events import ChangeEvents
    from hagent_app.outputs.staleness import StaleOutput
    from hagent_app.repos.service import RepoService
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)


class _NoMergeError(Exception):
    """Rolls back a merge whose ``also`` step returned False."""


TICK_SECONDS = 30.0
SCHEDULE_CHECK_SECONDS = 60.0
DIRTY_CHECK_SECONDS = 15 * 60.0
# The most changed paths that a commit reminder shows.
MAX_REMINDER_FILES = 50
# The change event topic of the wake state of an agent.
TOPIC = "code_wakes"
# The reload reasons of the reloads that a conversation turn makes: the
# tool ``code.reload`` and the reload at the end of the turn (TASK-66.8.2).
# Only these reloads start fix attempts. A reload at the end of the worker
# life, at app start, after a core change or after an environment change
# does not.
# ``commit``: a commit of ``git.commit`` during a turn (TASK-66.8.4).
TURN_RELOADS = frozenset({"code_reload", "commit", "turn_end"})
BUDGET_HELD = (
    "a daily budget of the agent or of the installation is spent; the "
    "message waits until the budget allows a turn"
)
# The chat state of a message in an operator turn while the budget of the
# agent is spent (TASK-142).
OPERATOR_RUNS = (
    "the daily budget of the agent is spent; your message runs because a "
    "person sent it, and its cost still counts toward the budget"
)
# The most failed or interrupted turns in a row that put their request
# decisions and chat messages back into the pending wake.
MAX_REQUEUES = 20
# The most app stops in a row of one resumed turn (TASK-80.4).
MAX_RESUMES = 20
# The wait after a turn that a provider quota or rate limit stopped
# (TASK-169): ``PROVIDER_WAIT_START`` x 2^(retries - 1), at most
# ``PROVIDER_WAIT_CAP``.
PROVIDER_WAIT_START = timedelta(minutes=1)
PROVIDER_WAIT_CAP = timedelta(hours=1)
# The chat state of a message while the provider refuses the calls.
PROVIDER_HELD = (
    "the provider refuses the calls of the agent (a spent quota or a rate "
    "limit); the message waits for the next try"
)
# The most goal follow-up turns in a row (review B2-R1). After them, the
# goal waits for the next other wake reason. Runaway detectors only
# (TASK-117): the cost budget is the real guardrail.
MAX_GOAL_FOLLOW_UPS = 100
# The issues turns that did not fix a fingerprint before the app raises an
# HA repair issue for it (TASK-82.4). A notification only.
REPAIR_AFTER = 3
# A fingerprint with no failure for this time starts again: its deliveries,
# its failed fix attempts and its repair issue go.
QUIET_RESET = timedelta(hours=24)
# The reserved fingerprint of the repair issue for fingerprint churn
# (TASK-202): issues turns that reload the code, while the count of failure
# fingerprints does not fall and new fingerprints come. Agent code cannot
# make it: an agent fingerprint starts with its failure kind.
CHURN_FINGERPRINT = "churn:issues_turns"

# Fingerprints of failures on the side of the app, not of the agent code.
# A conversation turn cannot fix them, so they add no wake reason.
APP_SIDE = frozenset(
    {
        "start:off",
        "start:sandbox_unavailable",
        "start:repository",
        "start:environment_missing",
        "start:max_workers",
    }
)


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    """The end of a turn.

    ``ok`` False: the turn failed (``error`` says why). ``reloaded`` True:
    the turn made a reload point. The turn record keeps it. The fix
    attempts come from ``Waker.reload_point``, which the runtime calls at
    the reload point itself.
    """

    ok: bool = True
    reloaded: bool = False
    error: str | None = None
    # The final text of the model, for the chat messages of the turn. It is
    # no part of the identity of the outcome.
    reply: str | None = field(default=None, compare=False)
    # The daily budget stopped the turn. Its error starts with
    # ``BUDGET_PREFIX``, so it does not count toward ``MAX_REQUEUES``.
    held: bool = field(default=False, compare=False)
    # The provider request ID of the provider error that ended the turn
    # (TASK-91), or None.
    request_id: str | None = field(default=None, compare=False)
    # The goal of the turn stays active (review B2): ``"open"`` with a step
    # to do. ``None``: no goal, or the plan says the goal is met.
    goal: str | None = field(default=None, compare=False)
    # The turn moved its plan on (``plan_progress``).
    progress: bool = field(default=False, compare=False)
    # A spent provider quota or a provider rate limit stopped the turn
    # (TASK-169). Its error starts with ``PROVIDER_PREFIX``, so it does not
    # count toward ``MAX_REQUEUES``.
    unavailable: bool = field(default=False, compare=False)
    # The wait in seconds that the provider asked for, or None.
    retry_after: float | None = field(default=None, compare=False)
    # The run of the turn left a complete snapshot (review B1 of TASK-169).
    # The next turn continues from it, and its history holds the prompt of
    # this turn. A provider or budget stop with a snapshot puts back only
    # its chat messages; a stop without one puts back each reason.
    snapshot: bool = field(default=False, compare=False)


@dataclass(frozen=True, slots=True)
class ChatReply:
    """The end of the ticket of one chat message."""

    ok: bool
    text: str | None = None
    error: str | None = None
    turn_id: int | None = None
    # A stable error code when the ticket ended without a reply.
    code: str | None = None


class ChatRefusedError(RuntimeError):
    """The wake service cannot take a chat message. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(slots=True)
class _ChatWait:
    agent_id: str
    future: asyncio.Future[ChatReply]
    # "pending" (in the pending wake) or "running" (in the running turn).
    state: str = "pending"
    reason: str | None = None
    turn_id: int | None = None
    # The typed operator flag of the message (TASK-142).
    operator: bool = False
    # The hold signals of the router (TASK-151). ``on_held`` runs each time
    # the budget holds the message: the router then frees the chat queue for
    # the next message. ``on_taken`` runs each time a turn takes the held
    # message: the router then holds the chat queue again.
    on_held: Callable[[], None] | None = None
    on_taken: Callable[[], None] | None = None
    # True after ``on_held`` and before ``on_taken``.
    held: bool = False

    def set_reason(self, reason: str | None) -> None:
        """Set the reason of a pending message. A change to ``BUDGET_HELD``
        or ``PROVIDER_HELD`` calls ``on_held``."""
        self.reason = reason
        if reason in (BUDGET_HELD, PROVIDER_HELD) and not self.held:
            self.held = True
            self._signal(self.on_held)

    def take(self, turn_id: int, reason: str | None) -> None:
        """A turn takes the message. A held message calls ``on_taken``."""
        self.state, self.turn_id, self.reason = "running", turn_id, reason
        if self.held:
            self.held = False
            self._signal(self.on_taken)

    @staticmethod
    def _signal(hook: Callable[[], None] | None) -> None:
        if hook is None:
            return
        try:
            hook()
        except Exception:
            _LOG.exception("the hold signal of a chat message failed")


# The margin on the estimate of the next call at a budget check (TASK-164,
# review N5): the next turn prompt gets the update events, the state and
# the open requests of its own time, so it can be larger than the prompt of
# the known request. The waker does not build the real prompt: that build
# reads and changes the turn state.
NEXT_CALL_MARGIN_PERCENT = 10


@dataclass
class _Payer:
    """An enabled code agent that pays from a due hold, at the budget check
    (TASK-164). ``state`` is ``busy`` (it runs a turn), ``idle`` (no
    pending wake, or another spent budget stops it) or ``pending``.
    ``depth`` is the number of budgets it pays from, from the hold to the
    installation, by due hold."""

    agent: Agent
    state: str
    depth: dict[str | None, int]


def _hold_depth(hold: DueHold, payers: Sequence[_Payer]) -> int:
    """The depth of ``hold`` in the budget chain of its agents: the
    budget of an agent before the budgets of its ancestors, the
    installation last. 0 when no code agent pays from it."""
    found = [p.depth[hold.payer] for p in payers if hold.payer in p.depth]
    return max(found, default=0)


class BudgetHolds(Protocol):
    """The holds of the meter (TASK-164, ``providers/meter.py``)."""

    async def due_holds(self) -> list[DueHold]:
        """The holds that are due for a budget check."""
        ...

    async def payers(self, agent_id: str) -> list[str | None]:
        """The budgets that the calls of ``agent_id`` pay from."""
        ...

    async def spent_budgets(self, agent_id: str) -> Sequence[SpentBudget]:
        """The spent budgets that stop the calls of ``agent_id``."""
        ...

    async def settle_hold(self, hold: DueHold, needed_pusd: int | None) -> bool | None:
        """Delete the hold when ``needed_pusd`` fits or is ``None``, else
        store it. ``None`` when a newer refusal changed the hold."""
        ...


class CallEstimator(Protocol):
    """Estimates the first call of the next turn (TASK-164). The
    conversation runner binds it."""

    async def next_call_pusd(
        self, agent: Agent, model: Mapping[str, Any] | None
    ) -> int | None:
        """The reservation of the call in pico-USD with the model choice
        ``model`` (else the model of the definition), or ``None``."""
        ...

    def forget(self, agent_id: str) -> None:
        """Drop what the estimator keeps of a deleted agent."""
        ...


class TurnStarter(Protocol):
    """Runs one conversation turn (TASK-66.8.2 binds the runner)."""

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        """Run the turn of ``wake`` and return its outcome."""
        ...


class CacheCompactor(Protocol):
    """Compacts a conversation before its prompt cache expires (TASK-99,
    ``code/precompaction.py``). The conversation runner binds it."""

    async def cache_plan(self, agent: Agent) -> Plan | None:
        """The compaction that is due now, or ``None``."""
        ...

    async def compact_before_expiry(self, agent: Agent, plan: Plan) -> str:
        """Run the compaction of ``plan``. Return its action."""
        ...


@dataclass(slots=True)
class WakeParts:
    """The parts of the app that the service uses.

    - ``enabled``: false once the runtime closes (code agents are always
      on, TASK-82.1).
    - ``commit_reminder_hours``: the ``commit_reminder_hours`` setting of
      the code harness (TASK-82.1). The definition field
      ``turns.commit_reminder_hours`` of an agent wins when it is set.
    - ``repos``: the repository service, for the dirty check.
    - ``next_conversation``: the next due time of the conversation
      triggers of an agent, or ``None`` (TASK-160). The cache expiry check
      uses it.
    - ``budget_left``: the rest of the daily budget of an agent in USD, or
      ``None`` when the app cannot tell. 0 or less while a budget that the
      agent pays from is spent (TASK-131). With it, no turn starts while
      the budget is spent.
    - ``operator_left``: the rest of the budget that an operator turn of
      an agent pays from (TASK-142): the budget of its harness only. 0 or
      less while it is spent, ``None`` when the app cannot tell. Without
      it, a spent budget holds the chat messages too.
    - ``stale_outputs``: the stale required outputs of an agent in its
      current mode (TASK-126), or ``None`` to check none.
    - ``outages``: the HA outage view of the state cache, or ``None``
      (TASK-136).
    - ``holds``: the holds of the meter, for the budget check (TASK-164),
      or ``None`` to check none.
    - ``now``: the clock (tests set it).
    """

    db: Database
    enabled: Callable[[], bool]
    repos: Callable[[], RepoService | None] = lambda: None
    next_conversation: Callable[[str], Awaitable[datetime | None]] | None = None
    time_zone: Callable[[], tzinfo] = lambda: UTC
    events: ChangeEvents | None = None
    budget_left: Callable[[str], Awaitable[Decimal | None]] | None = None
    operator_left: Callable[[str], Awaitable[Decimal | None]] | None = None
    stale_outputs: (
        Callable[[Agent, datetime], Awaitable[Sequence[StaleOutput]]] | None
    ) = None
    outages: Callable[[], OutageView | None] = lambda: None
    holds: BudgetHolds | None = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    commit_reminder_hours: Callable[[], int] = lambda: DEFAULT_COMMIT_REMINDER_HOURS


@dataclass(slots=True)
class _Intake:
    """The result of one intake: whether the repair state changed."""

    blocked: bool = False
    cleared: bool = False


@dataclass(slots=True)
class _Started:
    turn_id: int
    wake: Wake
    # An operator turn (TASK-142): chat messages only, while the budget of
    # the agent is spent. Its calls skip the budget of the agent.
    operator: bool = False
    # The chat messages that started the turn. The others joined it later
    # (``deliver``): an operator stop puts those back (TASK-161).
    first_chat: frozenset[str] = frozenset()


@dataclass(slots=True)
class _State:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task[None] | None = None
    # True while ``task`` is a cache expiry compaction (TASK-99), not a turn.
    compacting: bool = False
    # The running turn, and whether a reload point came during it.
    turn: _Started | None = None
    reloaded: bool = False
    # Why the last start check started no turn, for the chat.
    held: str | None = None
    # Why the app cancels the running turn on purpose (review B3): the
    # agent went off or away, or ``code_agents`` went off. Such a turn
    # does not resume.
    stop: str | None = None
    # The starter of the running turn returned, and ``_end`` stores the
    # end. A stop then waits for the end and does not cancel (review S-R2).
    ending: bool = False


# The record failures that become a wake failure of the kind ``error``.
# Old records can hold ``missing_output`` (TASK-108); TASK-126 replaced that
# check with the stale-outputs warning, so no new record gets it.
_ERROR_FAILURES = frozenset({"exception", "limit", "start", "outputs"})
# The record failure of an HA outage (TASK-136): no wake reason.
OUTAGE_FAILURE = "ha_unavailable"


# The source of a stale-outputs warning (TASK-126).
STALE_SOURCE = "stale_outputs"


def stale_fingerprint(stale: Sequence[StaleOutput]) -> str:
    """``stale_outputs:<keys>``: the sorted keys, joined by commas."""
    keys = ",".join(sorted(s.key for s in stale))
    return f"{STALE_SOURCE}:{fingerprint_part(keys)}"


# Up to this many minutes, a duration of the warning text shows minutes.
_SHOW_MINUTES = 120


def _minutes(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return f"{int(seconds)} s"
    if minutes < _SHOW_MINUTES:
        return f"{minutes} min"
    return f"{minutes // 60} h"


def stale_text(stale: Sequence[StaleOutput], now: datetime) -> str:
    """The text of a stale-outputs warning: each key, how long it had no
    write, its duration, and what the agent must do."""
    parts = []
    for item in sorted(stale, key=lambda s: s.key):
        since = datetime.fromisoformat(item.since)
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        age = _minutes((now - since).total_seconds())
        parts.append(
            f"{item.key} (no write for {age}, duration {_minutes(item.seconds)})"
        )
    return (
        "these required outputs are stale: "
        + ", ".join(parts)
        + ". Agents must keep each required output up to date: write each "
        "value, or confirm an unchanged value (send it again), within its "
        "staleness duration (agent.toml: stale_after_seconds of the output "
        "or of [freshness]). Set required = false on an output that does not "
        "need this."
    )


# A cleared stale-outputs warning warns again for a set with no new key only
# after it stayed clear this long (a runaway guard: an output that goes
# stale and fresh again and again starts at most one turn per hour).
STALE_REWARN_HOLD = timedelta(hours=1)


def _drop_pending(
    conn: sqlite3.Connection, agent_id: str, fingerprint: str, at: str
) -> None:
    row = wake_store.load(conn, agent_id)
    if fingerprint in row.wake.failures:
        row.wake.drop_fingerprint(fingerprint)
        wake_store.save(conn, agent_id, row, at)


def _stale_decision(
    conn: sqlite3.Connection,
    agent_id: str,
    stale: Sequence[StaleOutput],
    now: datetime,
) -> str | None:
    """Update the stored warning of the agent for the stale outputs at
    ``now``. Return the fingerprint to report, or ``None``. The caller holds
    a transaction.

    - No stale output: an open warning clears, and its waiting reason goes.
    - A set with a key that the last reported set does not have: report it
      at once.
    - Another set (no new key): no report while the warning is open, or
      while it was clear for less than ``STALE_REWARN_HOLD`` (it opens
      again). After the hold, report it.
    - The same set, still open: report it once more when a fix attempt is
      open on it and the new worker took over at least one staleness
      duration ago, so that the attempt fails (``_fails_attempt``).
    """
    at = now.isoformat()
    row = wake_store.get_stale(conn, agent_id)
    keys = sorted({s.key for s in stale})
    if not keys:
        if row is not None and row.cleared_at is None:
            row.cleared_at = at
            wake_store.put_stale(conn, row)
            _drop_pending(conn, agent_id, row.fingerprint, at)
        return None
    if row is not None and set(keys) <= set(row.keys):
        if row.cleared_at is None:
            return _recheck(conn, row, keys, stale, now)
        if now - datetime.fromisoformat(row.cleared_at) < STALE_REWARN_HOLD:
            row.cleared_at = None
            wake_store.put_stale(conn, row)
            return None
    fingerprint = stale_fingerprint(stale)
    if row is not None and row.fingerprint != fingerprint:
        # A reason of the old set that still waits is out of date.
        _drop_pending(conn, agent_id, row.fingerprint, at)
    wake_store.put_stale(conn, wake_store.StaleRow(agent_id, fingerprint, keys, at))
    return fingerprint


def _recheck(
    conn: sqlite3.Connection,
    row: wake_store.StaleRow,
    keys: list[str],
    stale: Sequence[StaleOutput],
    now: datetime,
) -> str | None:
    """The fingerprint of an open warning to report once more for its open
    fix attempt, or ``None``."""
    if keys != sorted(row.keys):
        return None
    fp = wake_store.get_fingerprint(conn, row.agent_id, row.fingerprint)
    if (
        fp is None
        or fp.attempt_at is None
        or fp.adopted_at is None
        or row.recheck_attempt == fp.attempt_at
    ):
        return None
    wait = timedelta(seconds=max(s.seconds for s in stale))
    if now - datetime.fromisoformat(fp.adopted_at) < wait:
        return None
    row.recheck_attempt = fp.attempt_at
    wake_store.put_stale(conn, row)
    return row.fingerprint


def failure_of(record: CodeRecord) -> Failure | None:
    """The wake failure of an invocation record, or ``None``.

    A cancelled invocation and a failure of the app side give none.
    """
    fingerprint = record.fingerprint
    if fingerprint is None or fingerprint in APP_SIDE:
        return None
    if record.failure == "cancelled":
        return None
    if record.status == "invalid":
        result = None
        if record.result is not None:
            result = json_text.dumps(record.result, ensure_ascii=False)
        return Failure(
            fingerprint=fingerprint,
            kind="invalid_result",
            at=record.started_at,
            invocation_id=record.invocation_id,
            commit=record.commit_sha,
            dirty=record.dirty,
            validation_errors=record.validation_errors,
            result=result,
        )
    if record.failure not in _ERROR_FAILURES:
        return None
    return Failure(
        fingerprint=fingerprint,
        kind="error",
        at=record.started_at,
        invocation_id=record.invocation_id,
        commit=record.commit_sha,
        dirty=record.dirty,
        case=record.error,
    )


def _fails_attempt(fp: FingerprintRow, failure: Failure) -> bool:
    """True if ``failure`` fails the open fix attempt of ``fp``.

    A failure of the reload itself counts from the reload point on. A
    failure of an invocation counts only from the time when the new worker
    took over: an invocation of the old worker does not count.
    """
    if fp.attempt_at is None or failure.at < fp.attempt_at:
        return False
    if failure.source != "invocation":
        return True
    return fp.adopted_at is not None and failure.at >= fp.adopted_at


def _failed_again(fp: FingerprintRow, failure: Failure) -> bool:
    """True if ``failure`` shows that the last issues turn that took ``fp``
    did not fix it. Close a failed fix attempt.

    With an open fix attempt, only a failure that fails the attempt counts
    (``_fails_attempt``). With no open attempt, each failure after the last
    delivery counts: the issues turn did not try a fix, or its fix did not
    help.
    """
    if fp.attempt_at is not None:
        if not _fails_attempt(fp, failure):
            return False
        fp.failed_code = fp.attempt_code
        fp.attempt_at = None
        fp.attempt_code = None
        fp.adopted_at = None
        return True
    return fp.shown_at is not None and failure.at >= fp.shown_at


def _quiet_success(fp: FingerprintRow, at: str, quiet: timedelta) -> bool:
    """True if ``fp`` had no failure for ``quiet`` before the failure at
    ``at``: after the new worker of its open fix attempt took over, or, with
    no open attempt, after its last failure. The failure at ``at`` then
    starts a new incident. A row with a repair issue starts again too."""
    if fp.attempt_at is None:
        since = fp.last_at
    elif fp.adopted_at is None:
        return False
    else:
        since = fp.adopted_at
    # ty: the waker writes each time as aware UTC ISO text, so both are aware.
    return datetime.fromisoformat(at) - datetime.fromisoformat(since) >= quiet  # ty: ignore[unsupported-operator]


def _issues_turns(
    conn: sqlite3.Connection,
    agent_id: str,
    turn_id: int,
    since: str,
    min_id: int = 0,
) -> list[tuple[frozenset[str], bool]]:
    """The issues turns of an agent up to ``turn_id`` that started at
    ``since`` or later, newest first, at most ``REPAIR_AFTER`` + 1: the
    failure fingerprints of each wake and whether the turn reloaded the
    code (TASK-202). Only turns with an id above ``min_id`` count."""
    rows = conn.execute(
        "SELECT wake, reloaded FROM code_turns WHERE agent_id = ? AND id <= ? "
        "AND id > ? AND started_at >= ? "
        "AND json_array_length(wake, '$.failures') > 0 "
        "ORDER BY id DESC LIMIT ?",
        (agent_id, turn_id, min_id, since, REPAIR_AFTER + 1),
    ).fetchall()
    found: list[tuple[frozenset[str], bool]] = []
    for wake, reloaded in rows:
        failures = json.loads(wake).get("failures") or []
        names = frozenset(str(f.get("fingerprint")) for f in failures)
        found.append((names, bool(reloaded)))
    return found


def churn_streak(turns: Sequence[tuple[frozenset[str], bool]]) -> int:
    """The issues turns in a row, newest first, that did not reduce the
    failures with a reload (TASK-202). One pair of turns counts when the
    older turn reloaded the code, and the newer turn has at least as many
    failure fingerprints and at least one new fingerprint. A newer turn
    with only old fingerprints is the case of the repair count of each
    fingerprint (``_failed_again``)."""
    streak = 0
    for (newer, _), (older, reloaded) in pairwise(turns):
        if not reloaded or len(newer) < len(older) or newer <= older:
            break
        streak += 1
    return streak


def _churn(
    conn: sqlite3.Connection, agent_id: str, turn_id: int, wake: Wake, now: datetime
) -> _Intake:
    """Check the fingerprint churn of an agent at the start of its turn
    ``turn_id`` with ``wake`` (TASK-202). Only an issues turn (a wake with
    failures) changes something. After ``REPAIR_AFTER`` issues turns in a
    row (``churn_streak``), raise the repair issue of the agent: a row of
    ``CHURN_FINGERPRINT`` with a repair issue. Each later issues turn keeps
    the issue. It clears after ``QUIET_RESET`` with no issues turn, or when
    the operator clears it. After an operator clear the row stays with no
    repair issue. The streak then counts only the issues turns after the
    turn that raised the issue (``failed_turn``), so the churn raises the
    issue again. Call it in the transaction of the turn start."""
    intake = _Intake()
    if not wake.failures:
        return intake
    at = now.isoformat()
    since = (now - QUIET_RESET).isoformat()
    fp = wake_store.get_fingerprint(conn, agent_id, CHURN_FINGERPRINT)
    if fp is not None and fp.last_at < since:
        wake_store.delete_fingerprint(conn, agent_id, CHURN_FINGERPRINT)
        intake.cleared = fp.blocked_at is not None
        fp = None
    if fp is not None and fp.blocked_at is not None:
        fp.last_at = at
        fp.blocked_count += 1
        wake_store.put_fingerprint(conn, fp)
        return intake
    min_id = 0 if fp is None or fp.failed_turn is None else fp.failed_turn
    streak = churn_streak(_issues_turns(conn, agent_id, turn_id, since, min_id))
    if streak < REPAIR_AFTER:
        if fp is not None:
            # Cleared by the operator: keep the row fresh, so that
            # ``failed_turn`` stays the lower bound of the streak.
            fp.last_at = at
            wake_store.put_fingerprint(conn, fp)
        return intake
    wake_store.put_fingerprint(
        conn,
        FingerprintRow(
            agent_id,
            CHURN_FINGERPRINT,
            failed_attempts=REPAIR_AFTER,
            failed_turn=turn_id,
            blocked_at=at,
            blocked_count=1,
            last_at=at,
        ),
    )
    intake.blocked = True
    return intake


def provider_wait(retries: int, retry_after: float | None = None) -> timedelta:
    """The wait before the next turn after ``retries`` turns in a row that a
    provider quota or rate limit stopped (TASK-169, module docstring)."""
    # Above 12 stops the wait is at the cap; the power stays small.
    wait = PROVIDER_WAIT_START * (1 << min(max(retries, 1) - 1, 12))
    if retry_after is not None:
        wait = max(wait, timedelta(seconds=retry_after))
    return min(wait, PROVIDER_WAIT_CAP)


def provider_retry_at(wake: Wake) -> datetime | None:
    """The earliest time of the next turn while the provider refuses the
    calls (the ``retry_at`` of a ``resume`` reason with the cause
    ``provider``), or ``None``. A time that the app cannot read is
    ``None``: the turn starts."""
    resume = wake.resume
    if resume is None or resume.get("cause") != "provider":
        return None
    try:
        return datetime.fromisoformat(str(resume.get("retry_at")))
    except ValueError:
        return None


def _resume(  # noqa: PLR0913 - one argument for each part of the reason
    conn: sqlite3.Connection,
    agent_id: str,
    turn_id: int,
    wake: Wake,
    *,
    cause: str,
    now: str,
    retry_after: float | None = None,
) -> bool:
    """Add the ``resume`` reason for a turn that something outside the agent
    stopped (TASK-80.4): an app stop (``interrupted``), the daily budget
    of the agent or of the installation (``budget``), or a provider quota
    or rate limit (``provider``, TASK-169). The next turn
    continues its work from the last safe step of the history. A turn that
    resumes and stops again counts one more attempt; after ``MAX_RESUMES``
    app stops in a row, the app adds no more.
    A budget stop adds no attempt: the budget holds the next turn until it
    is free again. A provider stop adds no attempt either. It counts the
    provider stops in a row (``retries``) and sets the earliest time of the
    next turn (``retry_at``, ``provider_wait``). An ``interrupted`` resume
    replaces a ``provider`` resume, so ``retries`` starts at 1 again after
    an app stop. ``earlier`` keeps the IDs
    of the stopped turns before
    it in a row, so that the next turn lists their cut-off calls too
    (review S-R4). The caller holds a transaction. Return True if it added
    the reason."""
    attempt = 1
    earlier: list[int] = []
    if wake.resume is not None and wake.resume.get("cause") != "goal":
        attempt = int(wake.resume.get("attempt", 1))
        if cause == "interrupted":
            attempt += 1
        before = [int(t) for t in wake.resume.get("earlier", [])]
        earlier = [*before, int(wake.resume["turn_id"])][-MAX_RESUMES:]
    if attempt > MAX_RESUMES:
        _LOG.warning(
            "code agent %s: turn %s stopped %d times in a row; the app does "
            "not resume it",
            agent_id,
            turn_id,
            attempt - 1,
        )
        return False
    reason: dict[str, Any] = {
        "turn_id": turn_id,
        "cause": cause,
        "at": now,
        "attempt": attempt,
    }
    if earlier:
        reason["earlier"] = earlier
    if cause == "provider":
        retries = 1
        if wake.resume is not None and wake.resume.get("cause") == "provider":
            retries = int(wake.resume.get("retries", 1)) + 1
        wait = provider_wait(retries, retry_after)
        reason["retries"] = retries
        reason["retry_at"] = (datetime.fromisoformat(now) + wait).isoformat()
        _LOG.warning(
            "code agent %s: the provider refuses the calls (%d turns in a "
            "row); the next turn starts after %s",
            agent_id,
            retries,
            reason["retry_at"],
        )
    row = wake_store.load(conn, agent_id)
    row.wake.add_resume(reason)
    wake_store.save(conn, agent_id, row, now)
    return True


def _follow_goal(  # noqa: PLR0913 - one argument for each part of the reason
    conn: sqlite3.Connection,
    agent_id: str,
    turn_id: int,
    wake: Wake,
    *,
    progress: bool,
    now: str,
) -> bool:
    """Add the ``resume`` reason with the cause ``goal`` after a turn that
    ended ok with its goal open and made milestone progress (TASK-100,
    ``code/goal.py``): the next turn continues the work on the goal. A turn
    with no milestone progress adds no reason: the goal waits for the next
    other wake reason (a schedule, an event or a message). ``attempt``
    counts the goal turns in a row: a turn whose reason has ``attempt``
    ``MAX_GOAL_FOLLOW_UPS`` adds no reason, and the goal waits for the next
    other reason (review B2-R1).
    The caller holds a transaction. Return True if it added the reason."""
    if not progress:
        _LOG.info(
            "code agent %s: the goal turn made no milestone progress; "
            "the goal waits for the next wake reason",
            agent_id,
        )
        return False
    attempt = 1
    if wake.resume is not None and wake.resume.get("cause") == "goal":
        attempt = int(wake.resume.get("attempt", 1)) + 1
    if attempt > MAX_GOAL_FOLLOW_UPS:
        _LOG.info(
            "code agent %s: %d goal follow-up turns in a row; "
            "the goal waits for the next wake reason",
            agent_id,
            MAX_GOAL_FOLLOW_UPS,
        )
        return False
    row = wake_store.load(conn, agent_id)
    row.wake.add_resume(
        {"turn_id": turn_id, "cause": "goal", "at": now, "attempt": attempt}
    )
    wake_store.save(conn, agent_id, row, now)
    return True


def _turn_error(outcome: TurnOutcome) -> str | None:
    """The stored error of a turn: a budget stop starts with
    ``BUDGET_PREFIX``, a provider stop (TASK-169) with ``PROVIDER_PREFIX``,
    so that neither counts toward ``MAX_REQUEUES``."""
    if outcome.ok or outcome.error is None:
        return outcome.error
    if outcome.held:
        return f"{wake_store.BUDGET_PREFIX}{outcome.error}"
    if outcome.unavailable:
        return f"{wake_store.PROVIDER_PREFIX}{outcome.error}"
    return outcome.error


def _restore(conn: sqlite3.Connection, agent_id: str, wake: Wake, now: str) -> None:
    """Put each reason of a turn that a provider quota or rate limit, or
    the budget, stopped before its run left a complete snapshot back into
    the pending wake (TASK-169, ``Wake.restore``, the restore rule of the
    module docstring). The caller ended the turn first and holds a
    transaction."""
    row = wake_store.load(conn, agent_id)
    row.wake.restore(wake)
    wake_store.save(conn, agent_id, row, now)


def _requeue(conn: sqlite3.Connection, agent_id: str, wake: Wake, now: str) -> bool:
    """Put the chat messages of a turn that failed or was interrupted back
    into the pending wake. The caller ended the turn first and holds a
    transaction. Return False if the app dropped them."""
    if not wake.chat:
        return True
    streak = wake_store.failed_streak(conn, agent_id, MAX_REQUEUES + 1)
    if streak > MAX_REQUEUES:
        _LOG.warning(
            "code agent %s: %d turns in a row did not end; the app drops %d "
            "chat messages",
            agent_id,
            streak,
            len(wake.chat),
        )
        return False
    row = wake_store.load(conn, agent_id)
    row.wake.requeue(wake)
    wake_store.save(conn, agent_id, row, now)
    return True


def _without(wake: Wake, dropped: frozenset[str]) -> Wake:
    """``wake`` without the chat messages in ``dropped``."""
    if not dropped:
        return wake
    chat = [m for m in wake.chat if m.get("invocation_id") not in dropped]
    return replace(wake, chat=chat)


def _take(
    conn: sqlite3.Connection,
    agent_id: str,
    row: wake_store.WakeRow,
    now: datetime,
    *,
    joining: bool,
) -> Wake | None:
    """Take the reasons of a turn out of the pending wake under the pacing
    (``wakes.admit``), store the rest, and count the deliveries. Return the
    reasons, or ``None`` when no turn starts. The caller holds a
    transaction."""
    turns = wake_store.recent_turns(conn, agent_id, now - DAY)
    seen = wake_store.seen(conn, agent_id, row.wake)
    admission = admit(row.wake, seen, turns, now, joining=joining)
    if not admission.start:
        return None
    turn, rest = row.wake.split(
        failures=admission.failures,
        attention=admission.attention,
        warnings=admission.warnings,
    )
    if turn.empty():
        return None
    at = now.isoformat()
    row.wake = rest
    wake_store.save(conn, agent_id, row, at)
    wake_store.mark_shown(conn, agent_id, turn, at)
    return turn


def _take_chat(
    conn: sqlite3.Connection, agent_id: str, row: wake_store.WakeRow, now: datetime
) -> Wake | None:
    """Take only the chat messages with the typed operator flag out of the
    pending wake, for an operator turn (TASK-142), and store the rest.
    Return ``None`` with no flagged message. The caller holds a
    transaction."""
    if not row.wake.operator_chat():
        return None
    turn = row.wake.take_chat()
    wake_store.save(conn, agent_id, row, now.isoformat())
    return turn


@contextmanager
def _held_models(
    conn: sqlite3.Connection,
    agent_id: str,
    row: wake_store.WakeRow,
    now: datetime,
    model: dict[str, Any] | None,
) -> Iterator[None]:
    """Keep the chat messages with a model other than ``model`` out of the
    take in the block, and store them back in the pending wake after it
    (TASK-161, ``message_model.py``). The caller holds a transaction."""
    held = hold_other_models(row.wake, model)
    try:
        yield
    finally:
        if held:
            row.wake.chat = sorted(
                [*row.wake.chat, *held], key=lambda m: str(m.get("at") or "")
            )
            wake_store.save(conn, agent_id, row, now.isoformat())


async def _free(
    check: Callable[[str], Awaitable[Decimal | None]] | None, agent_id: str
) -> bool:
    """True when the budget of ``check`` has money left, or when the app
    cannot tell."""
    if check is None:
        return True
    try:
        left = await check(agent_id)
    except Exception:
        _LOG.warning("cannot read the budget of code agent %s", agent_id)
        return True
    return left is None or left > 0


async def _start_turn(
    agent: Agent, starter: TurnStarter, started: _Started
) -> TurnOutcome:
    """Run the turn under the operator value of its kind (TASK-142). The
    value is set explicitly, so the turn task does not keep a value that it
    inherited (for example from the chat invocation that kicked it)."""
    token = current_operator.set(OperatorTurn(agent.id) if started.operator else None)
    try:
        return await starter(agent, started.wake, started.turn_id)
    finally:
        current_operator.reset(token)


def _still_on(conn: sqlite3.Connection, agent_id: str) -> bool:
    """Whether the agent is still there and on, read in the transaction
    that starts its turn (review S-R1)."""
    try:
        return agent_store.get_agent(conn, agent_id).enabled
    except AgentNotFoundError:
        return False


def _chat_ids(wake: Wake) -> list[str]:
    """The invocation IDs of the chat messages of a wake."""
    return [
        ident
        for message in wake.chat
        if isinstance(ident := message.get("invocation_id"), str)
    ]


# The cause of a stop by the operator (TASK-161), and the error of the chat
# messages of the stopped turn.
OPERATOR_STOP = "operator"
OPERATOR_STOPPED = "the operator stopped the turn"
# Why an operator stop stopped nothing.
STOP_IDLE = "idle"
STOP_ENDING = "ending"
STOP_COMPACTING = "compacting"


class Waker:
    """The wake reasons and the turns of all code agents."""

    def __init__(self, parts: WakeParts) -> None:
        self.parts = parts
        self.starter: TurnStarter | None = None
        self.compactor: CacheCompactor | None = None
        # The estimate of the budget check (TASK-164).
        self.estimator: CallEstimator | None = None
        self._reader = AgentReader(parts.db)
        self._states: dict[str, _State] = {}
        self._blocked: dict[str, tuple[str, ...]] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        # The tickets of the chat messages that a caller waits for.
        self._chats: dict[str, _ChatWait] = {}
        # The chat messages that their caller dropped while a turn held
        # them: the turn does not put them back.
        self._dropped: set[str] = set()

    # ------------------------------------------------------------ state

    def enabled(self) -> bool:
        """True when the setting ``code_agents`` is on."""
        return self.parts.enabled()

    def _state(self, agent_id: str) -> _State:
        state = self._states.get(agent_id)
        if state is None:
            state = self._states[agent_id] = _State()
        return state

    def running(self, agent_id: str) -> bool:
        """True while a turn of the agent runs."""
        state = self._states.get(agent_id)
        return state is not None and state.task is not None and not state.task.done()

    def _iso(self) -> str:
        return self.parts.now().isoformat()

    async def load(self) -> None:
        """Read the blocks, and mark each turn of the last app run that did
        not end as ``interrupted``. Such a turn puts its chat messages
        back into the pending wake."""
        now = self._iso()

        def read(conn: sqlite3.Connection) -> tuple[int, dict[str, list[str]]]:
            with transaction(conn):
                interrupted = wake_store.interrupt_running(conn, now)
                for agent_id, turn_id, wake in interrupted:
                    _requeue(conn, agent_id, wake, now)
                    _resume(conn, agent_id, turn_id, wake, cause="interrupted", now=now)
            return len(interrupted), wake_store.blocked_agents(conn)

        interrupted, blocked = await self.parts.db.run(read)
        if interrupted:
            _LOG.warning(
                "%d conversation turns of code agents did not end", interrupted
            )
        self._blocked = {a: tuple(f) for a, f in blocked.items()}

    def blocked(self, agent_id: str) -> tuple[str, ...]:
        """The blocked fingerprints of an agent. None with the flag off."""
        if not self.enabled():
            return ()
        return self._blocked.get(agent_id, ())

    def _publish(self, agent_id: str, action: str) -> None:
        if self.parts.events is not None:
            self.parts.events.publish(TOPIC, action, agent_id)

    async def _limits(self, agent_id: str) -> tuple[Agent, TurnLimits] | None:
        agent = await self._reader.get(agent_id)
        if agent is None or not CODE.owns(agent.definition):
            return None
        return agent, agent.definition.turns

    # ----------------------------------------------------------- intake

    async def record(self, record: CodeRecord) -> None:
        """Merge the wake reasons of one invocation record: its failure and
        its attention request."""
        if not self.enabled():
            return
        failure = failure_of(record)
        if failure is not None:
            await self.failure(record.agent_id, failure)
        if record.attention:
            await self.attention(
                record.agent_id,
                record.attention,
                record.started_at,
                record.invocation_id,
            )
        if record.warnings and record.failure != OUTAGE_FAILURE:
            entries = [
                WarningEntry.of_item(item, record.started_at, record.invocation_id)
                for item in record.warnings
                if isinstance(item, Mapping)
            ]
            await self.warnings(record.agent_id, entries)

    async def failure(self, agent_id: str, failure: Failure) -> None:
        """Merge one failure by its fingerprint, and count an issues turn
        after which the fingerprint failed again (``_failed_again``). After
        ``REPAIR_AFTER`` such turns, raise the repair issue of the
        fingerprint. The failure always merges."""
        if not self.enabled() or failure.fingerprint in APP_SIDE:
            return
        if await self._limits(agent_id) is None:
            return
        now = self._iso()

        def merge(conn: sqlite3.Connection) -> _Intake:
            with transaction(conn):
                row = wake_store.load(conn, agent_id)
                # A row exists only from the first delivery on: a failure
                # alone writes no row.
                fp = wake_store.get_fingerprint(conn, agent_id, failure.fingerprint)
                intake = _Intake()
                if fp is not None and _quiet_success(fp, failure.at, QUIET_RESET):
                    intake.cleared = fp.blocked_at is not None
                    wake_store.delete_fingerprint(conn, agent_id, fp.fingerprint)
                    fp = None
                if fp is not None:
                    fp.last_at = max(fp.last_at, failure.at)
                    if fp.blocked_at is not None:
                        fp.blocked_count += 1
                    # One count for each issues turn that took the
                    # fingerprint and after which it failed again.
                    turn = fp.attempt_turn
                    if fp.shown_at is not None:
                        turn = wake_store.turn_at(conn, agent_id, fp.shown_at)
                    if _failed_again(fp, failure) and fp.failed_turn != turn:
                        fp.failed_attempts += 1
                        fp.failed_turn = turn
                        if fp.failed_attempts >= REPAIR_AFTER and fp.blocked_at is None:
                            fp.blocked_at = now
                            fp.blocked_count = 1
                            intake.blocked = True
                    wake_store.put_fingerprint(conn, fp)
                row.wake.add_failure(failure)
                wake_store.save(conn, agent_id, row, now)
                return intake

        async with self._state(agent_id).lock:
            intake = await self.parts.db.run(merge)
        if intake.blocked:
            _LOG.warning(
                "code agent %s: %d issues turns did not fix %s; the app raises "
                "a repair issue, and the agent keeps going",
                agent_id,
                REPAIR_AFTER,
                failure.fingerprint,
            )
        if intake.blocked or intake.cleared:
            await self._reload_blocked(agent_id)
            self._publish(agent_id, "blocked" if intake.blocked else "unblocked")

    async def warnings(self, agent_id: str, entries: Sequence[WarningEntry]) -> None:
        """Merge the warnings of one invocation by their fingerprints."""
        if not entries:
            return

        def change(wake: Wake) -> None:
            for entry in entries:
                wake.add_warning(entry)

        await self._merge(agent_id, change)

    async def attention(
        self, agent_id: str, text: str, at: str, invocation_id: str | None
    ) -> None:
        """Merge one attention request by its text."""
        await self._merge(
            agent_id, lambda wake: wake.add_attention(text, at, invocation_id)
        )

    async def trigger(self, agent_id: str, block: Mapping[str, Any]) -> None:
        """Merge one fire of a trigger with ``deliver = "conversation"``
        (TASK-160). The scheduler applied the limits of the core already.
        The next ``tick`` starts the turn."""
        await self._merge(agent_id, lambda wake: wake.add_trigger(dict(block)))

    async def chat(self, agent_id: str, message: Mapping[str, Any]) -> None:
        """Merge one chat message as it is, with no ticket. A turn starts
        at once when none runs. The message has no operator flag unless
        ``message`` holds one, so it does not start an operator turn
        (TASK-142). The chat route uses ``send_chat``."""
        if await self._merge(agent_id, lambda wake: wake.add_chat(dict(message))):
            self._kick(agent_id)

    async def send_chat(  # noqa: PLR0913 - keyword-only signals
        self,
        agent_id: str,
        invocation_id: str,
        text: str,
        *,
        operator: bool = False,
        reply_to: Mapping[str, Any] | None = None,
        model: Mapping[str, Any] | None = None,
        on_held: Callable[[], None] | None = None,
        on_taken: Callable[[], None] | None = None,
    ) -> asyncio.Future[ChatReply]:
        """Merge the chat message ``invocation_id`` of the operator once and
        try to start a turn now. Return the future of its ticket. Raise
        ``ChatRefusedError`` when no turn can ever answer it now.

        ``operator`` is the typed flag of the invocation
        (``InvocationRequest.operator``). The message stores it. While the
        budget of the agent is spent, only a flagged message starts an
        operator turn (TASK-142).

        ``on_held`` runs each time the budget holds the message, now or
        later (TASK-151). The router then frees its chat queue: the message
        keeps its place in the pending wake, and a later flagged message
        can start an operator turn. ``on_taken`` runs each time a turn
        takes the held message. The router then holds its chat queue again,
        so no unheld message joins that turn.

        ``reply_to`` marks a reply of the operator to a pin (TASK-158): the
        message keeps it, so the turn input names the pin and quotes the
        pinned message.

        ``model`` is the model choice of the operator for this message
        (TASK-161, ``message_model.py``): ``provider``, ``model`` and
        ``reasoning_effort``. The chat route checked it."""
        if not self.enabled():
            raise ChatRefusedError(
                "code_runtime_missing",
                "code agents do not run: the setting code_agents is off",
            )
        if self.starter is None:
            raise ChatRefusedError(
                "code_chat_unavailable",
                "no conversation runner runs: the app has no chat model yet",
            )
        found = await self._limits(agent_id)
        if found is None:
            raise ChatRefusedError("agent_not_found", "no code agent with this ID")
        if not found[0].enabled:
            raise ChatRefusedError("agent_off", "the agent is turned off")
        wait = self._chats.get(invocation_id)
        if wait is None or wait.future.done():
            future = asyncio.get_running_loop().create_future()
            wait = self._chats[invocation_id] = _ChatWait(agent_id, future)
        wait.operator = operator
        wait.on_held, wait.on_taken = on_held, on_taken
        message: dict[str, Any] = {
            "invocation_id": invocation_id,
            "text": text,
            "at": self._iso(),
        }
        if operator:
            message["operator"] = True
        message.update(
            (key, dict(value))
            for key, value in (("reply_to", reply_to), (MODEL_KEY, model))
            if value is not None
        )
        now = self._iso()

        def merge(conn: sqlite3.Connection) -> tuple[int, str | None] | None:
            with transaction(conn):
                row = wake_store.load(conn, agent_id)
                if invocation_id in _chat_ids(row.wake):
                    return None
                # A turn answered the message, but its caller stopped
                # waiting first (an app stop or a crash after the turn).
                answered = wake_store.answered_chat(conn, agent_id, invocation_id)
                if answered is not None:
                    return answered
                row.wake.add_chat(message)
                wake_store.save(conn, agent_id, row, now)
                return None

        state = self._state(agent_id)
        async with state.lock:
            turn = state.turn
            if (
                turn is not None
                and self.running(agent_id)
                and invocation_id in _chat_ids(turn.wake)
            ):
                wait.take(turn.turn_id, wait.reason)
            else:
                answered = await self.parts.db.run(merge)
                if answered is not None:
                    turn_id, reply = answered
                    del self._chats[invocation_id]
                    wait.future.set_result(ChatReply(True, text=reply, turn_id=turn_id))
                    return wait.future
        if wait.state == "pending":
            await self.maybe_start(agent_id)
        if wait.state == "pending" and wait.reason is None:
            wait.set_reason(self._held(agent_id, operator=operator))
        return wait.future

    def chat_state(self, invocation_id: str) -> dict[str, Any] | None:
        """The state of the ticket of a chat message: ``pending`` with its
        reason or ``running`` with the turn ID. ``None`` without a ticket."""
        wait = self._chats.get(invocation_id)
        if wait is None or wait.future.done():
            return None
        return {"state": wait.state, "reason": wait.reason, "turn_id": wait.turn_id}

    def chat_operator(self, invocation_id: str) -> bool:
        """True when the waiting chat message carries the typed operator
        flag (TASK-142). The budget status of the chat reads it (TASK-199)."""
        wait = self._chats.get(invocation_id)
        return wait is not None and wait.operator

    def forget_chat(self, invocation_id: str) -> None:
        """Drop the ticket of a chat message (its caller stopped waiting).
        The message stays in the wake."""
        wait = self._chats.pop(invocation_id, None)
        if wait is not None and not wait.future.done():
            wait.future.cancel()

    async def drop_chat(self, agent_id: str, invocation_id: str) -> None:
        """Drop the ticket and the message of a chat invocation that its
        caller cancelled: no later turn acts on it. A turn that runs with
        the message goes on, but does not put it back."""
        wait = self._chats.pop(invocation_id, None)
        if wait is not None and not wait.future.done():
            wait.future.cancel()
        await self._drop_message(agent_id, invocation_id)

    async def _drop_message(self, agent_id: str, invocation_id: str) -> None:
        now = self._iso()

        def drop(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = wake_store.load(conn, agent_id)
                if row.wake.drop_chat(invocation_id):
                    wake_store.save(conn, agent_id, row, now)

        state = self._state(agent_id)
        async with state.lock:
            turn = state.turn
            if turn is not None and invocation_id in _chat_ids(turn.wake):
                self._dropped.add(invocation_id)
            await self.parts.db.run(drop)

    def _kept(self, wake: Wake) -> Wake:
        """``wake`` without the chat messages that their caller dropped."""
        if not self._dropped:
            return wake
        kept = _without(wake, frozenset(self._dropped))
        self._dropped.difference_update(_chat_ids(wake))
        return kept

    async def stop_turn(self, agent_id: str, cause: str) -> bool:
        """Cancel the running turn of an agent on purpose (review B3): the
        agent went off or away, or ``code_agents`` went off. The turn ends
        ``interrupted`` and puts its chat messages
        back, but it does not resume. A turn whose starter has returned
        ends as it is (review S-R2). The lock orders the stop with the start
        of a turn (review S-R1). Return True if a turn stopped."""
        state = self._states.get(agent_id)
        if state is None:
            return False
        async with state.lock:
            task = state.task
            if task is None or task.done():
                return False
            state.stop = cause
            compacting = state.compacting
            if not state.ending:
                task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if compacting:
            # ``_compact`` publishes its own end.
            _LOG.info(
                "code agent %s: the app stopped the cache compaction (%s)",
                agent_id,
                cause,
            )
            return True
        _LOG.info(
            "code agent %s: the app stopped the running turn (%s)", agent_id, cause
        )
        self._publish(agent_id, "turn_ended")
        return True

    async def stop_by_operator(self, agent_id: str) -> str | None:
        """Stop the running turn of an agent for the operator (TASK-161,
        the Stop button of the chat). The turn ends ``interrupted``. Unlike
        ``stop_turn`` for an app stop, it does not resume, and it puts back
        only the chat messages that joined the turn after its start: they
        start the next turn. The messages that started the turn end with
        the error ``OPERATOR_STOPPED``.

        Return ``None`` if the turn stopped, else the reason why nothing
        stopped: ``idle`` (no turn runs), ``ending`` (the turn returned and
        the app stores its result) or ``compacting`` (only a cache expiry
        compaction runs: an operator stop does not cancel it)."""
        state = self._states.get(agent_id)
        if state is None:
            return STOP_IDLE
        async with state.lock:
            task = state.task
            if task is None or task.done():
                return STOP_IDLE
            if state.compacting:
                return STOP_COMPACTING
            if state.ending:
                return STOP_ENDING
            state.stop = OPERATOR_STOP
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        _LOG.info("code agent %s: the operator stopped the running turn", agent_id)
        self._publish(agent_id, "turn_ended")
        return None

    async def stop_turns(self, cause: str) -> int:
        """Stop the running turn of each agent (``stop_turn``). Each agent
        with a state goes to ``stop_turn``, not only the running ones: its
        lock waits for a start in progress, so that the stop also finds a
        turn that starts now (review S3-1)."""
        stopped = [await self.stop_turn(a, cause) for a in list(self._states)]
        return sum(stopped)

    async def check_chats(self) -> None:
        """End each chat ticket that waits for a turn that cannot come: the
        setting ``code_agents`` is off, or the agent is off or gone. The
        message leaves the pending wake, and the caller gets an error."""
        pending = [
            (ident, wait)
            for ident, wait in self._chats.items()
            if wait.state == "pending" and not wait.future.done()
        ]
        for ident, wait in pending:
            if not self.enabled():
                code, error = (
                    "code_runtime_missing",
                    "code agents do not run: the setting code_agents is off",
                )
            else:
                found = await self._limits(wait.agent_id)
                if found is not None and found[0].enabled:
                    continue
                code, error = "agent_off", "the agent is turned off or deleted"
            if self._chats.get(ident) is not wait or wait.state != "pending":
                continue
            del self._chats[ident]
            await self._drop_message(wait.agent_id, ident)
            if not wait.future.done():
                wait.future.set_result(ChatReply(False, error=error, code=code))

    def _held(self, agent_id: str, *, operator: bool) -> str:
        """Why a new chat message waits. ``operator``: its typed flag."""
        state = self._state(agent_id)
        if self.running(agent_id) and state.compacting:
            return (
                "a cache compaction of the agent runs; the message starts the "
                "next turn after it"
            )
        turn = state.turn
        if self.running(agent_id) and not operator and turn and turn.operator:
            # An operator turn takes flagged messages only (TASK-142).
            return BUDGET_HELD
        if self.running(agent_id):
            return (
                "a turn of the agent runs; the message joins it before its next "
                "model request, or starts the next turn"
            )
        if state.held is not None:
            return state.held
        return "the message waits for the next turn"

    def _chat_waits(self, wake: Wake) -> list[_ChatWait]:
        return [w for i in _chat_ids(wake) if (w := self._chats.get(i)) is not None]

    def _mark_held(self, agent_id: str, reason: str) -> None:
        self._state(agent_id).held = reason
        for wait in list(self._chats.values()):
            if wait.agent_id == agent_id and wait.state == "pending":
                wait.set_reason(reason)

    def _hold_unflagged(self, agent_id: str) -> None:
        """Mark each pending chat message with no operator flag as held by
        the budget: an operator turn does not take it (TASK-142, TASK-151)."""
        for wait in list(self._chats.values()):
            if (
                wait.agent_id == agent_id
                and wait.state == "pending"
                and not wait.operator
            ):
                wait.set_reason(BUDGET_HELD)

    async def _merge(
        self,
        agent_id: str,
        change: Callable[[Wake], None],
        also: Callable[[sqlite3.Connection], object] | None = None,
    ) -> bool:
        """Merge ``change`` into the pending wake of the agent. ``also``
        runs in the same transaction; a False result rolls it back."""
        if not self.enabled() or await self._limits(agent_id) is None:
            return False
        now = self._iso()

        def merge(conn: sqlite3.Connection) -> bool:
            try:
                with transaction(conn):
                    row = wake_store.load(conn, agent_id)
                    change(row.wake)
                    wake_store.save(conn, agent_id, row, now)
                    if also is not None and also(conn) is False:
                        raise _NoMergeError  # noqa: TRY301 - rolls back
            except _NoMergeError:
                return False
            return True

        async with self._state(agent_id).lock:
            return await self.parts.db.run(merge)

    # ------------------------------------------------------------ turns

    def _kick(self, agent_id: str) -> None:
        if self.starter is None or self.running(agent_id):
            return
        self._spawn(self.maybe_start(agent_id))

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def idle(self) -> None:
        """Wait until no turn and no background step runs. For tests."""
        while self._tasks or any(
            s.task is not None and not s.task.done() for s in self._states.values()
        ):
            pending = [*self._tasks]
            pending += [s.task for s in self._states.values() if s.task is not None]
            await asyncio.gather(*pending, return_exceptions=True)
            await asyncio.sleep(0)

    async def maybe_start(self, agent_id: str) -> bool:
        """Start a turn for the pending wake of an agent if the limits allow
        it. Return True if a turn started."""
        starter = self.starter
        if starter is None or not self.enabled() or self.running(agent_id):
            return False
        found = await self._limits(agent_id)
        if found is None:
            return False
        agent, _turns = found
        budget = await self._budget(agent_id) if agent.enabled else "held"
        if budget == "held":
            return False
        operator = budget == "operator"
        now = self.parts.now()
        waiting = False
        # The fingerprint churn check of an issues turn (TASK-202).
        churn = _Intake()

        def take(conn: sqlite3.Connection) -> _Started | None:
            nonlocal waiting, churn
            with transaction(conn):
                row = wake_store.load(conn, agent_id)
                if row.wake.empty() or not _still_on(conn, agent_id):
                    return None
                # The provider refuses the calls (TASK-169): no turn starts
                # before the next try.
                retry_at = provider_retry_at(row.wake)
                if retry_at is not None and retry_at > now:
                    waiting = True
                    return None
                # A new turn takes the model of the oldest chat message;
                # the messages with another model wait (TASK-161). An
                # operator turn takes flagged messages only, so its model
                # is the model of the oldest flagged message.
                target = first_model(
                    Wake(chat=row.wake.operator_chat()) if operator else row.wake
                )
                with _held_models(conn, agent_id, row, now, target):
                    if operator:
                        turn = _take_chat(conn, agent_id, row, now)
                    else:
                        turn = _take(conn, agent_id, row, now, joining=False)
                if turn is None:
                    # A chat message passes the pacing, so it never waits
                    # here.
                    return None
                turn_id = wake_store.start_turn(conn, agent_id, now.isoformat(), turn)
                churn = _churn(conn, agent_id, turn_id, turn, now)
                return _Started(
                    turn_id,
                    turn,
                    operator=operator,
                    first_chat=frozenset(_chat_ids(turn)),
                )

        state = self._state(agent_id)
        async with state.lock:
            # Read again under the lock: a stop of the agent or of
            # ``code_agents`` takes the lock too (review S-R1).
            if self.running(agent_id) or not self.enabled():
                return False
            started = await self.parts.db.run(take)
            if started is None:
                if waiting:
                    self._mark_held(agent_id, PROVIDER_HELD)
                elif operator:
                    # Only other reasons wait: they need the budget.
                    state.held = BUDGET_HELD
                    self._hold_unflagged(agent_id)
                return False
            state.turn = started
            state.reloaded = False
            state.held = None
            state.stop = None
            state.ending = False
            for wait in self._chat_waits(started.wake):
                wait.take(started.turn_id, OPERATOR_RUNS if operator else None)
            if operator:
                self._hold_unflagged(agent_id)
            state.task = asyncio.ensure_future(self._run(agent, starter, started))
        self._publish(agent_id, "turn_started")
        await self._churn_changed(agent_id, churn)
        return True

    async def _churn_changed(self, agent_id: str, churn: _Intake) -> None:
        """Publish a change of the churn repair issue (TASK-202)."""
        if churn.blocked:
            _LOG.warning(
                "code agent %s: %d issues turns reloaded the code and did not "
                "reduce the failures; the app raises a repair issue, and the "
                "agent keeps going",
                agent_id,
                REPAIR_AFTER,
            )
        if churn.blocked or churn.cleared:
            await self._reload_blocked(agent_id)
            self._publish(agent_id, "blocked" if churn.blocked else "unblocked")

    async def deliver(self, agent_id: str, turn_id: int) -> Wake | None:
        """Take the pending reasons of an agent into its running turn
        ``turn_id`` (TASK-80.3). The runner calls it before each model
        request. Return the reasons that join the turn, or ``None``.

        The pacing decides as for a new turn (``wakes.admit``): the due
        failures and attention requests join only when no other issues turn
        started in the interval, and the warnings always join. The other
        reasons always join. The reasons join the wake of the turn: its
        record, its chat tickets, and the put-back of a failed turn."""
        state = self._states.get(agent_id)
        if state is None or state.turn is None or state.turn.turn_id != turn_id:
            return None
        if await self._limits(agent_id) is None:
            return None
        now = self.parts.now()
        started = state.turn

        def take(conn: sqlite3.Connection) -> Wake | None:
            with transaction(conn):
                row = wake_store.load(conn, agent_id)
                if row.wake.empty():
                    return None
                # The running turn is in the recent turns: it holds the
                # interval when it is an issues turn. An operator turn
                # takes chat messages only (TASK-142).
                # A chat message with another model than the turn waits
                # for the next turn (TASK-161).
                with _held_models(conn, agent_id, row, now, wake_model(started.wake)):
                    joined = (
                        _take_chat(conn, agent_id, row, now)
                        if started.operator
                        else _take(conn, agent_id, row, now, joining=True)
                    )
                if joined is None:
                    return None
                merged = Wake.from_data(started.wake.to_data())
                merged.merge(joined)
                wake_store.extend_turn(conn, turn_id, merged)
                return joined

        async with state.lock:
            if state.turn is not started:
                return None
            joined = await self.parts.db.run(take)
            if joined is None:
                return None
            started.wake.merge(joined)
            for wait in self._chat_waits(joined):
                wait.take(turn_id, OPERATOR_RUNS if started.operator else None)
        self._publish(agent_id, "turn_extended")
        return joined

    async def _budget_ok(self, agent_id: str) -> bool:
        """False while a daily budget of the agent is spent. A turn then
        fails at its first model call, and a chat message would count a
        failed turn toward ``MAX_REQUEUES``."""
        if await _free(self.parts.budget_left, agent_id):
            return True
        self._mark_held(agent_id, BUDGET_HELD)
        return False

    async def _budget(self, agent_id: str) -> str:
        """Which turn the budgets allow: ``free`` (any turn), ``operator``
        (only the budget of the agent or of an ancestor is spent: a turn of
        chat messages, TASK-142) or ``held`` (no turn)."""
        if await _free(self.parts.budget_left, agent_id):
            return "free"
        check = self.parts.operator_left
        if check is not None and await _free(check, agent_id):
            return "operator"
        self._mark_held(agent_id, BUDGET_HELD)
        return "held"

    async def _run(self, agent: Agent, starter: TurnStarter, started: _Started) -> None:
        try:
            outcome = await _start_turn(agent, starter, started)
        except asyncio.CancelledError:
            ended = self._iso()
            state = self._state(agent.id)
            stop = state.stop
            dropped = frozenset(self._dropped)

            def interrupt(conn: sqlite3.Connection) -> tuple[bool, frozenset[str]]:
                with transaction(conn):
                    # The stored wake of the turn, not ``started.wake``: a
                    # cancel during ``deliver`` can stop the merge in memory
                    # after the database took the reasons (review S2).
                    stored = wake_store.get_turn(conn, agent.id, started.turn_id)
                    wake = (
                        started.wake
                        if stored is None
                        else Wake.from_data(stored["wake"])
                    )
                    wake_store.end_turn(
                        conn,
                        started.turn_id,
                        ended,
                        "interrupted",
                        reloaded=False,
                        error=None if stop is None else f"stopped: {stop}",
                    )
                    # The operator stop (TASK-161) puts back only the chat
                    # messages that joined the turn after its start: the
                    # operator asked for the end of the work that runs, not
                    # of a later message (a pin reply, for example).
                    back = _without(wake, dropped)
                    if stop == OPERATOR_STOP:
                        back = _without(back, started.first_chat)
                    kept = _requeue(conn, agent.id, back, ended) and (
                        stop != OPERATOR_STOP or bool(back.chat)
                    )
                    if stop is None:
                        _resume(
                            conn,
                            agent.id,
                            started.turn_id,
                            wake,
                            cause="interrupted",
                            now=ended,
                        )
                    return kept, frozenset(_chat_ids(wake))

            kept, ids = await asyncio.shield(self.parts.db.run(interrupt))
            # Only the dropped messages of this turn: the set holds those of
            # each agent (review S-R3).
            self._dropped.difference_update(dropped & ids)
            if state.turn is started:
                state.turn = None
                state.reloaded = False
            state.stop = None
            error = OPERATOR_STOPPED if stop == OPERATOR_STOP else "interrupted"
            self._settle_chat(
                started,
                TurnOutcome(ok=False, error=error),
                kept,
                ended=started.first_chat if stop == OPERATOR_STOP else None,
            )
            if stop == OPERATOR_STOP and kept:
                # The put-back messages start the next turn.
                self._spawn(self._after(agent.id))
            raise
        except Exception as err:
            _LOG.exception("code agent %s: the conversation turn failed", agent.id)
            outcome = TurnOutcome(
                ok=False,
                error=f"{type(err).__name__}: {err}"[:2000],
                request_id=provider_request_id(err),
            )
        state = self._state(agent.id)
        state.ending = True
        try:
            await self._end(agent, started, outcome)
        except Exception:
            _LOG.exception("code agent %s: cannot store the end of the turn", agent.id)
        state.ending = False
        state.stop = None
        self._publish(agent.id, "turn_ended")
        # Reasons that arrived after the last model request of the turn
        # start the next one. After a
        # failed turn the next tick (30 s) retries, so that an outage does
        # not spend the retries of its chat at once.
        if outcome.ok:
            self._spawn(self._after(agent.id))

    async def _after(self, agent_id: str) -> None:
        state = self._state(agent_id)
        task = state.task
        if task is not None:
            with contextlib.suppress(BaseException):
                await asyncio.shield(task)
        await self.maybe_start(agent_id)

    async def _end(self, agent: Agent, started: _Started, outcome: TurnOutcome) -> None:
        ended = self._iso()
        state = self._state(agent.id)
        reloaded = outcome.reloaded or state.reloaded
        kept_wake = started.wake
        # A budget stop resumes as a budget stop, not as a provider stop.
        waits = outcome.unavailable and not outcome.ok and not outcome.held
        # A provider or budget stop whose run left no complete snapshot: the
        # next turn does not see the prompt of this turn, so each reason of
        # it waits (review B1 of TASK-169).
        restores = (waits or outcome.held) and not outcome.ok and not outcome.snapshot

        def end(conn: sqlite3.Connection) -> bool:
            kept = True
            with transaction(conn):
                wake_store.end_turn(
                    conn,
                    started.turn_id,
                    ended,
                    "ok" if outcome.ok else "failed",
                    reloaded=reloaded,
                    error=_turn_error(outcome),
                    reply=outcome.reply if outcome.ok else None,
                    request_id=None if outcome.ok else outcome.request_id,
                )
                if restores:
                    _restore(conn, agent.id, kept_wake, ended)
                elif not outcome.ok:
                    # With a snapshot, the next turn continues the work of
                    # this turn: only the chat messages go back, for their
                    # reply tickets.
                    kept = _requeue(conn, agent.id, kept_wake, ended)
                if waits:
                    # The provider refuses the calls (TASK-169).
                    _resume(
                        conn,
                        agent.id,
                        started.turn_id,
                        started.wake,
                        cause="provider",
                        now=ended,
                        retry_after=outcome.retry_after,
                    )
                if outcome.held:
                    _resume(
                        conn,
                        agent.id,
                        started.turn_id,
                        started.wake,
                        cause="budget",
                        now=ended,
                    )
                if outcome.ok and outcome.goal == "open":
                    # A turn that did not move its plan on waits for the
                    # next wake reason: a schedule, an event or a message.
                    _follow_goal(
                        conn,
                        agent.id,
                        started.turn_id,
                        started.wake,
                        progress=outcome.progress,
                        now=ended,
                    )
                if started.wake.commit_reminder is not None:
                    row = wake_store.load(conn, agent.id)
                    if row.dirty_since is not None:
                        # The next reminder comes one interval after this turn.
                        row.dirty_since = ended
                        wake_store.save(conn, agent.id, row, ended)
            return kept

        async with state.lock:
            # Under the lock: a drop that runs first marks its message here,
            # and a drop that runs later finds it in the pending wake.
            kept_wake = self._kept(started.wake)
            kept = await self.parts.db.run(end)
            state.turn = None
            state.reloaded = False
            self._settle_chat(started, outcome, kept)
            if outcome.held:
                # The budget stopped the turn: each pending chat message
                # waits for it too, and frees the chat queue (TASK-151).
                self._mark_held(agent.id, BUDGET_HELD)
            elif waits:
                self._mark_held(agent.id, PROVIDER_HELD)

    def _settle_chat(
        self,
        started: _Started,
        outcome: TurnOutcome,
        kept: bool,
        *,
        ended: frozenset[str] | None = None,
    ) -> None:
        """End or reopen the chat tickets of a turn that ended. ``kept``: a
        failed turn put its chat messages back into the pending wake.
        ``ended``: only these messages end; the others went back (an
        operator stop)."""
        for ident in _chat_ids(started.wake):
            wait = self._chats.get(ident)
            if wait is None or wait.future.done():
                self._chats.pop(ident, None)
                continue
            if outcome.ok or not kept or (ended is not None and ident in ended):
                del self._chats[ident]
                error = None
                if outcome.error == OPERATOR_STOPPED:
                    error = OPERATOR_STOPPED
                elif not outcome.ok:
                    error = (
                        f"{MAX_REQUEUES + 1} turns in a row failed; the app "
                        f"dropped the message (last error: {outcome.error})"
                    )
                wait.future.set_result(
                    ChatReply(
                        outcome.ok,
                        text=outcome.reply if outcome.ok else None,
                        error=error,
                        turn_id=started.turn_id,
                    )
                )
                continue
            wait.state, wait.turn_id = "pending", None
            if outcome.held:
                # The budget stopped the turn (TASK-151): the message frees
                # the chat queue of the router.
                wait.set_reason(BUDGET_HELD)
                continue
            if outcome.unavailable:
                wait.set_reason(PROVIDER_HELD)
                continue
            wait.reason = (
                f"turn {started.turn_id} failed ({outcome.error}); the message "
                "waits for the next turn"
            )

    async def reload_point(self, agent_id: str, reason: str) -> None:
        """A reload point of an agent starts now (the runtime calls it before
        the new worker starts).

        Only a reload that the turn makes (``reason`` in ``TURN_RELOADS``)
        changes something. Then each fingerprint of the turn starts a fix
        attempt at this time, with the current code identity. Outside a
        turn, nothing changes.
        """
        if not self.enabled() or reason not in TURN_RELOADS:
            return
        state = self._states.get(agent_id)
        if state is None or state.turn is None or not self.running(agent_id):
            return
        if await self._limits(agent_id) is None:
            return
        turn = state.turn
        at = self._iso()
        code = await self.code_identity(agent_id) if turn.wake.failures else None

        def mark(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                for fingerprint, entry in turn.wake.failures.items():
                    fp = wake_store.get_fingerprint(conn, agent_id, fingerprint)
                    if fp is None:
                        fp = FingerprintRow(
                            agent_id, fingerprint, last_at=entry.last_at
                        )
                    fp.attempt_at = at
                    fp.attempt_turn = turn.turn_id
                    fp.attempt_code = code
                    fp.adopted_at = None
                    wake_store.put_fingerprint(conn, fp)
                wake_store.prune_fingerprints(conn, agent_id)

        async with state.lock:
            if state.turn is not turn:
                return
            state.reloaded = True
            await self.parts.db.run(mark)

    async def code_identity(self, agent_id: str) -> str | None:
        """The code identity of the tree of an agent, or ``None`` when the
        app cannot read it."""
        repos = self.parts.repos()
        if repos is None or not repos.paths(agent_id).git_dir.exists():
            return None
        try:
            async with repos.lock(agent_id):
                return await repos.git(agent_id).code_identity()
        except Exception:
            _LOG.warning("cannot read the code identity of code agent %s", agent_id)
            return None

    async def adopted(self, agent_id: str, at: str) -> None:
        """The new worker of a reload took over at ``at`` (the runtime takes
        the time under the slot lock, so each invocation that started after
        it runs on the new worker). Each open fix attempt then counts the
        failures of invocations after ``at``."""
        if not self.enabled():
            return
        async with self._state(agent_id).lock:
            await self.parts.db.run(lambda c: wake_store.adopt(c, agent_id, at))

    async def close_quiet_attempts(self, agent: Agent) -> int:
        """Remove each fingerprint row of an agent with no failure for
        ``QUIET_RESET`` (after the new worker of its fix attempt took over).
        A repair issue of such a row clears. Return the count."""
        before = (self.parts.now() - QUIET_RESET).isoformat()
        async with self._state(agent.id).lock:
            count = await self.parts.db.run(
                lambda c: wake_store.close_quiet(c, agent.id, before)
            )
        if count and agent.id in self._blocked:
            raised = self._blocked[agent.id]
            await self._reload_blocked(agent.id)
            if self._blocked.get(agent.id, ()) != raised:
                self._publish(agent.id, "unblocked")
        return count

    # ------------------------------------------------------------ blocks

    async def _reload_blocked(self, agent_id: str) -> None:
        rows = await self.parts.db.run(
            lambda c: wake_store.fingerprints(c, agent_id, blocked_only=True)
        )
        names = tuple(r.fingerprint for r in rows)
        if names:
            self._blocked[agent_id] = names
        else:
            self._blocked.pop(agent_id, None)

    async def unblock(self, agent_id: str, fingerprint: str) -> bool:
        """Clear the repair issue of a fingerprint (the operator). Return
        True if it had one."""
        async with self._state(agent_id).lock:
            done = await self.parts.db.run(
                lambda c: wake_store.unblock(c, agent_id, fingerprint)
            )
        if done:
            await self._reload_blocked(agent_id)
            self._publish(agent_id, "unblocked")
            _LOG.info(
                "code agent %s: the repair issue of %s is clear", agent_id, fingerprint
            )
        return done

    async def new_conversation(self, agent_id: str) -> int | None:
        """Start a new conversation of an agent (the operator, TASK-88).
        Return the turn ID after which the new conversation starts, or
        ``None`` while a turn runs. The next turn sends no earlier message.
        The runs stay in the tree, in git and in the conversation search. A
        pending ``resume`` reason goes: it would continue the old
        conversation."""
        now = self._iso()

        def start(conn: sqlite3.Connection) -> int:
            with transaction(conn):
                row = wake_store.load(conn, agent_id)
                if row.wake.resume is not None:
                    row.wake.resume = None
                    wake_store.save(conn, agent_id, row, now)
                return history.start_conversation(conn, agent_id, now)

        async with self._state(agent_id).lock:
            if self.running(agent_id):
                return None
            after = await self.parts.db.run(start)
        self._publish(agent_id, "new_conversation")
        _LOG.info(
            "code agent %s: the operator started a new conversation after turn %d",
            agent_id,
            after,
        )
        return after

    async def turn(self, agent_id: str, turn_id: int) -> dict[str, Any] | None:
        """One turn of an agent with its wake, or ``None``."""
        return await self.parts.db.run(
            lambda c: wake_store.get_turn(c, agent_id, turn_id)
        )

    async def state(self, agent_id: str) -> dict[str, Any]:
        """The wake state of an agent for the management API: the pending
        wake, each blocked fingerprint and the 100 newest other ones, and the
        20 newest turns without their wakes (``turn`` gives one wake)."""

        def read(conn: sqlite3.Connection) -> dict[str, Any]:
            row = wake_store.load(conn, agent_id)
            return {
                "pending": row.wake.to_data(),
                "reasons": row.wake.kinds(),
                "dirty_since": row.dirty_since,
                "fingerprints": [
                    f.to_data() for f in wake_store.fingerprints(conn, agent_id)
                ],
                "turns": wake_store.list_turns(conn, agent_id),
            }

        data = await self.parts.db.run(read)
        data["running"] = self.running(agent_id)
        data["runner"] = self.starter is not None and self.enabled()
        return data

    # ------------------------------------------------------------ timers

    async def _code_agents(self) -> list[Agent]:
        return [
            a
            for a in await self._reader.list_agents()
            if CODE.owns(a.definition) and a.enabled
        ]

    async def tick(self) -> None:
        """End the chat tickets that cannot get a turn, and try to start a
        turn for each pending wake."""
        await self.check_chats()
        if not self.enabled() or self.starter is None:
            return
        agents = await self.parts.db.run(wake_store.pending_agents)
        try:
            await self.check_holds(agents)
        except Exception:
            _LOG.exception("the budget check of the holds failed")
        for agent_id in agents:
            await self.maybe_start(agent_id)

    async def check_holds(self, pending: Sequence[str]) -> None:
        """The budget check of each due hold (TASK-164, module docstring).
        ``pending`` are the agents with a pending wake.

        The check classifies the agents first and estimates only the
        pending agents of a hold that can settle (review N3). It settles
        the holds of the agents before the holds of their ancestors and of
        the installation. A pending agent whose hold stays counts as idle
        for the wider holds: it cannot start on this tick."""
        holds = self.parts.holds
        if holds is None:
            return
        due = await holds.due_holds()
        if not due:
            return
        payers = await self._hold_payers(holds, due, set(pending))
        stopped: set[str] = set()
        estimates: dict[str, int | None] = {}
        for hold in sorted(due, key=lambda h: _hold_depth(h, payers), reverse=True):
            mine = [p for p in payers if hold.payer in p.depth]
            if any(p.state == "busy" for p in mine):
                stopped.update(p.agent.id for p in mine)
                continue
            ready = [
                p for p in mine if p.state == "pending" and p.agent.id not in stopped
            ]
            if mine and not ready:
                continue
            for p in ready:
                if p.agent.id not in estimates:
                    estimates[p.agent.id] = await self._next_call(p.agent)
            known = [e for p in ready if (e := estimates[p.agent.id]) is not None]
            needed = sum(known) if known else None
            result = await holds.settle_hold(hold, needed)
            if result is not True:
                stopped.update(p.agent.id for p in ready)
            _LOG.info(
                "budget check of the hold of %s: next calls %s pico-USD, %s",
                hold.payer or "the installation",
                needed,
                "skipped (a newer refusal)"
                if result is None
                else ("cleared" if result else "kept"),
            )

    async def _hold_payers(
        self, holds: BudgetHolds, due: Sequence[DueHold], pending: set[str]
    ) -> list[_Payer]:
        """The enabled code agents that pay from a due hold, classified
        with no estimate. A pending agent that another spent budget stops
        (a budget with no rest, or a hold that is not due) is idle: it
        cannot start on this tick, so it does not count in the sum."""
        keys = {h.payer for h in due}
        found: list[_Payer] = []
        for agent in await self._code_agents():
            chain = await holds.payers(agent.id)
            depth = {p: len(chain) - i for i, p in enumerate(chain) if p in keys}
            if not depth:
                continue
            if self.running(agent.id):
                state = "busy"
            elif agent.id not in pending or any(
                b.payer not in keys for b in await holds.spent_budgets(agent.id)
            ):
                state = "idle"
            else:
                state = "pending"
            found.append(_Payer(agent, state, depth))
        return found

    async def _next_call(self, agent: Agent) -> int | None:
        """The estimate of the first call of the next turn of ``agent``
        with the margin, or ``None`` when the estimator does not know it.
        The model is the choice of the oldest chat message of the pending
        wake, as ``maybe_start`` takes it, else the model of the
        definition."""
        estimator = self.estimator
        if estimator is None:
            return None
        row = await self.parts.db.run(lambda c: wake_store.load(c, agent.id))
        estimate = await estimator.next_call_pusd(agent, first_model(row.wake))
        if estimate is None:
            return None
        return estimate * (100 + NEXT_CALL_MARGIN_PERCENT) // 100

    async def check_attempts(self) -> None:
        """Close the fix attempts of each agent that stayed quiet."""
        if not self.enabled():
            return
        for agent in await self._code_agents():
            try:
                await self.close_quiet_attempts(agent)
            except Exception:
                _LOG.exception("code agent %s: the attempt check failed", agent.id)

    async def check_cache_expiry(self) -> None:
        """Start a cache expiry compaction for each agent that has one due
        (TASK-99). Only an idle agent gets one: no turn runs, the pending
        wake is empty, the daily budget is not spent, and no conversation
        trigger fires before the cache expires (TASK-160). The
        compaction holds the turn slot of the agent, like a turn: a reason
        that arrives meanwhile starts its turn after the compaction."""
        compactor = self.compactor
        if compactor is None or self.starter is None or not self.enabled():
            return
        for agent in await self._code_agents():
            try:
                await self._check_expiry(agent, compactor)
            except Exception:
                _LOG.exception("code agent %s: the cache expiry check failed", agent.id)

    async def _idle(self, agent_id: str) -> bool:
        """True when no turn runs and the pending wake of the agent is empty."""
        if self.running(agent_id):
            return False
        row = await self.parts.db.run(lambda c: wake_store.load(c, agent_id))
        return row.wake.empty()

    async def _wake_before(self, agent: Agent, at: datetime) -> bool:
        """True when a conversation trigger of the agent fires at or before
        ``at``: then the turn reads the warm cache, and a compaction would
        stack with it."""
        if self.parts.next_conversation is None:
            return False
        fire = await self.parts.next_conversation(agent.id)
        return fire is not None and fire <= at

    async def _check_expiry(self, agent: Agent, compactor: CacheCompactor) -> None:
        if not await self._idle(agent.id) or not await self._budget_ok(agent.id):
            return
        plan = await compactor.cache_plan(agent)
        if plan is None or await self._wake_before(agent, plan.expires):
            return
        state = self._state(agent.id)
        async with state.lock:
            if not self.enabled() or not await self._idle(agent.id):
                return
            state.stop = None
            state.compacting = True
            state.task = asyncio.ensure_future(self._compact(agent, compactor, plan))
        self._publish(agent.id, "cache_compaction_started")

    async def _compact(
        self, agent: Agent, compactor: CacheCompactor, plan: Plan
    ) -> None:
        cancelled = False
        # No person started the compaction: the budget of the agent applies,
        # also when the task inherited an operator turn (TASK-142).
        token = current_operator.set(None)
        try:
            action = await compactor.compact_before_expiry(agent, plan)
            _LOG.info(
                "code agent %s: cache expiry compaction of turn %d: %s",
                agent.id,
                plan.turn_id,
                action,
            )
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            current_operator.reset(token)
            self._state(agent.id).compacting = False
            self._publish(agent.id, "cache_compaction_ended")
            # A reason that arrived during the compaction starts its turn.
            # Not after a cancel: an app stop (``close``) or a stop of the
            # agent must start no turn.
            if not cancelled:
                self._spawn(self._after(agent.id))

    async def check_dirty(self) -> None:
        """Add the ``commit_reminder`` reason for each tree that stays dirty
        for the reminder interval (design-code-first 13)."""
        repos = self.parts.repos()
        if not self.enabled() or repos is None:
            return
        for agent in await self._code_agents():
            if self.running(agent.id):
                continue
            try:
                await self._check_dirty(agent, repos)
            except Exception:
                _LOG.exception("code agent %s: the dirty check failed", agent.id)

    async def _check_dirty(self, agent: Agent, repos: RepoService) -> None:
        if not repos.paths(agent.id).git_dir.exists():
            return
        changes = await repos.git(agent.id).changes()
        now = self.parts.now()
        own = agent.definition.turns.commit_reminder_hours
        hours = own if own is not None else self.parts.commit_reminder_hours()
        interval = timedelta(hours=hours)

        def check(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = wake_store.load(conn, agent.id)
                if not changes:
                    if row.dirty_since is not None:
                        row.dirty_since = None
                        row.wake.commit_reminder = None
                        wake_store.save(conn, agent.id, row, now.isoformat())
                    return
                if row.dirty_since is None:
                    row.dirty_since = now.isoformat()
                if now - datetime.fromisoformat(row.dirty_since) >= interval:
                    row.wake.add_commit_reminder(
                        {
                            "dirty_since": row.dirty_since,
                            "count": len(changes),
                            "files": [
                                f"{status} {path}"
                                for status, path in changes[:MAX_REMINDER_FILES]
                            ],
                        }
                    )
                wake_store.save(conn, agent.id, row, now.isoformat())

        async with self._state(agent.id).lock:
            await self.parts.db.run(check)

    async def check_stale_outputs(self) -> None:
        """Warn each code agent once for each new set of stale required
        outputs (TASK-126), in live and in shadow mode. When no output is
        stale any more, the warning clears: a reason that still waits goes,
        and the next stale set warns again."""
        source = self.parts.stale_outputs
        if not self.enabled() or source is None:
            return
        now = self.parts.now()
        outages = self.parts.outages()
        if outages is not None and outages.outage_overlaps(now, now):
            # The outputs wait for HA (TASK-136): no warning, and no clear.
            return
        for agent in await self._code_agents():
            try:
                stale = await source(agent, now)
                await self._stale_check(agent.id, stale, now)
            except Exception:
                _LOG.exception("code agent %s: the stale output check failed", agent.id)

    async def _stale_check(
        self, agent_id: str, stale: Sequence[StaleOutput], now: datetime
    ) -> None:
        at = now.isoformat()

        def decide(conn: sqlite3.Connection) -> str | None:
            with transaction(conn):
                return _stale_decision(conn, agent_id, stale, now)

        async with self._state(agent_id).lock:
            fingerprint = await self.parts.db.run(decide)
        if fingerprint is None:
            return
        await self.failure(
            agent_id,
            Failure(
                fingerprint=fingerprint,
                kind="error",
                at=at,
                source=STALE_SOURCE,
                case=stale_text(stale, now),
            ),
        )

    async def close(self) -> None:
        """Cancel each turn and each background step."""
        tasks = [*self._tasks]
        tasks += [s.task for s in self._states.values() if s.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for wait in self._chats.values():
            if not wait.future.done():
                wait.future.cancel()
        self._chats.clear()
