"""The code harness as the router sees it (TASK-208.1).

The router hands each invocation of a code agent to ``CodeHarness``. The
harness runs it on the code runtime (``CodeRunner``): a test on a one-off
worker, a chat message in a conversation turn, and every other invocation
on the warm worker of the agent (design-code-first 9).
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.code.contract import invocation_kind
from hagent_app.harness.interface import BaseHarness, HarnessRun
from hagent_app.harness.kinds import CODE
from hagent_app.router import outage
from hagent_app.router.models import (
    CHAT_SOURCE,
    CODE_RUNTIME_MISSING,
    CODE_SOURCE_UNSUPPORTED,
    FallbackReason,
    InvocationRequest,
    InvocationResult,
)

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.harness.descriptor import HarnessDescriptor
    from hagent_app.tools import StateView

_LOG = logging.getLogger(__name__)


class CodeChatLike(Protocol):
    """The reply of a conversation turn to one chat message
    (``hagent_app.code.waker.ChatReply``, TASK-68)."""

    @property
    def ok(self) -> bool: ...

    @property
    def text(self) -> str | None: ...

    @property
    def error(self) -> str | None: ...

    @property
    def code(self) -> str | None: ...


class CodeTestLike(Protocol):
    """The outcome of a test run of a code agent
    (``hagent_app.code.test_invocation.CodeTestRun``, TASK-68)."""

    @property
    def ok(self) -> bool: ...

    @property
    def response(self) -> Any: ...

    @property
    def outcome(self) -> dict[str, Any]: ...

    @property
    def planned(self) -> list[dict[str, Any]]: ...

    @property
    def denied(self) -> list[dict[str, Any]]: ...

    @property
    def calls(self) -> list[dict[str, Any]]: ...

    def error(self) -> str: ...


class CodeOutcomeLike(Protocol):
    """The outcome of one code invocation (``hagent_app.code.CodeOutcome``)."""

    @property
    def ok(self) -> bool: ...

    @property
    def response(self) -> Any: ...

    @property
    def reason(self) -> FallbackReason | None: ...

    @property
    def error(self) -> str | None: ...


class CodeRunner(Protocol):
    """The code runtime as the router sees it (task-66.4)."""

    def enabled(self) -> bool: ...

    async def invoke(
        self, agent: Agent, invocation_id: str, request: InvocationRequest
    ) -> CodeOutcomeLike: ...

    async def chat(
        self,
        agent: Agent,
        invocation_id: str,
        request: InvocationRequest,
        *,
        on_held: Callable[[], None] | None = None,
        on_taken: Callable[[], None] | None = None,
    ) -> CodeChatLike:
        """Wait for the reply of the turn. Call ``on_held`` each time the
        budget or a provider wait (TASK-169) holds the message in the
        pending wake, and ``on_taken`` each
        time a turn takes the held message (TASK-151)."""
        ...

    async def drop_chat(self, agent_id: str, invocation_id: str) -> None: ...

    async def test(
        self,
        agent: Agent,
        invocation_id: str,
        request: InvocationRequest,
        states: StateView | None = None,
    ) -> CodeTestLike: ...


def _conversation_chat(run: HarnessRun) -> bool:
    """True for a chat message to the conversation of the agent (TASK-68)."""
    return run.request.source == CHAT_SOURCE and not run.dry_run and not run.fork


class CodeHarness(BaseHarness):
    """The code harness. ``runner`` gives the code runtime, or ``None``
    when the app has none."""

    def __init__(self, runner: Callable[[], CodeRunner | None]) -> None:
        self._runner = runner

    @property
    # ty: the base has a writable attribute; this harness has a fixed descriptor.
    def descriptor(self) -> HarnessDescriptor:  # type: ignore[override]  # ty: ignore[incompatible-property-override]
        return CODE

    def refusal(
        self, agent: Agent, request: InvocationRequest, *, dry_run: bool
    ) -> tuple[str, str] | None:
        """A code agent never runs as a pipeline agent, also not in a test
        invocation. It runs on the code runtime when code_agents is on."""
        del agent
        code = self._runner()
        if code is None or not code.enabled():
            msg = "code agents do not run: the setting code_agents is off"
            return CODE_RUNTIME_MISSING, msg
        source = request.source
        if dry_run or source == CHAT_SOURCE:
            # A test runs on a one-off worker, and a chat message goes to
            # the conversation of the agent (TASK-68).
            return None
        if invocation_kind(source) is None:
            msg = f"code agents do not run {source} invocations in this version"
            return CODE_SOURCE_UNSUPPORTED, msg
        return None

    def required_outputs(
        self, conn: sqlite3.Connection, agent: Agent
    ) -> Mapping[str, int]:
        """The required outputs of the last valid declarations of
        ``agent`` (TASK-126)."""
        # Imported here: the declarations import the tools, and the tools
        # import the outputs package (import cycle).
        from hagent_app.code.declarations import get_last_valid  # noqa: PLC0415

        last = get_last_valid(conn, agent.id)
        return {} if last is None else last.required_outputs

    def keeps_on_stop(self, run: HarnessRun) -> bool:
        # The message waits in the pending wake of the code agent (TASK-68).
        # The row stays running, so the next start resumes it.
        return _conversation_chat(run)

    async def cancelled(self, run: HarnessRun) -> None:
        # The operator stops waiting: no later turn acts on the message
        # (TASK-68).
        code = self._runner()
        if _conversation_chat(run) and code is not None:
            await code.drop_chat(run.agent.id, run.invocation_id)

    def resumes(self, request: InvocationRequest) -> bool:
        # A chat message of a code agent waits in the pending wake of its
        # agent through a restart (TASK-68): it runs again, and its wait
        # finds the same message.
        return request.source == CHAT_SOURCE

    async def run(self, run: HarnessRun) -> InvocationResult:
        """Run the invocation on the worker of the code agent. A test runs
        on a one-off worker and a chat message in a conversation turn: they
        never reach the warm worker."""
        code = self._runner()
        assert code is not None  # noqa: S101 - checked in refusal
        if run.dry_run:
            return await self._test(run, code)
        if run.request.source == CHAT_SOURCE:
            return await self._chat(run, code)
        if not await run.wait_for_ha():
            return await run.fallback(
                "ha_unavailable",
                error=(
                    f"HA was not reachable for {outage.HA_WAIT_SECONDS:g} s; the "
                    "handler did not run"
                ),
            )
        try:
            outcome = await code.invoke(run.agent, run.invocation_id, run.request)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOG.exception(
                "the code runtime failed for invocation %s", run.invocation_id
            )
            return await run.fallback(
                "runtime_unavailable", error=f"{type(err).__name__}: {err}"
            )
        if outcome.ok:
            return await run.finish("ok", path="code", result=outcome.response)
        return await run.fallback(outcome.reason or "code_failed", error=outcome.error)

    async def _test(self, run: HarnessRun, code: CodeRunner) -> InvocationResult:
        """Run a test invocation of a code agent as a dry run (TASK-68)."""
        from hagent_app.code.oneoff import OneOffError  # noqa: PLC0415 - cycle

        try:
            test = await code.test(
                run.agent, run.invocation_id, run.request, run.states
            )
        except asyncio.CancelledError:
            raise
        except OneOffError as err:
            return await run.finish(
                "error", path="code", error_code=err.code, error=err.message
            )
        except Exception as err:
            _LOG.exception("the test run of invocation %s failed", run.invocation_id)
            return await run.fallback(
                "runtime_unavailable", error=f"{type(err).__name__}: {err}"
            )
        run.keep_test(code=test)
        if test.ok:
            return await run.finish("ok", path="code", result=test.response)
        reason: FallbackReason = (
            "invalid_result"
            if test.outcome.get("status") == "invalid"
            else "code_failed"
        )
        return await run.fallback(reason, error=test.error())

    async def _chat(self, run: HarnessRun, code: CodeRunner) -> InvocationResult:
        """Send a chat message to the conversation of a code agent and wait
        for the reply of its turn (TASK-68)."""
        from hagent_app.code.waker import ChatRefusedError  # noqa: PLC0415 - cycle

        try:
            reply = await code.chat(
                run.agent,
                run.invocation_id,
                run.request,
                on_held=run.release,
                on_taken=run.take_lane,
            )
        except asyncio.CancelledError:
            raise
        except ChatRefusedError as err:
            return await run.refuse(err.code, err.message)
        # The path ``conversation`` (TASK-71): a conversation turn answered
        # the message. The turn rows hold the cost (``code/turn_rows.py``).
        if reply.ok:
            return await run.finish("ok", path="conversation", result=reply.text)
        return await run.finish(
            "error",
            path="conversation",
            error_code=reply.code or "turn_failed",
            error=reply.error or "the conversation turn failed",
        )
