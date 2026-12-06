"""Epochs of the agent history (design section 13.1).

Each agent has one append-only history. An **epoch** is one base prompt
plus the history entries that follow it. At the start of each turn,
``EpochManager.prepare`` compares the current base prompt parts with the
current epoch:

1. If a settings part changed (instructions, tool definitions, scopes or
   store settings), or the epoch reached ``history_max_chars``, a new epoch
   starts. The summary model compacts the old epoch. The new epoch starts
   with the new base prompt, the summary entry and the latest messages of
   each recent conversation in full.
2. Otherwise, changes of rules, schedules, subscriptions, store files and
   main files go into the history as one update entry. The base prompt
   does not change.

The check runs only at the start of a turn (lazy compaction). Many changes
between two turns therefore cause one compaction. One lock for each agent
makes sure that compaction for one agent never runs twice at the same time.
Turns add their entry when they finish (``TurnHistory.append_entry``),
without the lock.

A new epoch for a change of instructions asks for one review invocation
(design section 14): ``EpochChange.follow_ups`` holds it. The router
submits it after the job of the turn ends. Test invocations (dry runs)
never change the history.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hagent_app.agents.definition import DefaultJob, ModelRef
from hagent_app.agents.job_models import no_defaults
from hagent_app.agents.models import Agent
from hagent_app.agents.prompts import PromptSettings, effective_prompt
from hagent_app.turns.config import TurnsConfig
from hagent_app.turns.entries import (
    next_state,
    summary_entry,
    update_entry,
    update_lines,
)
from hagent_app.turns.history import (
    NewEntry,
    TurnHistory,
    conversation_key,
    now_iso,
)
from hagent_app.turns.models import (
    SYSTEM_SOURCE,
    EpochReason,
    EpochRecord,
    FollowUp,
    HistoryEntry,
)
from hagent_app.turns.prompt import BaseParts
from hagent_app.turns.summaries import (
    ModelFactory,
    summarize_epoch,
    summary_model_ref,
)

_LOG = logging.getLogger(__name__)

# Queue one review invocation: the agent ID and the caller data.
type ReviewQueue = Callable[[str, Mapping[str, Any]], Awaitable[None]]

_SETTINGS_PARTS: tuple[EpochReason, ...] = ("instructions", "definition", "stores")
REVIEW_REASON = "instructions_changed"


@dataclass(frozen=True, slots=True)
class EpochChange:
    """One start of a new epoch, for the trace."""

    epoch: int
    previous_epoch: int | None
    reasons: tuple[EpochReason, ...]
    summary: str | None
    summary_model: str | None
    summary_error: str | None
    agent_version: int
    previous_version: int | None
    follow_ups: tuple[FollowUp, ...] = ()

    def detail(self) -> dict[str, Any]:
        """The JSON detail of the compaction record of the trace."""
        return {
            "epoch": self.epoch,
            "previous_epoch": self.previous_epoch,
            "reasons": list(self.reasons),
            "model": self.summary_model,
            "summary_error": self.summary_error,
            "agent_version": self.agent_version,
            "previous_version": self.previous_version,
            "review_queued": bool(self.follow_ups),
        }


@dataclass(frozen=True, slots=True)
class EpochView:
    """The epoch that one turn uses.

    ``entries`` holds the text of each entry, in order. ``last_seq`` is the
    last entry. ``written`` holds the entries that ``prepare`` wrote
    (summary, carried messages and update entries), for the search index.
    ``follow_ups`` holds the pending review of the epoch, if any: each turn
    asks the router for it until a review turn for the epoch finishes.
    ``reasoning`` holds the carried reasoning of each entry (task-60), in
    the order of ``entries``: the JSON text, or None. ``replays_off`` is
    true when the epoch sends no carried reasoning (a provider refused it).
    """

    base: str
    entries: tuple[str, ...]
    epoch: int | None
    last_seq: int | None
    change: EpochChange | None = None
    written: tuple[HistoryEntry, ...] = field(default=())
    follow_ups: tuple[FollowUp, ...] = ()
    reasoning: tuple[str | None, ...] = ()
    replays_off: bool = False


class EpochManager:
    """Start epochs and write update entries for each agent."""

    def __init__(
        self, history: TurnHistory, model_for: ModelFactory, config: TurnsConfig
    ) -> None:
        self._history = history
        self._model_for = model_for
        self._config = config
        self._locks: dict[str, asyncio.Lock] = {}
        # The stored prompt texts of the settings (task-26), or None.
        self.prompt_settings: PromptSettings | None = None
        # The installation default of each job model (TASK-168).
        self.job_default: Callable[[DefaultJob], ModelRef | None] = no_defaults

    def _lock(self, agent_id: str) -> asyncio.Lock:
        return self._locks.setdefault(agent_id, asyncio.Lock())

    async def prepare(
        self,
        agent: Agent,
        parts: BaseParts,
        *,
        dry_run: bool = False,
        manual: bool = False,
    ) -> EpochView:
        """Bring the history of the agent up to date for one turn.

        ``manual`` starts a new epoch even if nothing changed. A dry run
        reads only: it uses the new base prompt if a settings part changed,
        and shows pending updates without writing them.

        A stale snapshot (an agent version older than the version that
        started the current epoch) also reads only. The router reads the
        agent before the rule stage and the inputs, so a slow turn can reach
        this point after a newer version started an epoch. It must not
        start an epoch with the old settings or write an old state.
        """
        if dry_run:
            current = await self._history.current_epoch(agent.id)
            return await self._read_view(current, parts)
        async with self._lock(agent.id):
            current = await self._history.current_epoch(agent.id)
            if current is not None and agent.version < current.agent_version:
                return await self._read_view(current, parts)
            reasons = await self._reasons(current, parts, manual=manual)
            change: EpochChange | None = None
            written: list[HistoryEntry] = []
            if reasons:
                started = await self._new_epoch(agent, parts, current, reasons)
                if started is not None:
                    change, written = started
            if change is None and current is not None:
                entry = await self._update(agent, current, parts)
                if entry is not None:
                    written.append(entry)
            epoch = await self._history.current_epoch(agent.id)
            assert epoch is not None  # noqa: S101 - written above
            entries = await self._history.entries(agent.id, epoch.epoch)
        return EpochView(
            base=epoch.base,
            entries=tuple(e.text for e in entries),
            epoch=epoch.epoch,
            last_seq=entries[-1].seq if entries else None,
            change=change,
            written=tuple(written),
            follow_ups=pending_review(epoch),
            reasoning=tuple(e.reasoning for e in entries),
            replays_off=epoch.replays_off,
        )

    async def _read_view(
        self, current: EpochRecord | None, parts: BaseParts
    ) -> EpochView:
        """A view that writes nothing (dry runs and stale snapshots)."""
        if current is None:
            return EpochView(parts.render(), (), None, None)
        entries = await self._history.entries(current.agent_id, current.epoch)
        texts = [e.text for e in entries]
        reasoning = tuple(e.reasoning for e in entries)
        last = entries[-1].seq if entries else None
        if _changed_parts(current, parts):
            return EpochView(
                parts.render(),
                tuple(texts),
                current.epoch,
                last,
                reasoning=reasoning,
                replays_off=current.replays_off,
            )
        lines = update_lines(current.state, parts, self._config.record_max_chars)
        if lines:
            texts.append(update_entry(lines, now_iso()))
        return EpochView(
            current.base,
            tuple(texts),
            current.epoch,
            last,
            reasoning=reasoning,
            replays_off=current.replays_off,
        )

    async def _reasons(
        self, current: EpochRecord | None, parts: BaseParts, *, manual: bool
    ) -> list[EpochReason]:
        if current is None:
            return ["first"]
        reasons = _changed_parts(current, parts)
        if manual:
            reasons.append("manual")
        if not reasons:
            total, grown = await self._history.entries_size(
                current.agent_id, current.epoch
            )
            # Only a history that grew in this epoch can start a new one, so
            # that a long summary never causes a compaction on each turn.
            if grown and total >= self._config.history_max_chars:
                reasons.append("size")
        return reasons

    async def _new_epoch(
        self,
        agent: Agent,
        parts: BaseParts,
        current: EpochRecord | None,
        reasons: list[EpochReason],
    ) -> tuple[EpochChange, list[HistoryEntry]] | None:
        old: list[HistoryEntry] = []
        if current is not None:
            old = await self._history.entries(agent.id, current.epoch)
        summary: str | None = None
        error: str | None = None
        model: str | None = None
        if old:
            ref = summary_model_ref(agent, self.job_default("chat_compaction"))
            model = f"{ref.provider}/{ref.model}"
            try:
                summary = await summarize_epoch(
                    self._model_for,
                    agent,
                    old,
                    reasons,
                    ref=ref,
                    limit=self._config.summary_max_chars,
                    previous_version=current.agent_version if current else None,
                    instructions=effective_prompt(
                        agent.definition, "summary_instructions", self.prompt_settings
                    ).text,
                )
            except asyncio.CancelledError:
                raise
            except Exception as err:
                if reasons == ["size"]:
                    # The old epoch still works. The next turn tries again.
                    _LOG.exception("cannot summarise the history of %s", agent.id)
                    return None
                if "manual" in reasons and len(reasons) == 1:
                    raise
                _LOG.exception("cannot summarise the history of %s", agent.id)
                error = f"{type(err).__name__}: {err}"
        number = current.epoch + 1 if current is not None else 1
        follow_ups: tuple[FollowUp, ...] = ()
        if current is not None and "instructions" in reasons:
            follow_ups = (review_follow_up(agent, current, number),)
        # A review that is still pending goes on to the new epoch.
        review = follow_ups[0].data if follow_ups else None
        if review is None and current is not None:
            review = current.review
        hashes = parts.hashes()
        record = EpochRecord(
            agent_id=agent.id,
            epoch=number,
            created_at=now_iso(),
            reasons=tuple(reasons),
            agent_version=agent.version,
            previous_version=current.agent_version if current else None,
            instructions_sha256=hashes["instructions"],
            fingerprint=parts.fingerprint(),
            parts=hashes,
            base=parts.render(),
            state=parts.state(),
            summary=summary,
            summary_model=model,
            summary_error=error,
            review=review,
        )
        first: list[NewEntry] = []
        if current is not None:
            first.append(
                NewEntry(
                    "summary",
                    summary_entry(number, reasons, summary, record.created_at),
                )
            )
            first += self._carry(old)
        # Entries that turns add to the old epoch after this read move to the
        # new epoch. With no old entries, every entry of the old epoch moves.
        after_seq = None if current is None else (old[-1].seq if old else 0)
        written = await self._history.create_epoch(record, first, after_seq=after_seq)
        change = EpochChange(
            epoch=number,
            previous_epoch=current.epoch if current else None,
            reasons=tuple(reasons),
            summary=summary,
            summary_model=model,
            summary_error=error,
            agent_version=agent.version,
            previous_version=current.agent_version if current else None,
            follow_ups=follow_ups,
        )
        return change, written

    def _carry(self, old: Sequence[HistoryEntry]) -> list[NewEntry]:
        """The latest messages of each recent conversation, in full.

        The key of a conversation is its source and ID, so the one chat of
        the agent (ID ``chat``) never joins an Assist conversation with the
        same ID.
        """
        by_conversation: dict[str, list[HistoryEntry]] = {}
        for entry in old:
            if entry.kind in {"turn", "message"} and entry.conversation_id:
                key = conversation_key(entry.source or "", entry.conversation_id)
                by_conversation.setdefault(key, []).append(entry)
        recent = sorted(
            by_conversation.values(), key=lambda items: items[-1].seq, reverse=True
        )[: self._config.carry_conversations]
        keep = [e for items in recent for e in items[-self._config.carry_messages :]]
        keep.sort(key=lambda e: e.seq)
        return [
            NewEntry("message", e.text, e.turn_id, e.source, e.conversation_id)
            for e in keep
        ]

    async def _update(
        self, agent: Agent, current: EpochRecord, parts: BaseParts
    ) -> HistoryEntry | None:
        lines = update_lines(current.state, parts, self._config.record_max_chars)
        if not lines:
            return None
        return await self._history.add_update(
            agent.id,
            current.epoch,
            NewEntry("update", update_entry(lines, now_iso())),
            next_state(current.state, parts),
        )


def pending_review(epoch: EpochRecord) -> tuple[FollowUp, ...]:
    """The pending review of the epoch as a follow-up, or nothing."""
    if epoch.review is None:
        return ()
    return (FollowUp(SYSTEM_SOURCE, dict(epoch.review), {"review": REVIEW_REASON}),)


def review_epoch(data: Mapping[str, Any]) -> int | None:
    """The epoch of a review invocation after a change of instructions."""
    review = data.get("review")
    if not isinstance(review, Mapping) or review.get("reason") != REVIEW_REASON:
        return None
    epoch = review.get("epoch")
    return epoch if isinstance(epoch, int) else None


def review_follow_up(agent: Agent, current: EpochRecord, epoch: int) -> FollowUp:
    """The review invocation after a change of instructions.

    The source is ``system`` (task-59): the review goes through the handler
    chain like any other invocation, and the fallback answers it when no
    handler does.
    """
    return FollowUp(
        source=SYSTEM_SOURCE,
        data={
            "review": {
                "reason": REVIEW_REASON,
                "old_version": current.agent_version,
                "new_version": agent.version,
                "epoch": epoch,
            }
        },
        caller={"review": REVIEW_REASON},
    )


def _changed_parts(current: EpochRecord, parts: BaseParts) -> list[EpochReason]:
    hashes = parts.hashes()
    return [p for p in _SETTINGS_PARTS if current.parts.get(p) != hashes[p]]
