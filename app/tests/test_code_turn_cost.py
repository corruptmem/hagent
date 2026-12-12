"""Tests of the cost and the trace of the conversation turns of code agents
(TASK-71).

The tests prove the acceptance criteria:

- AC1: a chat invocation of a code agent has the path ``conversation``,
  names the turns that answered it, and shows their summed cost and
  tokens. The sum matches the meter (``provider_calls``).
- AC2: each conversation turn, of any wake reason, is an invocation row
  with its cost, tokens, status and a trace of its model and tool calls.
- AC3: the Cost view totals and the budget checks do not change.

They also cover the rules that keep the turn rows out of the work of the
router: its recovery never runs a turn row, and an interrupted turn ends
its row.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hagent_app.agents import store
from hagent_app.agents.models import Agent
from hagent_app.code import inspect_view, turn_rows, wake_store
from hagent_app.code.conversation import model_tool_name, run_id
from hagent_app.code.waker import TurnOutcome, WakeParts, Waker
from hagent_app.code.wakes import Wake
from hagent_app.inspection import queries
from hagent_app.providers import meter
from hagent_app.router import store as router_store
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.code import CODE_DEFINITION
from helpers.router import make_router
from helpers.views import TRACE_VIEWS
from helpers.wait import WAIT_SECONDS, wait_until
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from test_code_chat import ChatCode, _chat_request, _ctx, wenv
from test_code_conversation import CONTROL_KITCHEN, Rig, _call_then_done, rig
from test_code_wakes import Env, Starter

__all__ = ["rig", "wenv"]

PUSD = 10**12
DAY = "2026-11-29"


async def _provider_call(  # noqa: PLR0913 - one argument for each column
    db: Database,
    agent_id: str,
    invocation_id: str,
    *,
    usd: float,
    tokens: int = 100,
    cache_read: int = 0,
    output: int = 10,
) -> None:
    now = datetime.now(UTC).isoformat()
    await db.run(
        lambda c: c.execute(
            "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
            " agent_id, provider, call_type, model, status, input_tokens,"
            " cache_read_tokens, output_tokens, cost_pusd, cost_source,"
            " invocation_id, purpose) VALUES (?, ?, ?, ?, 'openai', 'chat', 'm',"
            " 'ok', ?, ?, ?, ?, 'price_table', ?, 'code_turn')",
            (
                now,
                now,
                DAY,
                agent_id,
                tokens,
                cache_read,
                output,
                int(usd * PUSD),
                invocation_id,
            ),
        )
    )


class MeteredStarter(Starter):
    """A fake turn starter whose turns make provider calls under the meter
    ID of the turn, as the conversation runner does. ``outcomes`` gives the
    outcome of each turn in order."""

    def __init__(self, db: Database, outcomes: list[TurnOutcome]) -> None:
        super().__init__()
        self.db = db
        self.outcomes = outcomes
        self.costs: list[float] = [0.002, 0.003]

    async def __call__(self, agent: Agent, wake: Wake, turn_id: int) -> TurnOutcome:
        rid = run_id(agent.id, turn_id)
        for usd in self.costs:
            await _provider_call(self.db, agent.id, rid, usd=usd, cache_read=40)
        self.outcome = self.outcomes.pop(0) if self.outcomes else TurnOutcome()
        return await super().__call__(agent, wake, turn_id)


async def _sum(db: Database, ids: list[str]) -> tuple[int, int, int]:
    """The meter sums of ``ids``: cost (pUSD), input and output tokens."""
    marks = ", ".join("?" * len(ids))
    row = await db.run(
        lambda c: c.execute(
            "SELECT SUM(cost_pusd), SUM(input_tokens), SUM(output_tokens)"  # noqa: S608 - marks only
            f" FROM provider_calls WHERE invocation_id IN ({marks})",
            ids,
        ).fetchone()
    )
    return int(row[0]), int(row[1]), int(row[2])


def _list(db: Database, agent_id: str) -> Any:
    return db.run(
        lambda c: queries.list_invocations(
            c, queries.InvocationFilter(agent_id=agent_id), TRACE_VIEWS
        )
    )


# ------------------------------------------------------------ AC1


async def test_a_chat_invocation_shows_the_summed_cost_of_its_turns(
    wenv: Env,
) -> None:
    """AC1: the first turn fails, the second answers. The chat invocation
    has the path conversation, names both turns, and its sums match the
    meter. Its own row keeps the cost 0, so nothing counts twice."""
    agent = await wenv.agent()
    starter = MeteredStarter(
        wenv.db, [TurnOutcome(ok=False, error="boom"), TurnOutcome(reply="hi")]
    )
    wenv.waker.starter = starter
    router = make_router(turns=None)
    router.code = ChatCode(wenv.waker)
    await router.start(_ctx(wenv.db, wenv.base))
    try:
        handle = await router.submit(_chat_request(agent, "hello"))
        await wait_until(lambda: len(starter.turns) == 1)
        await wenv.waker.idle()
        # The failed turn put the message back; the next tick runs it.
        await wenv.turn()
        result = await asyncio.wait_for(handle.result(), WAIT_SECONDS)
    finally:
        await router.stop()
    assert (result.status, result.path) == ("ok", "conversation")
    turns = [run_id(agent.id, 1), run_id(agent.id, 2)]
    items = {i["id"]: i for i in await _list(wenv.db, agent.id)}
    chat = items[handle.invocation_id]
    assert chat["path"] == "conversation"
    assert chat["cost_usd"] == 0
    answered = chat["answered_by"]
    assert [t["invocation_id"] for t in answered["turns"]] == turns
    assert [t["status"] for t in answered["turns"]] == ["failed", "ok"]
    cost, tokens_in, tokens_out = await _sum(wenv.db, turns)
    assert answered["cost_usd"] == cost / PUSD
    assert answered["input_tokens"] == tokens_in
    assert answered["output_tokens"] == tokens_out
    assert answered["model_calls"] == 4
    # The trace of the chat invocation has the same sums.
    trace = await wenv.db.run(
        lambda c: queries.invocation_trace(c, handle.invocation_id, TRACE_VIEWS)
    )
    assert trace is not None
    assert trace["invocation"]["answered_by"] == answered
    # The summary counts the cost of the turns once: on the turn rows.
    total = sum(i["cost_usd"] for i in items.values())
    assert total == cost / PUSD


# ------------------------------------------------------------ AC2


async def test_each_turn_of_any_reason_is_an_invocation_row(wenv: Env) -> None:
    """AC2: an attention turn and a failed error turn each have a row with
    the source of their reasons, the path conversation, the status, the
    cost and the tokens of the meter."""
    agent = await wenv.agent()
    starter = MeteredStarter(wenv.db, [TurnOutcome(reply="seen")])
    wenv.waker.starter = starter
    await wenv.waker.attention(
        agent.id, "look at the boiler", wenv.clock.now.isoformat(), "inv-a"
    )
    await wenv.turn()
    starter.outcomes = [TurnOutcome(ok=False, error="ProviderError: down")]
    # Issues turns keep 10 minutes apart (TASK-82.4).
    wenv.clock.advance(minutes=10)
    await wenv.fail(agent, "fp-1")
    await wenv.turn()
    items = {i["id"]: i for i in await _list(wenv.db, agent.id)}
    first = items[run_id(agent.id, 1)]
    assert (first["source"], first["path"], first["status"]) == (
        "wake:attention",
        "conversation",
        "ok",
    )
    assert first["turn"]["reasons"] == ["attention"]
    assert first["agent_version"] == agent.version
    cost, tokens_in, tokens_out = await _sum(wenv.db, [run_id(agent.id, 1)])
    assert first["cost_usd"] == cost / PUSD
    assert (first["input_tokens"], first["output_tokens"]) == (tokens_in, tokens_out)
    second = items[run_id(agent.id, 2)]
    assert second["source"] == "wake:error"
    assert (second["status"], second["error_code"]) == ("error", "turn_failed")
    trace = await wenv.db.run(
        lambda c: queries.invocation_trace(c, run_id(agent.id, 1), TRACE_VIEWS)
    )
    assert trace is not None
    assert len(trace["provider_calls"]) == 2
    [turn] = trace["turns"]
    assert turn["status"] == "ok"
    assert turn["result"] == "seen"
    assert turn["input"]["attention"]
    assert turn["usage"]["requests"] == 2


async def test_a_failed_turn_stores_its_request_id(wenv: Env) -> None:
    """TASK-91: the turn row, the invocation row and the trace of a turn
    that a provider error ended hold the provider request ID."""
    agent = await wenv.agent()
    starter = MeteredStarter(
        wenv.db,
        [TurnOutcome(ok=False, error="ModelHTTPError: 400", request_id="req_t")],
    )
    wenv.waker.starter = starter
    await wenv.fail(agent, "fp-1")
    await wenv.turn()
    ident = run_id(agent.id, 1)
    row = await wenv.db.run(
        lambda c: c.execute(
            "SELECT t.request_id, i.request_id FROM code_turns t"
            " JOIN invocations i ON i.id = ? WHERE t.id = 1",
            (ident,),
        ).fetchone()
    )
    assert tuple(row) == ("req_t", "req_t")
    trace = await wenv.db.run(lambda c: queries.invocation_trace(c, ident, TRACE_VIEWS))
    assert trace is not None
    assert trace["invocation"]["request_id"] == "req_t"
    assert trace["turns"][0]["request_id"] == "req_t"
    items = {i["id"]: i for i in await _list(wenv.db, agent.id)}
    assert items[ident]["request_id"] == "req_t"


async def test_the_trace_of_a_turn_holds_its_tool_calls(rig: Rig) -> None:
    """AC2 with the real runner: the model calls a tool outside the scope.
    The trace of the turn row shows the call, denied, with its audit row,
    and the final model text."""
    agent = await rig.agent(tools__ha=CONTROL_KITCHEN)
    rig.script.reply = _call_then_done(
        model_tool_name("ha.call_service"),
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.hall"},
        },
    )
    waker = Waker(WakeParts(db=rig.h.db, enabled=lambda: True))
    waker.starter = rig.runner
    try:
        future = await waker.send_chat(agent.id, "inv-1", "turn on the hall light")
        reply = await asyncio.wait_for(future, 30)
    finally:
        await waker.close()
    assert reply.ok, reply
    rid = run_id(agent.id, 1)
    trace = await rig.h.db.run(lambda c: queries.invocation_trace(c, rid, TRACE_VIEWS))
    assert trace is not None
    assert trace["invocation"]["source"] == "wake:chat"
    assert trace["invocation"]["turn"]["chat_invocation_ids"] == ["inv-1"]
    [turn] = trace["turns"]
    [call] = turn["tool_calls"]
    assert call["tool"] == model_tool_name("ha.call_service")
    assert call["arguments"]["target"] == {"entity_id": "light.hall"}
    assert call["ok"] is False
    assert call["scope_decision"] == "denied"
    assert call["audit"]["invocation_id"] == rid
    assert turn["result"] == "done"
    assert rig.h.ha.commands_of("call_service") == []
    # The trace links to the full call in the tree: the run of the turn in
    # .hagent/history/ at the brain commit of the turn.
    history = turn["history"]
    assert history["run_id"] == rid
    assert history["path"] == f".hagent/history/{rid}"
    assert history["commit"] == await rig.repos.brain_head(agent.id)
    assert call["tool_call_id"]
    tree = rig.repos.paths(agent.id).tree
    assert (tree / history["path"]).is_dir()
    # The chat link is a stored row, and the answer lookup reads it.
    links = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT chat_invocation_id, turn_id FROM code_turn_chats"
        ).fetchall()
    )
    assert [tuple(r) for r in links] == [("inv-1", 1)]
    found = await rig.h.db.run(lambda c: wake_store.answered_chat(c, agent.id, "inv-1"))
    assert found == (1, "done")


def test_the_tool_call_rows_hold_previews(tmp_path: Path) -> None:
    """A row of ``code_turn_tool_calls`` keeps a preview of the arguments
    and of the result, the full length of the result and the cut flag."""
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    size = turn_rows.PREVIEW_CHARS
    calls = [
        turn_rows.ToolCallRecord(
            tool="fs__read",
            tool_call_id="c1",
            arguments={"text": "a" * (size * 3)},
            ok=True,
            result="r" * (size * 5),
        ),
        turn_rows.ToolCallRecord(
            tool="fs__list", tool_call_id="c2", arguments={}, ok=True, result="x"
        ),
    ]
    turn_rows.add_tool_calls(conn, "code-a-1", calls, DAY)
    first, second = turn_rows.tool_calls(conn, "code-a-1")
    assert len(first["result"]) == size
    assert first["result_chars"] == size * 5
    assert len(json.loads(first["arguments"])) == size
    assert first["cut"] == 1
    assert (second["result"], second["cut"]) == ("x", 0)
    conn.close()


async def test_the_turn_infos_read_by_primary_key(tmp_path: Path) -> None:
    """The turn infos of a page read ``code_turns`` by its primary key and
    skip a row whose agent does not match the ID of the turn row."""
    db = await Database.open(tmp_path / "hagent.db")
    try:
        agent = await _code_agent(db)
        wake = Wake(chat=[{"invocation_id": "inv-9", "text": "hi"}])

        def start(conn: Any) -> int:
            return wake_store.start_turn(conn, agent.id, DAY, wake)

        turn_id = await db.run(start)
        ident = run_id(agent.id, turn_id)

        def infos(conn: Any) -> tuple[dict[str, Any], str]:
            sent: list[str] = []
            conn.set_trace_callback(sent.append)
            try:
                found = inspect_view._turn_infos(conn, [ident, f"code-other-{turn_id}"])
            finally:
                conn.set_trace_callback(None)
            [sql] = [q for q in sent if "FROM code_turns" in q]
            plan = " ".join(
                str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql)
            )
            return found, plan

        found, plan = await db.run(infos)
    finally:
        await db.close()
    assert list(found) == [ident]
    assert found[ident]["chat_invocation_ids"] == ["inv-9"]
    assert found[ident]["history"] == {
        "run_id": ident,
        "path": f".hagent/history/{ident}",
        "commit": None,
    }
    assert "SCAN t" not in plan


def test_the_tool_calls_come_from_the_messages_of_the_run() -> None:
    """The records skip the history of earlier runs, pair each call with
    its return, and mark a retry and a call that got no return."""
    old = ModelResponse(
        parts=[ToolCallPart("old", {}, tool_call_id="o1")], run_id="run-0"
    )
    messages: list[ModelMessage] = [
        old,
        ModelRequest(parts=[UserPromptPart("go")], run_id="run-1"),
        ModelResponse(
            parts=[
                ToolCallPart("a", {"x": 1}, tool_call_id="c1"),
                ToolCallPart("b", '{"y": 2}', tool_call_id="c2"),
                ToolCallPart("c", {}, tool_call_id="c3"),
            ],
            run_id="run-1",
        ),
        ModelRequest(
            parts=[
                ToolReturnPart("a", '{"ok": true, "data": 1}', tool_call_id="c1"),
                ToolReturnPart(
                    "b", "bad arguments", tool_call_id="c2", outcome="retried"
                ),
            ],
            run_id="run-1",
        ),
        ModelResponse(
            parts=[
                ToolCallPart("d", {}, tool_call_id="c4"),
            ],
            run_id="run-1",
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    "d",
                    json.dumps({"ok": False, "error": {"code": "out_of_scope"}}),
                    tool_call_id="c4",
                ),
            ],
            run_id="run-1",
        ),
        ModelResponse(parts=[TextPart("done")], run_id="run-1"),
    ]
    records = turn_rows.tool_call_records(messages)
    assert [(r.tool, r.ok, r.error_code) for r in records] == [
        ("a", True, None),
        ("b", False, "retried"),
        ("c", False, "no_result"),
        ("d", False, "out_of_scope"),
    ]
    assert records[1].arguments == {"y": 2}


async def test_the_router_recovery_never_runs_a_turn_row(wenv: Env) -> None:
    """A running turn row is not a queued invocation of the router, and an
    app stop during the turn ends the row as cancelled."""
    agent = await wenv.agent()
    wenv.starter.gate = asyncio.Event()
    await wenv.waker.attention(agent.id, "look", wenv.clock.now.isoformat(), "inv-a")
    await wenv.waker.tick()
    await wait_until(lambda: bool(wenv.starter.turns))
    rid = run_id(agent.id, 1)
    row = await wenv.db.run(lambda c: router_store.get(c, rid))
    assert row is not None
    assert row["status"] == "running"
    pending = await wenv.db.run(router_store.pending)
    assert rid not in [p.id for p in pending]
    now = datetime.now(UTC).isoformat()
    await wenv.db.run(lambda c: wake_store.interrupt_running(c, now))
    row = await wenv.db.run(lambda c: router_store.get(c, rid))
    assert row is not None
    assert (row["status"], row["error_code"]) == ("cancelled", "interrupted")
    wenv.starter.gate.set()


# ------------------------------------------------------------ AC3


async def test_the_cost_view_and_the_budget_do_not_change(tmp_path: Path) -> None:
    """AC3: the same provider calls, before and after the turn has an
    invocation row. The totals by agent, day and type and the spend of the
    budget stay the same. Only the path group of the calls moves from
    ``none`` to ``conversation``."""
    db = await Database.open(tmp_path / "hagent.db")
    try:
        env_agent = await _code_agent(db)
        rid = run_id(env_agent.id, 1)
        await _provider_call(db, env_agent.id, rid, usd=0.004)
        await _provider_call(db, env_agent.id, rid, usd=0.001, tokens=300)
        await _provider_call(db, env_agent.id, None, usd=0.002)  # type: ignore[arg-type]

        def snapshot(conn: Any) -> tuple[dict[str, Any], tuple[int, int]]:
            return queries.cost(conn, DAY, None), meter._totals(conn, DAY, env_agent.id)

        before, budget_before = await db.run(snapshot)

        def add_rows(conn: Any) -> None:
            conn.execute(
                "INSERT INTO code_turns (id, agent_id, started_at, reasons, wake,"
                " status) VALUES (1, ?, ?, '[\"schedule\"]', '{}', 'running')",
                (env_agent.id, DAY),
            )
            turn_rows.insert(
                conn,
                env_agent.id,
                turn_id=1,
                started_at=DAY,
                reasons=["schedule"],
                chat=[],
            )
            wake_store.end_turn(conn, 1, DAY, "ok", reloaded=False, reply="x")

        await db.run(add_rows)
        after, budget_after = await db.run(snapshot)
    finally:
        await db.close()
    assert budget_after == budget_before
    for key in ("total", "by_agent", "by_day", "by_type", "by_purpose", "by_day_agent"):
        assert after[key] == before[key], key
    paths_before = {p["path"]: p for p in before["by_path"]}
    paths_after = {p["path"]: p for p in after["by_path"]}
    assert paths_after["conversation"] | {"path": "none"} == paths_before["none"]
    assert "none" not in paths_after
    assert paths_after["other"] == paths_before["other"]


async def _code_agent(db: Database) -> Agent:
    return await db.run(
        lambda c: store.create_agent(
            c, store.parse_definition(json.dumps(CODE_DEFINITION))
        )
    )
