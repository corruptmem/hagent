"""Tests of reviews as a convention (task-59).

A review is an invocation whose caller data has ``review.reason``. The
instruction-change review, the manual review (source ``system``) and an
old queued schedule with ``review: true`` (source ``schedule``) go through
the handler chain. A trigger with ``deliver = "conversation"`` (source
``review``, reason ``trigger``, TASK-160) skips the handlers and goes to
the fallback, as the old minimum wake-up did. The router fixtures come
from ``test_router``: ``FakeTurns`` scripts the agent turns, so no test
calls a provider or HA.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.common.reviews import FollowUp, review_reason
from hagent_app.link.protocol import LinkError, parse_invoke
from hagent_app.pipeline.forks import ForkOutcome
from hagent_app.pipeline.stage import RuleOutcome, RuleRequest
from hagent_app.router import InvocationRequest
from hagent_app.router.coalesce import merge_key
from hagent_app.router.models import NO_RULE_SOURCES, SOURCES
from helpers.router import pipeline_of
from helpers.wait import polls
from test_router import Env, env, req, started

__all__ = ["env"]

TRIGGER = {
    "review": {
        "reason": "trigger",
        "trigger": {
            "id": "t1",
            "item_id": "t1",
            "type": "time",
            "deliver": "conversation",
            "due_at": "2026-11-24T10:00:00+00:00",
            "missed_count": 1,
        },
    }
}
INSTRUCTIONS = {
    "review": {
        "reason": "instructions_changed",
        "old_version": 1,
        "new_version": 2,
        "epoch": 2,
    }
}


class Stage:
    """A rule stage that records each request, and answers or declines."""

    def __init__(self, *, answer: bool) -> None:
        self.answer = answer
        self.seen: list[InvocationRequest] = []

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        self.seen.append(request.request)
        if self.answer:
            return RuleOutcome(answered=True, result="from a handler", rule_id="r1")
        return RuleOutcome(answered=False, reason="declined")


def review_schedule(agent: Agent, item: str = "s1", due: str = "10:00") -> Any:
    """A fire of a schedule with ``review: true``, as the scheduler makes it."""
    return InvocationRequest(
        agent.id,
        "schedule",
        data={
            "schedule": {
                "id": item,
                "type": "cron",
                "cron": "0 * * * *",
                "due_at": f"2026-11-24T{due}:00+00:00",
                "missed_count": 1,
            },
            "review": {"reason": "schedule"},
        },
        caller={"schedule_id": item, "review": "schedule"},
    )


async def _stage(env: Env, *, answer: bool) -> Stage:
    stage = Stage(answer=answer)
    await env.router.stop()
    await env.restart_router(stage)
    return stage


# ------------------------------------------------------------ the convention


def test_review_reason_follows_the_convention() -> None:
    assert review_reason("review", TRIGGER) == "trigger"
    # An old queued wake-up row without data is still the wake-up.
    assert review_reason("review", {}) == "wake_up"
    assert review_reason("system", {"review": {"reason": "manual"}}) == "manual"
    assert review_reason("schedule", {"review": {"reason": "schedule"}}) == "schedule"
    assert review_reason("schedule", {"schedule": {"id": "s"}}) is None
    assert review_reason("system", {}) is None
    # Only the app writes data.review: other sources never count.
    for source in ("invoke", "ai_task", "assist", "chat", "peer", "parent", "event"):
        assert review_reason(source, {"review": {"reason": "manual"}}) is None


@pytest.mark.parametrize("source", ["invoke", "ai_task", "parent", "peer"])
def test_only_the_app_writes_data_review(source: str) -> None:
    """A caller of another source cannot make a review (task-59, M1)."""
    caller = {"peer": {"agent_id": "b" * 32}} if source == "peer" else {}
    forged = InvocationRequest("a" * 32, source, data=INSTRUCTIONS, caller=caller)
    assert forged.review is None
    assert "review" not in forged.turn_data
    # The same holds for a schedule invocation without the mark of the
    # scheduler.
    unmarked = InvocationRequest(
        "a" * 32, "schedule", data={"review": {"reason": "schedule"}}
    )
    assert unmarked.review is None
    assert "review" not in unmarked.turn_data


def test_only_the_wake_up_skips_the_handlers() -> None:
    assert "system" in SOURCES
    assert "review" in NO_RULE_SOURCES
    assert "system" not in NO_RULE_SOURCES
    assert "schedule" not in NO_RULE_SOURCES


def test_the_link_refuses_the_system_source() -> None:
    message = {"type": "invoke", "agent_id": "a" * 32, "source": "system"}
    with pytest.raises(LinkError):
        parse_invoke(message)
    message["source"] = "review"
    with pytest.raises(LinkError):
        parse_invoke(message)


# ------------------------------------------------------------------- AC 1


async def test_a_review_schedule_goes_through_the_handlers(env: Env) -> None:
    stage = await _stage(env, answer=True)
    agent = await env.agent()
    result = await env.router.invoke(review_schedule(agent))
    assert result.status == "ok"
    assert result.path == "rule"
    assert [r.source for r in stage.seen] == ["schedule"]
    assert stage.seen[0].data["review"] == {"reason": "schedule"}
    assert env.turns.calls == []


async def test_a_declined_review_schedule_gets_the_wake_up_note(env: Env) -> None:
    stage = await _stage(env, answer=False)
    pipeline_of(env.router).prompt_settings = {"review_prompt": "Look."}.get
    agent = await env.agent()
    result = await env.router.invoke(review_schedule(agent))
    assert result.path == "agent_turn"
    assert len(stage.seen) == 1
    [call] = env.turns.calls
    assert call.turn.source == "schedule"
    assert call.turn.data["text"] == "Look."
    assert call.turn.data["review"] == {"reason": "schedule"}


async def test_a_plain_schedule_gets_no_wake_up_note(env: Env) -> None:
    await _stage(env, answer=False)
    pipeline_of(env.router).prompt_settings = {"review_prompt": "Look."}.get
    agent = await env.agent()
    plain = review_schedule(agent)
    data = dict(plain.data)
    del data["review"]
    await env.router.invoke(InvocationRequest(agent.id, "schedule", data=data))
    [call] = env.turns.calls
    assert "text" not in call.turn.data


@pytest.mark.parametrize("reason", ["manual", "instructions_changed"])
async def test_a_system_review_goes_through_the_handlers(env: Env, reason: str) -> None:
    stage = await _stage(env, answer=False)
    pipeline_of(env.router).prompt_settings = {"review_prompt": "Look."}.get
    agent = await env.agent()
    data = (
        INSTRUCTIONS
        if reason == "instructions_changed"
        else {"review": {"reason": reason}}
    )
    handle = await env.router.submit_follow_up(
        agent.id, FollowUp("system", data, {"review": reason})
    )
    result = await handle.result()
    assert result.path == "agent_turn"
    assert [r.source for r in stage.seen] == ["system"]
    [call] = env.turns.calls
    assert call.turn.source == "system"
    assert call.turn.data["text"] == "Look."


async def test_a_handler_that_answers_the_instruction_review_ends_it(
    env: Env,
) -> None:
    """Else each later turn would queue the pending review again."""
    await _stage(env, answer=True)
    ended: list[tuple[str, int]] = []

    async def clear_review(agent_id: str, epoch: int) -> None:
        ended.append((agent_id, epoch))

    pipeline_of(env.router).clear_review = clear_review
    agent = await env.agent()
    handle = await env.router.submit_follow_up(
        agent.id,
        FollowUp("system", INSTRUCTIONS, {"review": "instructions_changed"}),
    )
    assert (await handle.result()).path == "rule"
    assert ended == [(agent.id, 2)]
    # A manual review ends nothing.
    manual = await env.router.submit_follow_up(
        agent.id, FollowUp("system", {"review": {"reason": "manual"}}, {})
    )
    await manual.result()
    # An automation cannot end the review with a made-up data.review.
    await env.router.invoke(req(agent, data=dict(INSTRUCTIONS)))
    assert ended == [(agent.id, 2)]


@pytest.mark.parametrize("source", ["invoke", "parent"])
async def test_a_forged_review_passes_the_review_guard(env: Env, source: str) -> None:
    """``data.review is not defined`` holds for hagent.invoke and a parent."""
    stage = await _stage(env, answer=False)
    ended: list[tuple[str, int]] = []

    async def clear_review(agent_id: str, epoch: int) -> None:
        ended.append((agent_id, epoch))

    pipeline_of(env.router).clear_review = clear_review
    pipeline_of(env.router).prompt_settings = {"review_prompt": "Look."}.get
    agent = await env.agent()
    caller = {"parent_agent_id": "b" * 32} if source == "parent" else {}
    result = await env.router.invoke(
        InvocationRequest(agent.id, source, data=INSTRUCTIONS, caller=caller)
    )
    assert result.path == "agent_turn"
    [seen] = stage.seen
    assert "review" not in seen.turn_data
    [call] = env.turns.calls
    assert "review" not in call.turn.data
    # No wake-up note: it is not a review.
    assert "text" not in call.turn.data
    assert ended == []


class ForkStage:
    """A fork handler: it answers at once and runs its body in a fork."""

    def __init__(self, env: Env, *, answer: bool) -> None:
        self.env = env
        self.answer = answer
        self.release = asyncio.Event()
        self.forks: list[str] = []

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        async def body(agent: Agent, fork_id: str) -> ForkOutcome:
            await self.release.wait()
            if self.answer:
                return ForkOutcome(answered=True, result="reviewed")
            return ForkOutcome(answered=False, reason="nothing to do")

        handle = await pipeline_of(self.env.router).forks.fork(
            request.agent.id,
            "run the handler",
            origin="handler",
            started_by=request.invocation_id,
            handler={"id": "r1", "version": 1},
            source=request.request.source,
            body=body,
        )
        self.forks.append(str(handle.invocation_id))
        return RuleOutcome(
            answered=True,
            result={"fork_id": handle.invocation_id, "status": "started"},
            rule_id="r1",
            rule_version=1,
            forked=True,
        )


@pytest.mark.parametrize("answer", [True, False])
async def test_a_fork_handler_ends_the_review_only_when_its_fork_answers(
    env: Env, answer: bool
) -> None:
    """Task-59 L1: a fork that declines or fails leaves the review pending."""
    stage = ForkStage(env, answer=answer)
    await env.router.stop()
    await env.restart_router(stage)
    ended: list[tuple[str, int]] = []

    async def clear_review(agent_id: str, epoch: int) -> None:
        ended.append((agent_id, epoch))

    pipeline_of(env.router).clear_review = clear_review
    agent = await env.agent()
    handle = await env.router.submit_follow_up(
        agent.id,
        FollowUp("system", INSTRUCTIONS, {"review": "instructions_changed"}),
    )
    assert (await handle.result()).path == "rule"
    # The fork runs: the review is still pending.
    assert ended == []
    stage.release.set()
    [fork_id] = stage.forks
    await _ended(env, fork_id)
    assert ended == ([(agent.id, 2)] if answer else [])


async def _ended(env: Env, invocation_id: str) -> None:
    for _ in polls():
        row = await env.router.get(invocation_id)
        if row is not None and row["status"] not in {"queued", "running"}:
            return
        await asyncio.sleep(0.005)
    raise AssertionError(invocation_id)


async def test_a_queued_old_review_is_not_queued_twice(env: Env) -> None:
    """Task-59 L2: after the upgrade, the pending review of the epoch comes
    back with the source ``system``. A queued row of the old version has
    the source ``review``. The router keeps one of them."""
    agent = await env.agent()
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    old = await env.router.submit_follow_up(
        agent.id, FollowUp("review", INSTRUCTIONS, {"review": "instructions_changed"})
    )
    new = await env.router.submit_follow_up(
        agent.id, FollowUp("system", INSTRUCTIONS, {"review": "instructions_changed"})
    )
    assert new.invocation_id == old.invocation_id
    # Another epoch is another review.
    other = dict(INSTRUCTIONS["review"], epoch=3)
    third = await env.router.submit_follow_up(
        agent.id, FollowUp("system", {"review": other}, {})
    )
    assert third.invocation_id != old.invocation_id
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await busy.result()
    await old.result()
    await third.result()


# ------------------------------------------------------------------- AC 2


async def test_a_conversation_trigger_skips_every_handler(env: Env) -> None:
    """TASK-160: the instructions of the trigger are the request text."""
    stage = await _stage(env, answer=True)
    pipeline_of(env.router).prompt_settings = {"review_prompt": "Look."}.get
    agent = await env.agent()
    result = await env.router.invoke(
        InvocationRequest(
            agent.id,
            "review",
            text="Check the rules of the hall.",
            data=TRIGGER,
            caller={"review": "trigger", "trigger_id": "t1"},
        )
    )
    assert result.path == "agent_turn"
    assert stage.seen == []
    [call] = env.turns.calls
    assert call.turn.source == "review"
    assert call.turn.data["text"] == "Check the rules of the hall."
    assert call.turn.data["review"]["reason"] == "trigger"
    assert call.turn.data["review"]["trigger"]["id"] == "t1"


async def test_a_conversation_trigger_without_instructions_gets_the_note(
    env: Env,
) -> None:
    """With no instructions, the wake-up note of the settings applies."""
    await _stage(env, answer=True)
    pipeline_of(env.router).prompt_settings = {"review_prompt": "Look."}.get
    agent = await env.agent()
    await env.router.invoke(
        InvocationRequest(
            agent.id, "review", data=TRIGGER, caller={"review": "trigger"}
        )
    )
    [call] = env.turns.calls
    assert call.turn.data["text"] == "Look."


# ------------------------------------------------------------- coalescing


def test_a_review_schedule_has_no_merge_key() -> None:
    agent: Any = type("A", (), {"id": "a" * 32})()
    assert merge_key(review_schedule(agent)) is None
    plain = review_schedule(agent)
    data = dict(plain.data)
    del data["review"]
    same = InvocationRequest(agent.id, "schedule", data=data, caller=plain.caller)
    assert merge_key(same) == ("schedule", "s1")


async def test_two_waiting_fires_of_a_review_schedule_never_merge(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "queued", "queue_size": 5})
    env.turns.gated = True
    busy = await env.router.submit(req(agent, "busy"))
    await started(env.turns, 1)
    first = await env.router.submit(review_schedule(agent, due="10:00"))
    second = await env.router.submit(review_schedule(agent, due="11:00"))
    env.turns.gated = False
    env.turns.calls[0].release.set()
    await busy.result()
    results = [await first.result(), await second.result()]
    assert [r.status for r in results] == ["ok", "ok"]
    assert all(r.coalesced_into is None for r in results)
    dues = [c.turn.data["schedule"]["due_at"] for c in env.turns.calls[1:]]
    assert dues == ["2026-11-24T10:00:00+00:00", "2026-11-24T11:00:00+00:00"]
    assert all("schedules" not in c.turn.data for c in env.turns.calls[1:])
