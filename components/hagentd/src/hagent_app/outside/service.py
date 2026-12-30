"""What a connected program can do (TASK-274): list its agents, send a message,
read the replies to its own messages, and read committed files.

Rules:

- Each call gets the ``Access`` of the request and checks the agent and the
  permission before it does anything (``_agent``). An agent outside the access
  gives the same error as an agent that does not exist.
- A message is an invocation with the source ``outside``. It obeys the budget and
  the limits of the agent, it answers no question and approves no request, and it
  names the program and the person who connected it.
- A program reads only the replies to messages that its own access sent. It never
  sees the chat.
- Files come from the **mirror** of a registered repository
  (``machine/mirror.py``): the commits on ``main``. So a call never reads the disk
  of the machine, and a file that is not in git stays private.
- Each text goes through the filter for the secrets that the app knows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from hagent_app.agents.service import AgentReader
from hagent_app.common.people import person_fields
from hagent_app.harness.descriptor import Feature, has
from hagent_app.machine.mirror import MirrorError, TreeEntry
from hagent_app.machine.repos import MachineRepos, list_repos
from hagent_app.outside.access import MESSAGE, PROPOSE, READ, Access, Accesses
from hagent_app.redact import PROGRAM_SECRET, REDACTED, clean
from hagent_app.router.models import OUTSIDE_KEY, OUTSIDE_SOURCE, InvocationRequest

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

MAX_TEXT: Final = 8000
MAX_WAIT: Final = 50
POLL_SECONDS: Final = 0.5
# A runaway limit, for one access.
MAX_MESSAGES: Final = 120
WINDOW_SECONDS: Final = 3600.0
# The tool calls of one program in ``CALL_SECONDS``. It only stops a program that
# runs away: a person or a model makes far fewer.
MAX_CALLS: Final = 300
CALL_SECONDS: Final = 60.0
MAX_REPLIES: Final = 50
MAX_FILE: Final = 512 * 1024
MAX_ENTRIES: Final = 2000
MAX_PATH: Final = 4096
# Each file call starts git processes.
MAX_GIT: Final = 3
_STATES: Final = {
    "queued": "waiting",
    "leased": "working",
    "acked": "done",
    "expired": "failed",
    "failed": "failed",
}


class OutsideError(Exception):
    """A refused call. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# The proposals of an access (``Proposals.of_program``).
type ProposalsOf = Callable[[Access], Awaitable[list[dict[str, Any]]]]


class Submit(Protocol):
    async def __call__(
        self, request: InvocationRequest, *, invocation_id: str | None = None
    ) -> Any: ...


class Machine(Protocol):
    """The parts of ``MachineComponent`` that a message needs."""

    @property
    def repos(self) -> MachineRepos | None: ...

    async def chat_item(
        self, invocation_id: str, done: Callable[[], bool]
    ) -> str | None: ...


@dataclass(frozen=True, slots=True)
class _Item:
    agent_id: str
    state: str


class OutsideService:
    """The calls. ``secrets`` gives the values that no answer may hold."""

    def __init__(  # noqa: PLR0913 - keyword-only parts
        self,
        db: Database,
        accesses: Accesses,
        *,
        submit: Submit,
        cancel: Callable[[str], Awaitable[object]],
        machine: Machine,
        secrets: Callable[[], Sequence[str]],
        proposals: ProposalsOf | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._proposals = proposals
        self._db = db
        self._accesses = accesses
        self._submit = submit
        self._cancel = cancel
        self._machine = machine
        self._secrets = secrets
        self._clock = clock
        self._reader = AgentReader(db)
        self._sent: dict[str, deque[float]] = {}
        self._calls: dict[str, deque[float]] = {}
        self._git = asyncio.Semaphore(MAX_GIT)

    # ------------------------------------------------------------ the check

    def _check(self, access: Access, permission: str) -> Access:
        """The access as it is now, with ``permission``."""
        now = self._accesses.live(access.id)
        if now is None:
            raise OutsideError("access_ended", "the person ended this access")
        if permission not in now.permissions:
            msg = (
                f"this program has no permission '{permission}'. A person can give it "
                "in the settings of hagent, under Connected programs"
            )
            raise OutsideError("no_permission", msg)
        return now

    async def _agents(self, access: Access) -> list[Agent]:
        found = await self._reader.list_agents()
        return [a for a in found if a.id in access.agents]

    async def _agent(self, access: Access, permission: str, name: str) -> Agent:
        """The agent with this ID or name. Raise ``OutsideError``."""
        access = self._check(access, permission)
        agents = await self._agents(access)
        found = [a for a in agents if a.id == name] or [
            a for a in agents if a.definition.name.casefold() == name.casefold()
        ]
        if len(found) > 1:
            msg = "two agents have this name; use the ID"
            raise OutsideError("ambiguous", msg)
        if not found:
            msg = "this program can reach no agent with this name; see list_agents"
            raise OutsideError("agent_not_found", msg)
        # The person can change the access during the read.
        if found[0].id not in self._check(access, permission).agents:
            raise OutsideError("access_ended", "the person ended this access")
        return found[0]

    def clean(self, text: str) -> str:
        """The text without the secrets of the app and of each connected program."""
        return PROGRAM_SECRET.sub(REDACTED, clean(text, self._secrets()))

    # ------------------------------------------------------------ the agents

    async def list_agents(self, access: Access) -> list[dict[str, Any]]:
        """The agents of the access. ``access.origin`` is the origin of the request
        (``McpEndpoint``): the git addresses start with it."""
        origin = access.origin
        current = self._accesses.live(access.id)
        if current is None:
            raise OutsideError("access_ended", "the person ended this access")
        agents = await self._agents(current)
        repos = await self._db.run(
            lambda c: {a.id: [r.name for r in list_repos(c, a.id)] for a in agents}
        )
        return [
            {
                "id": a.id,
                "name": a.definition.name,
                "enabled": a.enabled,
                "repositories": repos[a.id],
                **(
                    {"git_urls": {n: git_url(origin, a.id, n) for n in repos[a.id]}}
                    if origin is not None and READ in current.permissions
                    else {}
                ),
            }
            for a in agents
        ]

    # ------------------------------------------------------------ proposals

    async def proposals_of(self, access: Access) -> list[dict[str, Any]]:
        """What this access proposed with git (``proposals.py``)."""
        now = self._check(access, PROPOSE)
        if self._proposals is None:
            raise OutsideError("not_ready", "the app is starting or stopping")
        found = await self._proposals(now)
        self._check(access, PROPOSE)
        return found

    # ------------------------------------------------------------ messages

    async def send(self, access: Access, agent_name: str, text: str) -> dict[str, Any]:
        """Send one message. Return its ID at once."""
        text = text.strip()
        if not text or len(text) > MAX_TEXT:
            msg = f"the text must have 1 to {MAX_TEXT} characters"
            raise OutsideError("bad_request", msg)
        agent = await self._agent(access, MESSAGE, agent_name)
        if not agent.enabled:
            raise OutsideError("agent_off", "the agent is turned off")
        if not has(agent.definition, Feature.INBOX):
            raise OutsideError("not_supported", "this agent takes no messages")
        self.count(access.id)
        # The live record: the names can be newer than the request.
        sender = self._check(access, MESSAGE)
        item = await self.deliver(sender, agent.id, text)
        return {"message_id": item, "agent_id": agent.id, "status": "waiting"}

    async def deliver(
        self,
        sender: Access,
        agent_id: str,
        text: str,
        permission: str = MESSAGE,
        invocation_id: str | None = None,
    ) -> str:
        """Put a message of ``sender`` into the inbox of the agent. Return the ID
        of the item. The caller checked the access. ``permission``: the
        message waits only as long as the access has it. ``invocation_id``: a new ID
        that the caller stored (``proposals.py``)."""
        handle = await self._submit(
            InvocationRequest(
                agent_id,
                OUTSIDE_SOURCE,
                text=text,
                # A queue for each access: one program cannot fill it for the others.
                conversation_id=sender.id,
                caller={
                    OUTSIDE_KEY: {
                        "access_id": sender.id,
                        "permission": permission,
                        "program": sender.program,
                        **person_fields(sender.person),
                    }
                },
            ),
            invocation_id=invocation_id,
        )
        # The access can end during the submit, before ``drop_waiting`` sees the row.
        if not self._allows(sender.id, agent_id, permission):
            await self._cancel(str(handle.invocation_id))
            raise OutsideError("access_ended", "the person ended this access")
        item = await self._machine.chat_item(str(handle.invocation_id), handle.done)
        if item is None:
            if handle.done():
                result = await handle.result()
                raise OutsideError(
                    result.error_code or "refused", result.error or "refused"
                )
            msg = "the agent has many messages that wait; try again later"
            raise OutsideError("busy", msg)
        return item

    def _allows(self, access_id: str, agent_id: str, permission: str) -> bool:
        access = self._accesses.live(access_id)
        return (
            access is not None
            and permission in access.permissions
            and agent_id in access.agents
        )

    async def drop_waiting(self) -> None:
        """Take back each message that no agent read yet and that its access does
        not allow any more: the access ended, or a person changed it."""
        for access_id in [i for i in self._sent if self._accesses.live(i) is None]:
            del self._sent[access_id]
        for access_id in [i for i in self._calls if self._accesses.live(i) is None]:
            del self._calls[access_id]
        for invocation_id, *needs in await self._db.run(_waiting):
            if not self._allows(*needs):
                await self._cancel(invocation_id)

    def count(self, access_id: str) -> None:
        """Count one message or one push. Raise ``OutsideError`` at the limit."""
        if not self._counted(self._sent, access_id, MAX_MESSAGES, WINDOW_SECONDS):
            msg = f"this program sent {MAX_MESSAGES} messages in one hour, the limit"
            raise OutsideError("rate_limited", msg)

    def count_call(self, access_id: str) -> None:
        """Count one tool call. Raise ``OutsideError`` at the limit. Each program
        has its own count, so one cannot stop another."""
        if not self._counted(self._calls, access_id, MAX_CALLS, CALL_SECONDS):
            msg = (
                f"this program made {MAX_CALLS} calls in {CALL_SECONDS:.0f} s, the"
                " limit; wait one minute"
            )
            raise OutsideError("rate_limited", msg)

    def _counted(
        self,
        counts: dict[str, deque[float]],
        access_id: str,
        most: int,
        seconds: float,
    ) -> bool:
        """Count one event, or return False when the window has ``most``."""
        now = self._clock()
        times = counts.setdefault(access_id, deque())
        while times and times[0] <= now - seconds:
            times.popleft()
        if len(times) >= most:
            return False
        times.append(now)
        return True

    async def replies(
        self, access: Access, message_id: str, wait: float = 0
    ) -> dict[str, Any]:
        """The state of a message of this access and the replies of the agent.
        With ``wait``: at most this many seconds for the end of the work."""
        end = self._clock() + min(max(wait, 0), MAX_WAIT)
        while True:
            self._check(access, MESSAGE)
            found = await self._db.run(lambda c: _message(c, access.id, message_id))
            # A message of another access and an agent that left the access: the
            # same answer as for no message.
            now = self._check(access, MESSAGE)
            if found is None or found.agent_id not in now.agents:
                msg = "this program sent no message with this ID"
                raise OutsideError("not_found", msg)
            status = _STATES.get(found.state, "waiting")
            if status in {"done", "failed"} or self._clock() >= end:
                break
            await asyncio.sleep(POLL_SECONDS)
        texts = await self._db.run(lambda c: _replies(c, found.agent_id, message_id))
        self._check(access, MESSAGE)
        return {
            "message_id": message_id,
            "agent_id": found.agent_id,
            "status": status,
            "replies": [{**r, "text": self.clean(r["text"])} for r in texts],
        }

    # ------------------------------------------------------------ files

    async def _repo(
        self, access: Access, agent_name: str, repository: str
    ) -> tuple[Agent, MachineRepos, str, str]:
        """The agent, the mirrors, the name of the repository and its commit."""
        agent = await self._agent(access, READ, agent_name)
        repos = self._machine.repos
        if repos is None:
            raise OutsideError("not_ready", "the app is starting or stopping")
        known = await self._db.run(lambda c: [r.name for r in list_repos(c, agent.id)])
        if repository not in known:
            msg = "the agent has no repository with this name; see list_agents"
            raise OutsideError("not_found", msg)
        try:
            commit = await repos.mirror.head(agent.id, repository)
        except MirrorError as err:
            raise _git_error(err) from None
        if commit is None:
            msg = "hagent has no copy of this repository yet; try again in a minute"
            raise OutsideError("not_ready", msg)
        return agent, repos, repository, commit

    async def files(
        self, access: Access, agent_name: str, repository: str, path: str = ""
    ) -> dict[str, Any]:
        """The entries of a folder of the last commit on ``main``."""
        async with self._git:
            return await self._files(access, agent_name, repository, path)

    async def _files(
        self, access: Access, agent_name: str, repository: str, path: str
    ) -> dict[str, Any]:
        path = _path(path)
        agent, repos, name, commit = await self._repo(access, agent_name, repository)
        try:
            if path:
                await self._entry(repos, agent.id, name, commit, path, "folder")
            found = await repos.mirror.entries(
                agent.id, name, commit, path, inside=True
            )
        except MirrorError as err:
            raise _git_error(err) from None
        self._check(access, READ)
        return {
            "repository": name,
            "commit": commit,
            "path": path,
            "entries": [
                {"path": self.clean(e.path), "type": e.kind, "size": e.size}
                for e in found[:MAX_ENTRIES]
            ],
            "more": len(found) > MAX_ENTRIES,
        }

    async def read(
        self, access: Access, agent_name: str, repository: str, path: str
    ) -> dict[str, Any]:
        """The text of a file of the last commit on ``main``."""
        async with self._git:
            return await self._read(access, agent_name, repository, path)

    async def _read(
        self, access: Access, agent_name: str, repository: str, path: str
    ) -> dict[str, Any]:
        path = _path(path)
        if not path:
            raise OutsideError("bad_request", "path must name a file")
        agent, repos, name, commit = await self._repo(access, agent_name, repository)
        try:
            entry = await self._entry(repos, agent.id, name, commit, path, "file")
            if entry.size is None or entry.size > MAX_FILE:
                msg = f"the file is larger than {MAX_FILE // 1024} KiB; use git"
                raise OutsideError("too_large", msg)
            data = await repos.mirror.blob(agent.id, name, entry.ident, MAX_FILE)
        except MirrorError as err:
            raise _git_error(err) from None
        self._check(access, READ)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = "\0"
        if "\0" in text:
            raise OutsideError("not_text", "the file is not a text; use git")
        return {
            "repository": name,
            "commit": commit,
            "path": path,
            "text": self.clean(text),
        }

    async def _entry(  # noqa: PLR0913, PLR0917 - the place of one entry
        self,
        repos: MachineRepos,
        agent_id: str,
        name: str,
        commit: str,
        path: str,
        kind: str,
    ) -> TreeEntry:
        found = await repos.mirror.entries(agent_id, name, commit, path, inside=False)
        entry = next((e for e in found if e.path == path), None)
        if entry is None or entry.kind != kind:
            raise OutsideError("not_found", f"the commit has no {kind} at this path")
        return entry


def git_url(origin: str, agent_id: str, repository: str) -> str:
    """The address of a repository for ``git clone`` (``git_http.py``)."""
    return f"{origin}/git/{agent_id}/{repository}.git"


def _waiting(conn: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    """The open invocations whose item no agent has: the ID, the access, the agent and
    the permission."""
    rows = conn.execute(
        "SELECT i.id, json_extract(i.request, '$.caller.outside.access_id'),"
        " i.agent_id, json_extract(i.request, '$.caller.outside.permission')"
        " FROM invocations i WHERE i.source = ?"
        " AND i.status IN ('queued', 'running') AND NOT EXISTS ("
        "SELECT 1 FROM machine_inbox m WHERE m.invocation_id = i.id"
        " AND m.state <> 'queued')",
        (OUTSIDE_SOURCE,),
    ).fetchall()
    return [(row[0], row[1], row[2], row[3]) for row in rows]


def _path(path: str) -> str:
    """A path from the root of the repository."""
    parts = [p for p in path.split("/") if p not in {"", "."}]
    if ".." in parts or "\0" in path or len(path) > MAX_PATH:
        raise OutsideError("bad_request", "path is not a path in the repository")
    return "/".join(parts)


def _git_error(err: MirrorError) -> OutsideError:
    _LOG.warning("a read of a repository for a connected program failed: %s", err.code)
    return OutsideError("read_failed", "hagent could not read the repository")


def _message(conn: sqlite3.Connection, access_id: str, message_id: str) -> _Item | None:
    """The message, when this access sent it."""
    number = message_id.removeprefix("inbox-")
    if not number.isdecimal() or not number.isascii() or len(number) > 18:  # noqa: PLR2004
        return None
    row = conn.execute(
        "SELECT agent_id, state, data FROM machine_inbox"
        " WHERE id = ? AND cause = 'outside'",
        (int(number),),
    ).fetchone()
    if row is None:
        return None
    sender = json.loads(row["data"]).get("outside") or {}
    if sender.get("access_id") != access_id:
        return None
    return _Item(row["agent_id"], row["state"])


def _replies(
    conn: sqlite3.Connection, agent_id: str, message_id: str
) -> list[dict[str, Any]]:
    """The final texts that answer the message. A message to one person stays
    private."""
    rows = conn.execute(
        "SELECT p.id, p.text, m.created_at FROM machine_messages m"
        " JOIN code_chat_posts p ON p.id = m.id"
        " WHERE m.agent_id = ? AND m.in_reply_to = ? AND m.kind = 'text'"
        " AND m.state = 'final' AND m.addressed_to IS NULL"
        " ORDER BY m.created_at, m.id LIMIT ?",
        (agent_id, message_id, MAX_REPLIES),
    ).fetchall()
    return [
        {"id": f"post-{r['id']}", "text": str(r["text"]), "created_at": r["created_at"]}
        for r in rows
    ]
