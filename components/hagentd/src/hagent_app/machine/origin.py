"""hagent as the git origin of a machine repository (TASK-299.1, design-machine
section 21.11).

The agent uses ``git fetch origin``, ``git merge origin/main`` and ``git push origin
main``. The app talks to the remote (GitHub) with its own token.

Terms:

- **Store**: the bare repository of the app for one machine repository
  (``MirrorPaths.mirror``). Its branches are what the agent sees as ``origin``.
- **Contact**: the remote whose branches the store shows. The **first contact** is the
  first fetch from a remote after a change of the remote or of the way.
- **Stage**: the hidden ref of a push that the app did not accept yet.
- **Mark**: a hidden ref for each branch that the agent pushed last. The agent can
  replace or delete a branch only while the branch is at its mark.
- **Branch of a program**: ``program/<program>/<branch>`` (``outside/branches.py``). It
  stays in the store, and no remote gets it. The agent can only delete it.
- **Told**: a hidden ref for ``main`` and each branch of a program: the commit that the
  agent knows (``origin_news.py``).

Rules:

- With a remote, the remote decides. A branch of the store moves only after a fetch from
  the remote, or after the remote took the push. So a stop of the app at any place loses
  nothing: the next fetch makes the store right.
- With no remote, the store decides.
- ``main`` moves only forward by a push, and no push deletes it.
- The app sends the commits of the store to a remote only at the first contact, and only
  when the remote then loses nothing. When the remote has another history, the app waits
  for the operator (``accept``) and sends nothing before. A branch that the remote
  refuses stays in the store, and the first contact waits.
- One operation uses one ``Revision`` of the remote, from the start of the request. Each
  change of a ref and each start of a push goes through ``RemotePusher.holding``, which
  compares it. So after a change of the operator, no result of the old remote moves the
  store, and none goes to the new remote.
- The agent gets fixed texts (``TEXTS``). The text of git goes to the operator, with no
  secret in it.
- The caller holds the lock of the repository for each method that is not ``upload``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import time
from collections import defaultdict
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Iterator
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import IO, Any, Final, Literal

from hagent_app.common.threads import run_to_end
from hagent_app.machine.mirror import (
    BASE_DELAY,
    ERROR_CHARS,
    MAIN,
    MAX_DELAY,
    MIB,
    Mirror,
    MirrorError,
    MirrorLimits,
    _size,
)
from hagent_app.repos.git import PUSH_REFUSED, PUSH_REJECTED, GitError
from hagent_app.repos.push import (
    KNOWN_HOSTS,
    SCRATCH_DIR,
    PushDeniedError,
    PushOptions,
    RemoteChangedError,
    RemotePusher,
    Revision,
)
from hagent_app.repos.remote import (
    PushSecret,
    RemoteUrlError,
    check_url,
    credential,
    redact,
)
from hagent_app.repos.store import (
    LOCAL,
    GitStore,
    ServeLimits,
    StoreGit,
    conflict,
    home_of,
    url_of,
)
from hagent_app.repos.wire import HEADS, ZERO, Push, name_problem

_LOG = logging.getLogger(__name__)

HIDDEN: Final = "refs/hagent/"
REMOTE: Final = HIDDEN + "remote/"
STAGE: Final = HIDDEN + "push/"
MARK: Final = HIDDEN + "agent/"
TOLD: Final = HIDDEN + "told/"
# The old commit of a branch that a remote with another history replaced.
REPLACED: Final = HIDDEN + "replaced/"
# ``main`` of another writer, below a push of the agent, that is no news yet.
OTHERS: Final = HIDDEN + "others/main"
# The branches of the connected programs (TASK-299.2). A remote cannot have them.
PROGRAMS: Final = "program"
# The last release of its template that the app offered to the agent, by branch
# (``releases.py``). The name of a branch alone never makes it an offer.
OFFERED: Final = HIDDEN + "offered/"
# What the agent sees with the way ``copy``, and an offer.
SHOWN_OF_COPY: Final = (MAIN, HEADS + PROGRAMS)
ONLY_DELETES: Final = (
    "hagent copies main of this repository from the machine; here you can only delete "
    "a branch of a program or of the template"
)
STATE_FILE: Final = "origin.json"
WORK_DIR: Final = ".work"
# A fetch is good for this time: one git command makes more than one request.
FRESH_SECONDS: Final = 5.0
# A push can need minutes for its upload. Then the app asks the remote again.
PUSH_FRESH_SECONDS: Final = 60.0
# The time between two fetches that nobody asked for.
IDLE_SECONDS: Final = 300.0
FETCH_SECONDS: Final = 120.0
FIRST_SECONDS: Final = 600.0
MAX_BRANCHES: Final = 2000
# More packs than this: the app makes one pack of them.
MAX_PACKS: Final = 50
TIDY_SECONDS: Final = 3600.0
# The open git transfers of all machines. One machine has at most ``MAX_OF_CLIENT``.
MAX_TRANSFERS: Final = 8

LIMITS: Final = ServeLimits(
    body_bytes=1024 * MIB,
    bodies_bytes=2048 * MIB,
    access_bodies_bytes=1024 * MIB,
    objects=2_000_000,
    push_seconds=600.0,
    store_bytes=2048 * MIB,
    agent_bytes=8192 * MIB,
)

# What the agent reads for each code. No text of git and no address of the remote.
TEXTS: Final = {
    "remote_unreachable": "hagent cannot reach the remote; nothing changed",
    "remote_denied": "the remote refuses the access of hagent; the operator must check "
    "the GitHub connection",
    "remote_moved": "the remote has a new address; the operator must change it",
    "remote_bad": "the remote sent data that git refuses",
    "too_large": "the remote is above a limit of hagent",
    "other_history": "the remote has another history than hagent; the operator must "
    "confirm it first",
    "remote_changed": "the operator changed the remote during this command; run it "
    "again",
    "push_off": "the operator turned the push to the remote off",
    "public_remote": "the remote is public, and the operator did not allow this",
    "public_check_failed": "hagent cannot tell if the remote is public, so it does not "
    "push",
    "no_push_secret": "hagent has no GitHub connection for a push",
    "push_secret_failed": "GitHub gave hagent no access to the remote",
    PUSH_REFUSED: "the remote refused the push of hagent; the operator can see the "
    "reason",
    "git_failed": "git failed in hagent; try again later",
}
UNKNOWN: Final = (
    "hagent lost the connection to the remote, so the result is not known; run "
    "git fetch origin"
)
TOOK_OLD: Final = (
    "the old remote took the push, and then the operator changed the remote; run git "
    "fetch origin"
)
FETCH_FIRST: Final = "fetch first"
NOT_FORWARD: Final = "non-fast-forward"
# What git says when the remote refuses the credential, or has no such repository.
_DENIED = (
    "could not read username",
    "authentication failed",
    "terminal prompts disabled",
    "returned error: 401",
    "returned error: 403",
    "returned error: 404",
    "' not found",
)
_MOVED = tuple(f"returned error: {code}" for code in (301, 302, 303, 307, 308))
# The answers of the operator that stop a push. The others can go away by themselves.
_CLOSED: Final = frozenset({"push_off", "public_remote", "no_push_secret"})
# The app sent nothing.
_NOT_SENT: Final = _CLOSED | {
    "public_check_failed",
    "push_secret_failed",
    "remote_changed",
}
# The remote answered that it did not take the push.
_REFUSED: Final = frozenset({PUSH_REJECTED, PUSH_REFUSED})
_BAD = ("fsck", "index-pack", "bad object", "did not send all necessary objects")

type Way = Literal["copy", "origin"]
type History = Literal["same", "send", "other"]


class OriginError(Exception):
    """The app cannot serve the origin now. ``message`` is for the agent, and
    ``detail`` for the operator."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.message = TEXTS.get(code, TEXTS["git_failed"])
        self.detail = f"{code}: {detail or self.message}"
        super().__init__(self.detail)

    @staticmethod
    def of(detail: str) -> str:
        """The text for the agent of a stored ``detail``."""
        code = detail.partition(":")[0]
        return f"{code}: {TEXTS[code]}" if code in TEXTS else TEXTS["git_failed"]


@dataclass(frozen=True, slots=True)
class OriginState:
    """The state of one origin (``STATE_FILE``).

    - ``contact``: the remote of the last first contact: the marks are for it. Empty: no
      remote. ``None``: no contact yet, or one that did not end.
    - ``sent``: the commits that the app started to send to the remote ``sent_to``, by
      branch. After a stop or a cut connection, only this shows whose they are: another
      writer can have the same branch at the same commit.
    - ``fetched_at``: the last fetch that worked. ``branches``: the branches of it, and
      ``skipped``: the ones that the app does not show.
    - ``other``: ``main`` of a remote with another history, and ``other_store``:
      ``main`` of the store at this time. The app waits for the operator. ``accepted``
      holds the answer: this ``main`` of the remote at ``accepted_url`` replaces
      ``accepted_for``, ``main`` of the store.
    - ``replaced``: ``main`` of the store before the remote replaced it, at
      ``replaced_at``.
    - ``no_main``: the remote lost its ``main``. The store keeps the last one, and git
      then has no place for a branch ``main/...``: ``beside_main`` counts these.
    - ``push_error``: why the remote did not take the last push of the agent, at
      ``push_error_at``.
    - ``error``, ``failures`` and ``retry_at``: of the fetch, as in ``MirrorState``.
    """

    contact: str | None = None
    sent: dict[str, str] | None = None
    sent_to: str | None = None
    fetched_at: str | None = None
    branches: int = 0
    skipped: int = 0
    other: str | None = None
    other_store: str | None = None
    accepted: str | None = None
    accepted_for: str | None = None
    accepted_url: str | None = None
    replaced: str | None = None
    replaced_at: str | None = None
    no_main: bool = False
    beside_main: int = 0
    push_error: str | None = None
    push_error_at: str | None = None
    error: str | None = None
    failures: int = 0
    retry_at: str | None = None

    def but(self, **changes: Any) -> OriginState:
        return replace(self, **changes)

    def sending(self, url: str) -> dict[str, str]:
        """``sent``, when it went to ``url``."""
        return (self.sent or {}) if self.sent_to == url else {}


def load_state(folder: Path) -> OriginState:
    """The stored state, or the empty state for a missing or bad file."""
    try:
        data = json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))
        names = {f.name for f in fields(OriginState)}
        return OriginState(**{k: v for k, v in data.items() if k in names})
    except OSError, ValueError, TypeError, AttributeError:
        return OriginState()


def store_state(folder: Path, state: OriginState) -> None:
    """Write the state in one step."""
    temp = folder / f".{STATE_FILE}.{os.getpid()}"
    temp.write_text(json.dumps(asdict(state), sort_keys=True), encoding="utf-8")
    temp.replace(folder / STATE_FILE)


def rule(push: Push) -> str | None:
    """Why no agent can make this change, whatever the store holds."""
    problem = name_problem(push.branch)
    if problem is not None:
        return problem
    if push.branch == "main":
        return "hagent never deletes main" if push.new == ZERO else None
    if push.branch.lower() in {"main", "head"}:
        return f"hagent takes no branch with the name {push.branch}"
    if of_program(push.branch) and push.new != ZERO:
        return f"the names below {PROGRAMS}/ are for the connected programs"
    return None


def of_program(branch: str) -> bool:
    return branch == PROGRAMS or branch.startswith(PROGRAMS + "/")


def clash(one: str, other: str) -> bool:
    """git cannot keep both branches."""
    return one == other or one.startswith(other + "/") or other.startswith(one + "/")


def _taken(sent: dict[str, str], refs: Refs) -> dict[str, str]:
    """The part of ``sent`` that the remote has."""
    return {b: c for b, c in sent.items() if refs.remote.get(b) == c}


def _below(refs: dict[str, str], prefix: str) -> dict[str, str]:
    return {r.removeprefix(prefix): c for r, c in refs.items() if r.startswith(prefix)}


@dataclass(frozen=True, slots=True)
class Refs:
    """The refs of a store by branch."""

    heads: dict[str, str]
    remote: dict[str, str]
    marks: dict[str, str]
    stages: dict[str, str]
    told: dict[str, str]
    replaced: str | None
    others: str | None
    offered: dict[str, str]

    @property
    def offers(self) -> dict[str, str]:
        """The open offers: the app made this branch with this commit."""
        return {b: c for b, c in self.offered.items() if self.heads.get(b) == c}

    def apart(self, branch: str) -> bool:
        """The app keeps this branch away from the remote: it is of a program, or an
        open offer needs its name."""
        return of_program(branch) or any(clash(branch, b) for b in self.offers)


class Origins:
    """The origins of all machine repositories. A **key** is ``<agent ID>/<name>``."""

    def __init__(  # noqa: PLR0913 - keyword-only parts
        self,
        mirror: Mirror,
        *,
        secret: Callable[[str], Awaitable[PushSecret | None]],
        pusher: RemotePusher,
        changing: Callable[[str], bool],
        options: PushOptions | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        limits: ServeLimits = LIMITS,
    ) -> None:
        self._mirror = mirror
        self._secret = secret
        self._pusher = pusher
        # A change of the remote waits for the ref lock.
        self._changing = changing
        self._options = options or PushOptions()
        self._clock = clock
        self.limits = limits
        self.store = GitStore(limits, self.work_path, (HIDDEN,), into_hidden=True)
        # The time, the remote and the fault of the last fetch of each key.
        self._last: dict[str, tuple[float, Revision, OriginError | None]] = {}
        # The time of the last repack of each key.
        self._tidied: dict[str, float] = {}
        # One push of an agent uses the processor at a time.
        self._pushes: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # The time of the first change of a branch that ``origin_news.py`` did not see.
        self.changed: dict[str, float] = {}

    @property
    def work_path(self) -> Path:
        return self._mirror.root / WORK_DIR

    def work(self) -> Path:
        """The folder for the bodies of the open requests."""
        self.work_path.mkdir(parents=True, exist_ok=True)
        return self.work_path

    def folder(self, key: str) -> Path:
        return self._mirror.root / key

    def repo(self, key: str) -> Path:
        agent_id, _, name = key.partition("/")
        return self._mirror.paths(agent_id, name).mirror

    def state(self, key: str) -> OriginState:
        return load_state(self.folder(key))

    async def _save(self, key: str, state: OriginState) -> None:
        await asyncio.to_thread(store_state, self.folder(key), state)

    def forget(self, key: str) -> None:
        self._last.pop(key, None)
        self._tidied.pop(key, None)
        self.changed.pop(key, None)

    async def leave(self, key: str) -> None:
        """The way is ``copy`` now. The next change to ``origin`` is a first contact.
        The answer of the operator stays: the page asks before the change."""
        self._last.pop(key, None)
        state = await asyncio.to_thread(self.state, key)
        new = OriginState(
            accepted=state.accepted,
            accepted_for=state.accepted_for,
            accepted_url=state.accepted_url,
        )
        if state != new:
            await self._save(key, new)

    # ------------------------------------------------------------ the store

    async def _open(self, key: str) -> Path:
        """The store, with nothing that a killed git left."""
        repo = self.repo(key)
        await asyncio.to_thread(home_of(repo).mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(self.work)
        await self.store.init(repo)
        await self.store.unlock(repo)
        return repo

    async def refs(self, repo: Path) -> Refs:
        refs = await self.store.refs(repo, "refs/")
        return Refs(
            _below(refs, HEADS),
            _below(refs, REMOTE),
            _below(refs, MARK),
            _below(refs, STAGE),
            _below(refs, TOLD),
            refs.get(REPLACED + "main"),
            refs.get(OTHERS),
            _below(refs, OFFERED),
        )

    def _same(self, key: str, revision: Revision) -> None:
        """Raise ``OriginError`` when the operator changed the remote."""
        if self._pusher.revision(key) != revision:
            raise OriginError("remote_changed")

    async def move(
        self, key: str, revision: Revision, moves: list[tuple[str, str, str]]
    ) -> None:
        """Move the refs, and keep ``main`` for its readers. Raise ``OriginError`` when
        the operator changed the remote: then no ref moved."""
        moves = [m for m in moves if m[1] != m[2]]
        if not moves:
            return
        guard = partial(self._pusher.holding, key, revision)
        try:
            await self.store.move(self.repo(key), moves, guard)
        except RemoteChangedError:
            raise OriginError("remote_changed") from None
        if any(ref.startswith(HEADS) for ref, _old, _new in moves):
            self.changed.setdefault(key, time.monotonic())
        main = next((new for ref, _old, new in moves if ref == MAIN), None)
        if main is not None:
            await self._main_is(key, main)

    async def _main_is(self, key: str, main: str) -> None:
        """Keep ``main`` in the state of the mirror, for its readers."""
        agent_id, _, name = key.partition("/")
        now = self._clock().isoformat()

        def save() -> None:
            state = self._mirror.state(agent_id, name)
            if state.commit == main and state.error is None and not state.diverged:
                return
            self._mirror.save(
                agent_id,
                name,
                state.but(
                    commit=main,
                    mirrored_at=now,
                    diverged=False,
                    error=None,
                    failures=0,
                    retry_at=None,
                ),
            )

        await run_to_end(save)

    # ------------------------------------------------------------ fetch

    async def refresh(
        self,
        key: str,
        revision: Revision,
        max_age: float = FRESH_SECONDS,
        *,
        again: bool = False,
    ) -> None:
        """Make the store equal to the remote, unless a fetch of the last ``max_age``
        seconds did it. ``again``: the operator asks, so the app does not trust the last
        fetch, and sends ``main`` to a remote that lost it. ``revision``: the one of the
        start of the operation. Raise ``OriginError``."""
        self._same(key, revision)
        last = self._last.get(key)
        if last is not None and last[1] == revision and not again:
            at, _revision, fault = last
            age = max_age if fault is None else min(max_age, FRESH_SECONDS)
            if time.monotonic() - at < age:
                if fault is not None:
                    raise fault
                return
        self._last.pop(key, None)
        state = await asyncio.to_thread(self.state, key)
        try:
            state = await self._refresh(key, revision, state, again=again)
        except MirrorError as err:
            fault = OriginError(err.code, err.message)
        except OriginError as err:
            if err.code == "remote_changed":
                # No fault of the remote: the next command starts again.
                raise
            fault = err
        else:
            await self._save(key, state.but(error=None, failures=0, retry_at=None))
            self._last[key] = (time.monotonic(), revision, None)
            return
        self._same(key, revision)
        self._last[key] = (time.monotonic(), revision, fault)
        await self._failed(key, fault)
        raise fault

    async def _failed(self, key: str, fault: OriginError) -> None:
        # ``_refresh`` can have saved a newer state.
        state = await asyncio.to_thread(self.state, key)
        failures = state.failures + 1
        delay = min(BASE_DELAY * 2 ** (failures - 1), MAX_DELAY)
        retry = self._clock() + timedelta(seconds=delay)
        _LOG.warning("origin %s: the fetch failed: %s", key, fault.code)
        await self._save(
            key,
            state.but(
                error=fault.detail[:ERROR_CHARS],
                failures=failures,
                retry_at=retry.isoformat(),
            ),
        )

    async def idle_refresh(self, key: str, revision: Revision) -> None:
        """A fetch that nobody waits for, when it is time for one. Raise
        ``OriginError`` only when the operator changed the remote."""
        state = await asyncio.to_thread(self.state, key)
        last = self._last.get(key)
        # A new remote does not wait for the retry of the old one.
        if state.retry_at is not None and (last is None or last[1] == revision):
            if self._clock() < datetime.fromisoformat(state.retry_at):
                return
            self._last.pop(key, None)
        try:
            await self.refresh(key, revision, IDLE_SECONDS)
        except OriginError as err:
            if err.code == "remote_changed":
                raise
        else:
            await self._tidy(key)

    async def _refresh(
        self, key: str, revision: Revision, state: OriginState, *, again: bool
    ) -> OriginState:
        repo, config = await self._open(key), revision.config
        if config is None:
            refs = await self.refs(repo)
            moves = [(STAGE + b, c, ZERO) for b, c in refs.stages.items()]
            if state.contact is None and "main" in refs.heads:
                moves.append(_told(refs, refs.heads["main"]))
            await self.move(key, revision, moves)
            if "main" in refs.heads:
                await self._main_is(key, refs.heads["main"])
            return state.but(
                contact="",
                sent=None,
                sent_to=None,
                other=None,
                other_store=None,
                no_main=False,
                beside_main=0,
                branches=len(refs.heads),
                skipped=0,
            )
        await self._fetch(
            key,
            revision,
            FETCH_SECONDS if state.contact == config.url else FIRST_SECONDS,
        )
        refs = await self.refs(repo)
        first = state.contact != config.url
        if first:
            state, refs = await self._first(key, revision, state, refs)
            # The marks are for another remote. The store can move before the end of
            # this contact. So a change back is a first contact too.
            await self._save(key, state.but(contact=None))
            own = [state.sending(config.url)]
        else:
            own = [refs.marks, state.sending(config.url)]
            if (
                again
                and "main" in refs.heads
                and "main" not in refs.remote
                and not _beside_main(refs.remote)
            ):
                main = refs.heads["main"]
                fault = await self._send(key, revision, [f"{main}:{MAIN}"])
                if fault is not None:
                    raise fault
                refs = replace(refs, remote=refs.remote | {"main": main})
        state = await self._show(key, revision, state, refs, own, first=first)
        return state.but(
            contact=config.url,
            sent=None,
            sent_to=None,
            other=None,
            other_store=None,
            accepted=None,
            accepted_for=None,
            accepted_url=None,
        )

    async def _tidy(self, key: str) -> None:
        """Make one pack of many. A fault waits for the next hour."""
        repo = self.repo(key)
        packs = await asyncio.to_thread(
            lambda: sum(1 for _ in (repo / "objects" / "pack").glob("*.pack"))
        )
        now = time.monotonic()
        if packs <= MAX_PACKS or now - self._tidied.get(key, -TIDY_SECONDS) < (
            TIDY_SECONDS
        ):
            return
        self._tidied[key] = now
        try:
            await self.store.pack(repo)
        except MirrorError as err:
            _LOG.warning("origin %s: the repack failed (%s)", key, err.code)

    async def _fetch(self, key: str, revision: Revision, seconds: float) -> None:
        """Copy each branch of the remote into ``REMOTE``. Raise ``OriginError``."""
        repo, url = self.repo(key), revision.url
        try:
            check_url(url, local="file" in self._options.protocols)
        except RemoteUrlError as err:
            raise OriginError("remote_denied", str(err)) from None
        secret, denied = None, None
        try:
            secret = await self._secret(key)
        except Exception as err:
            # A public repository needs none.
            denied = getattr(err, "message", None) or type(err).__name__
        others = await asyncio.to_thread(
            lambda: _size(repo.parent.parent) - _size(repo)
        )
        room = min(self.limits.store_bytes, max(self.limits.agent_bytes - others, 0))
        git = StoreGit(
            MirrorLimits(
                git_seconds=seconds,
                total_bytes=room,
                git_memory=self.limits.git.git_memory,
            )
        )
        try:
            with self._credential(repo, secret) as env:
                # The secret is for the remote of now.
                self._same(key, revision)
                moves = await self.store.fetch(
                    git,
                    repo,
                    url,
                    f"+{HEADS}*:{REMOTE}*",
                    env=env,
                    options=(
                        *(
                            f"protocol.{name}.allow=always"
                            for name in self._options.protocols
                        ),
                        *self._options.config,
                    ),
                )
        except MirrorError as err:
            text = redact(err.message, secret)
            code = _code(err.code, text)
            if denied is not None and code == "remote_denied":
                text = f"GitHub gave no access: {denied}"
            raise OriginError(code, text) from None
        finally:
            await self.store.unlock(repo)
        # All deletes come first: a remote can lose ``a`` and get ``a/b``.
        await self.move(key, revision, moves)

    @contextlib.contextmanager
    def _credential(
        self, repo: Path, secret: PushSecret | None
    ) -> Iterator[dict[str, str]]:
        scratch = self._mirror.root / SCRATCH_DIR
        with credential(secret, scratch, repo / KNOWN_HOSTS) as cred:
            yield cred.env

    async def _first(
        self, key: str, revision: Revision, state: OriginState, refs: Refs
    ) -> tuple[OriginState, Refs]:
        """The first contact with a remote: send what it lacks, or wait for the
        operator when it has another history. The question about ``main`` comes first:
        the remote gets no branch before its answer. A refused branch stays in the
        store: the fault ends the contact, and the next one starts with a new fetch.
        ``sent`` of the state has the branches that the remote got from the app."""
        repo, url = self.repo(key), revision.url
        ours, theirs = refs.heads.get("main"), refs.remote.get("main")
        history = await self._history(repo, ours, theirs)
        # git takes no ``main`` beside a branch ``main/...`` of the remote. The store
        # keeps its ``main``, as for a remote that lost it.
        apart = theirs is None and bool(_beside_main(refs.remote))
        if history == "send" and ours is not None and not apart:
            fault = await self._send(key, revision, [f"{ours}:{MAIN}"])
            if fault is None:
                refs = replace(refs, remote=refs.remote | {"main": ours})
            elif theirs is not None and fault.code in _CLOSED:
                # The app may not send the commits, so the remote would replace them.
                history = "other"
            elif fault.code != "push_off":
                self._same(key, revision)
                await self._save(key, state.but(other=None, other_store=None))
                raise fault
        if history == "other" and (
            state.accepted_url,
            state.accepted,
            state.accepted_for,
        ) != (url, theirs, ours):
            self._same(key, revision)
            await self._save(key, state.but(other=theirs, other_store=ours))
            raise OriginError("other_history")
        send = {
            b: c
            for b, c in refs.marks.items()
            if b != "main" and refs.heads.get(b) == c and b not in refs.remote
        }
        # The branches of a contact that did not end.
        took = _taken(state.sending(url), refs)
        if send:
            await self._save(key, state.but(sent=took | send, sent_to=url))
            specs = [f"{c}:{HEADS}{b}" for b, c in send.items()]
            fault = await self._send(key, revision, specs)
            if fault is None:
                refs = replace(refs, remote=refs.remote | send)
                took |= send
            elif fault.code != "push_off":
                if fault.code in _REFUSED:
                    # It can have some of them.
                    with contextlib.suppress(OriginError):
                        await self._fetch(key, revision, FETCH_SECONDS)
                    took |= _taken(send, await self.refs(repo))
                elif fault.code not in _NOT_SENT:
                    took |= send
                state = state.but(sent=took, sent_to=url)
                await self._save(key, state.but(other=None, other_store=None))
                self._same(key, revision)
                raise fault
        return state.but(sent=took, sent_to=url), refs

    async def _history(
        self, repo: Path, ours: str | None, theirs: str | None
    ) -> History:
        """Compare ``main`` of the store and of the remote. ``same``: the remote has
        each commit of the store. ``send``: the app can send the rest."""
        if ours is None or ours == theirs:
            return "same"
        if theirs is None or await self.store.reached(repo, theirs, ours):
            return "send"
        return "same" if await self.store.reached(repo, ours, theirs) else "other"

    async def _show(  # noqa: PLR0913 - one look at the remote
        self,
        key: str,
        revision: Revision,
        state: OriginState,
        refs: Refs,
        own: list[dict[str, str]],
        *,
        first: bool,
    ) -> OriginState:
        """Move the branches of the store to the ones of the remote. ``own``: the
        commits that this remote has from the agent, by branch. ``main`` of the
        ``first`` contact and of the agent itself is no news for the agent."""
        now = self._clock().isoformat()
        repo = self.repo(key)
        wanted = {b: c for b, c in refs.remote.items() if not refs.apart(b)}
        if len(wanted) > MAX_BRANCHES:
            raise OriginError("too_large", f"more than {MAX_BRANCHES} branches")
        ours = {b: c for b, c in refs.heads.items() if not refs.apart(b)}
        old, new = ours.get("main"), wanted.get("main")
        moves: list[tuple[str, str, str]] = []
        beside: list[str] = []
        if old is not None and new is None:
            # The readers of the store keep the last ``main``.
            wanted["main"] = old
            beside = _beside_main(wanted)
            for branch in beside:
                del wanted[branch]
            if len(beside) > state.beside_main:
                _LOG.warning(
                    "origin %s: the remote has no main; the app keeps the last one and "
                    "hides %d branches below main/",
                    key,
                    len(beside),
                )
        elif (
            old is not None
            and new is not None
            and old != new
            and not await self.store.reached(repo, old, new)
        ):
            moves.append((REPLACED + "main", refs.replaced or ZERO, old))
            refs = replace(refs, replaced=old)
            _LOG.warning(
                "origin %s: the remote has a new history of main; it was %s",
                key,
                old[:12],
            )
        moves += [
            (HEADS + b, ours.get(b, ZERO), wanted.get(b, ZERO))
            for b in ours.keys() | wanted.keys()
        ]
        # A stage gives no mark: the remote perhaps never got its commit.
        marks = {
            b: c for b, c in refs.remote.items() if any(o.get(b) == c for o in own)
        }
        moves += [
            (MARK + b, refs.marks.get(b, ZERO), marks.get(b, ZERO))
            for b in refs.marks.keys() | marks.keys()
        ]
        moves += [(STAGE + b, c, ZERO) for b, c in refs.stages.items()]
        if new is not None:
            if first:
                moves.append(_told(refs, new))
            elif marks.get("main") == new:
                moves += _own_main(refs, new)
            elif old is not None and "main" not in refs.told:
                # The first fetch after an update: the agent knows the last ``main``.
                moves.append(_told(refs, old))
        await self.move(key, revision, moves)
        if "main" in wanted:
            # Also after a stop between the move and the state.
            await self._main_is(key, wanted["main"])
        if refs.replaced != state.replaced:
            # From the ref, so also after a stop between the move and the state.
            state = state.but(replaced=refs.replaced, replaced_at=now)
        return state.but(
            no_main=old is not None and new is None,
            beside_main=len(beside),
            fetched_at=now,
            branches=len(wanted),
            skipped=len(refs.remote) - sum(b in refs.remote for b in wanted),
        )

    # ------------------------------------------------------------ the operator

    async def compare(self, key: str, revision: Revision) -> dict[str, Any]:
        """What a change to ``origin`` does to ``main``. It moves no branch. Raise
        ``OriginError``."""
        self._same(key, revision)
        repo = await self._open(key)
        if revision.config is None:
            return {"history": "same", "url": None, "store": None, "remote": None}
        try:
            await self._fetch(key, revision, FIRST_SECONDS)
            refs = await self.refs(repo)
            ours, theirs = refs.heads.get("main"), refs.remote.get("main")
            history = await self._history(repo, ours, theirs)
        except MirrorError as err:
            raise OriginError(err.code, err.message) from None
        if history == "send" and theirs is not None:
            try:
                await self._pusher.permit(key, revision)
            except PushDeniedError as err:
                code, _, text = str(err).partition(": ")
                if code not in _CLOSED:
                    raise OriginError(code, text) from None
                history = "other"
        self._same(key, revision)
        return {
            "history": history,
            "url": revision.url,
            "store": ours,
            "remote": theirs,
        }

    async def accept(
        self, key: str, revision: Revision, url: str, commit: str, store: str
    ) -> bool:
        """The operator agrees that ``commit``, ``main`` of the remote at ``url``,
        replaces ``store``, ``main`` of the app. False: one of the three is another one
        now. Raise ``OriginError``."""
        repo = self.repo(key)
        if revision.config is None or revision.url != url:
            return False
        self._same(key, revision)
        try:
            await self._open(key)
            await self._fetch(key, revision, FETCH_SECONDS)
            refs = await self.refs(repo)
        except MirrorError as err:
            raise OriginError(err.code, err.message) from None
        self._same(key, revision)
        ours, theirs = refs.heads.get("main"), refs.remote.get("main")
        state = await asyncio.to_thread(self.state, key)
        if (theirs, ours) != (commit, store):
            self._last.pop(key, None)
            if state.other is not None and theirs is not None:
                # The page asks again with these.
                await self._save(key, state.but(other=theirs, other_store=ours))
            return False
        await self._save(
            key,
            state.but(
                accepted=commit, accepted_for=store, accepted_url=url, retry_at=None
            ),
        )
        self._last.pop(key, None)
        return True

    # ------------------------------------------------------------ the agent

    async def prepare(self) -> None:
        """At start: delete the rest of removed stores."""
        if self.work_path.is_dir():
            for path in await asyncio.to_thread(
                lambda: [*self.work_path.glob("*.old")]
            ):
                await run_to_end(shutil.rmtree, path, ignore_errors=True)

    async def ready(self, key: str, revision: Revision) -> None:
        """The store shows the remote of now. A client can start with the second
        request of a fetch."""
        await self.refresh(key, revision, IDLE_SECONDS)

    # With the way ``copy``, the store can have more branches from an earlier time.

    async def advertise(self, key: str, way: Way) -> bytes:
        """The refs for ``git push``."""
        return await self.store.advertise(self.repo(key), await self._shown(key, way))

    async def upload(
        self, key: str, way: Way, *args: str, stdin: Any = None
    ) -> AsyncGenerator[bytes]:
        only = await self._shown(key, way)
        out = self.store.upload(self.repo(key), *args, stdin=stdin, only=only)
        async with contextlib.aclosing(out):
            async for chunk in out:
                yield chunk

    async def _shown(self, key: str, way: Way) -> tuple[str, ...] | None:
        if way != "copy":
            return None
        refs = await self.refs(self.repo(key))
        return (*SHOWN_OF_COPY, *(HEADS + b for b in refs.offers))

    # ------------------------------------------------------------ the programs

    async def offered(self, key: str, branch: str) -> bool:
        """The branch is an open offer of the app."""
        return branch in (await self.refs(self.repo(key))).offers

    async def delete_of_program(
        self, key: str, revision: Revision, push: Push
    ) -> str | None:
        """The agent or the program deletes a branch of the program, or the agent an
        offer. No remote has it, so the app asks none. Return why not."""
        try:
            refs = await self.refs(self.repo(key))
            now, told = refs.heads.get(push.branch), refs.told.get(push.branch, ZERO)
            if now is None:
                return "hagent has no such branch"
            if now != push.old:
                return FETCH_FIRST
            # A new branch with this name is news again.
            moves = [(push.ref, now, ZERO), (TOLD + push.branch, told, ZERO)]
            await self.move(key, revision, moves)
        except MirrorError as err:
            _LOG.warning("origin %s: git failed (%s)", key, err.code)
            return TEXTS["git_failed"]
        except OriginError as err:
            return err.message
        return None

    async def take_of_program(  # noqa: PLR0913, PLR0917 - one branch
        self,
        key: str,
        revision: Revision,
        source: Path,
        ref: str,
        branch: str,
        old: str,
    ) -> bool:
        """Copy ``ref`` of the repository ``source`` of the app to ``branch``, a branch
        of a program that is at ``old`` now. False: it is not. Raise ``MirrorError`` or
        ``OriginError``."""
        repo = self.repo(key)
        await self.store.unlock(repo)
        target = HEADS + branch
        moves = await self.store.fetch(
            StoreGit(self.limits.git),
            repo,
            url_of(source),
            f"+{ref}:{target}",
            options=LOCAL,
        )
        if [m[:2] for m in moves] != [(target, old)]:
            return False
        await self.move(key, revision, moves)
        return True

    async def room_of_programs(self, key: str, more: int) -> bool:
        """The programs can fill half of a store and half of the space of an agent. So
        they never stop the agent."""
        repo = self.repo(key)
        for again in (True, False):
            size = await asyncio.to_thread(_size, repo)
            if size + more <= self.limits.store_bytes // 2 and await self._half_free(
                repo, more
            ):
                return True
            if again:
                # Without the commits that no branch has any more.
                await self.store.pack(repo)
        return False

    async def room_of_view(self, key: str) -> bool:
        """A new view of a program can be as large as the store."""
        repo = self.repo(key)
        return await self._half_free(repo, await asyncio.to_thread(_size, repo))

    async def _half_free(self, repo: Path, more: int) -> bool:
        total = await asyncio.to_thread(_size, repo.parent.parent)
        return total + more <= self.limits.agent_bytes // 2

    async def push(  # noqa: PLR0911, PLR0913 - a return for each answer
        self,
        key: str,
        revision: Revision,
        push: Push,
        body: IO[bytes],
        size: int,
        *,
        place: Callable[[], AbstractAsyncContextManager[None]],
        gone: Callable[[], bool],
    ) -> str | None:
        """One push. ``body`` starts with the command list of ``wire.staged``. Return
        why not, or ``None``. ``revision``: the one of the start of the request. A
        cancel or a change of the remote leaves the stage: the next fetch deletes it,
        and ``sent`` of the state says if the commit of the remote is of this push."""
        try:
            await self.refresh(key, revision, PUSH_FRESH_SECONDS)
            repo = self.repo(key)
            refs = await self.refs(repo)
            old = refs.heads.get(push.branch, ZERO)
            if old != push.old:
                return FETCH_FIRST
            if old == push.new:
                # No change, so also no mark: the commit can be of another writer.
                return None if old != ZERO else "hagent has no such branch"
            other = conflict(push.branch, {HEADS + b: c for b, c in refs.heads.items()})
            if other is not None and push.new != ZERO:
                return f"the branch {other} exists, so git takes no {push.branch}"
            if push.new == ZERO:
                if refs.marks.get(push.branch) != old:
                    return (
                        "another writer changed it; hagent deletes only your branches"
                    )
            else:
                refused = await self._take(key, revision, push, body, size, place, gone)
                if refused is not None:
                    await self._drop(key, revision, push.branch)
                    return refused
                forward = old == ZERO or await self.store.reached(repo, old, push.new)
                if not forward and (
                    push.branch == "main" or refs.marks.get(push.branch) != old
                ):
                    await self._drop(key, revision, push.branch)
                    return NOT_FORWARD
            return await self._publish(key, revision, push, refs)
        except MirrorError as err:
            _LOG.warning("origin %s: git failed (%s)", key, err.code)
            self._last.pop(key, None)
            return TEXTS["git_failed"]
        except OriginError as err:
            if err.code == "remote_changed":
                self._last.pop(key, None)
            return err.message
        except BaseException:
            self._last.pop(key, None)
            raise

    async def _drop(self, key: str, revision: Revision, branch: str) -> None:
        """Delete the stage of a branch. After a change of the remote, the next fetch
        does it."""
        refs = await self.store.refs(self.repo(key), STAGE)
        for ref, commit in refs.items():
            if ref == STAGE + branch:
                with contextlib.suppress(OriginError):
                    await self.move(key, revision, [(ref, commit, ZERO)])

    async def _take(  # noqa: PLR0911, PLR0913, PLR0917 - the parts of ``push``
        self,
        key: str,
        revision: Revision,
        push: Push,
        body: IO[bytes],
        size: int,
        place: Callable[[], AbstractAsyncContextManager[None]],
        gone: Callable[[], bool],
    ) -> str | None:
        """Write the commits into the store as a stage. Return why not. git writes the
        stage, so it runs under the ref lock. A change of the remote ends it."""
        repo = self.repo(key)
        async with self._pushes[key.partition("/")[0]], place():
            if gone():
                return "the client went away"
            if not await self._room(repo, size):
                return "the repositories of this machine use too much disk space"
            try:
                fault = await self.store.receive_until(
                    repo,
                    body,
                    lambda: gone() or self._changing(key),
                    partial(self._pusher.holding, key, revision),
                )
            except RemoteChangedError:
                raise OriginError("remote_changed") from None
            if fault == "gone" and not gone():
                raise OriginError("remote_changed")
        ref = STAGE + push.branch
        if (await self.store.refs(repo, ref)).get(ref) != push.new:
            if fault == "too_large":
                return "the push is above a limit of hagent"
            if fault == "timeout":
                return "the push took too long"
            return "git refused the objects of the push"
        if not await self.store.is_commit(repo, push.new):
            return "a branch needs a commit"
        return None

    async def _room(self, repo: Path, more: int) -> bool:
        if await asyncio.to_thread(_size, repo) + more > self.limits.store_bytes:
            # The commits of refused pushes are of no use.
            await self.store.pack(repo)
            if await asyncio.to_thread(_size, repo) + more > self.limits.store_bytes:
                return False
        return (
            await asyncio.to_thread(_size, repo.parent.parent) + more
            <= self.limits.agent_bytes
        )

    async def _publish(
        self, key: str, revision: Revision, push: Push, refs: Refs
    ) -> str | None:
        """Send a checked push to the remote, and then move the branch of the store.
        Without a remote, the move is all."""
        ref, old = push.ref, refs.heads.get(push.branch, ZERO)
        repo = self.repo(key)
        if revision.config is not None:
            # Never for ``main``: then git itself refuses each other history.
            forced = push.branch != "main" and (
                push.new == ZERO
                or (old != ZERO and not await self.store.reached(repo, old, push.new))
            )
            source = "" if push.new == ZERO else push.new
            sent = {} if push.new == ZERO else {push.branch: push.new}
            await self._sent(key, revision, sent)
            fault = await self._send(
                key,
                revision,
                [f"{source}:{ref}"],
                lease=f"{ref}:{old}" if forced else None,
            )
            if fault is not None:
                refused = await self._after_fault(key, revision, push, old, fault)
                await self._note(key, revision, push, refused, fault)
                return refused
            await self._note(key, revision, push, None, None)
        moves = [
            (ref, old, push.new),
            (MARK + push.branch, refs.marks.get(push.branch, ZERO), push.new),
            *([] if push.new == ZERO else [(STAGE + push.branch, push.new, ZERO)]),
            *(_own_main(refs, push.new) if push.branch == "main" else []),
        ]
        try:
            await self.move(key, revision, moves)
        except OriginError:
            if revision.config is None:
                raise
            # The store is for the new remote now, so it keeps its last commit.
            self._last.pop(key, None)
            return TOOK_OLD
        return None

    async def _after_fault(  # noqa: PLR0911 - a return for each answer
        self, key: str, revision: Revision, push: Push, old: str, fault: OriginError
    ) -> str | None:
        """The remote decides, also when the connection ended in a push: look at it."""
        self._last.pop(key, None)
        if fault.code in _NOT_SENT | _REFUSED:
            await self._sent(key, revision, {})
        if fault.code in _NOT_SENT:
            await self._drop(key, revision, push.branch)
            return fault.message
        try:
            await self.refresh(key, revision)
        except OriginError:
            return UNKNOWN
        now = (await self.refs(self.repo(key))).remote.get(push.branch, ZERO)
        if now == push.new:
            return None
        if now != old and not (now == ZERO and push.branch == "main"):
            return FETCH_FIRST
        if fault.code == PUSH_REJECTED:
            return FETCH_FIRST
        if fault.code == PUSH_REFUSED:
            return TEXTS[PUSH_REFUSED]
        return TEXTS["remote_unreachable"]

    async def _sent(self, key: str, revision: Revision, sent: dict[str, str]) -> None:
        """Keep what the app sends now, before it starts."""
        state = await asyncio.to_thread(self.state, key)
        await self._save(key, state.but(sent=sent, sent_to=revision.url))

    async def _note(
        self,
        key: str,
        revision: Revision,
        push: Push,
        refused: str | None,
        fault: OriginError | None,
    ) -> None:
        """Keep the end of a push for the operator."""
        config = revision.config
        if (
            refused == FETCH_FIRST
            or config is None
            or self._pusher.revision(key).url != config.url
        ):
            return
        error = at = None
        if refused is not None and fault is not None:
            error, at = fault.detail[:ERROR_CHARS], self._clock().isoformat()
        elif push.branch == "main":
            await self._pusher.record(key, config, push.new)
        state = await asyncio.to_thread(self.state, key)
        await self._save(key, state.but(push_error=error, push_error_at=at))

    async def _send(
        self,
        key: str,
        revision: Revision,
        refspecs: list[str],
        lease: str | None = None,
    ) -> OriginError | None:
        """Push to the remote with the rules of the operator. Return the fault."""
        try:
            await self._pusher.send(
                key,
                revision,
                *refspecs,
                lease=lease,
                config=("http.followRedirects=false",),
            )
        except RemoteChangedError:
            return OriginError("remote_changed")
        except PushDeniedError as err:
            code, _, text = str(err).partition(": ")
            return OriginError(code, text)
        except GitError as err:
            code, text = err.code, str(err)
            _LOG.warning("origin %s: the push failed (%s)", key, code)
            if code not in {PUSH_REJECTED, PUSH_REFUSED}:
                code = _code(code, text)
            return OriginError(code, text)
        return None


def _told(refs: Refs, main: str) -> tuple[str, str, str]:
    """The agent knows this ``main``."""
    return TOLD + "main", refs.told.get("main", ZERO), main


def _own_main(refs: Refs, new: str) -> list[tuple[str, str, str]]:
    """The agent itself moved ``main`` to ``new``, so that is no news. ``OTHERS`` keeps
    the commits of others below it that the agent got no message about yet."""
    old, told = refs.heads.get("main"), refs.told.get("main")
    if told is None or told == old:
        return [_told(refs, new)]
    if old is None or old in {new, refs.marks.get("main")}:
        return []
    return [(OTHERS, refs.others or ZERO, old)]


def _beside_main(branches: Iterable[str]) -> list[str]:
    """The branches that git cannot keep beside ``main``."""
    return [b for b in branches if b.startswith("main/")]


def _code(code: str, text: str) -> str:
    """The code of a git fault with a remote."""
    low = text.lower()
    if code == "too_large":
        return code
    if any(t in low for t in _DENIED):
        return "remote_denied"
    if any(t in low for t in _MOVED):
        return "remote_moved"
    if any(t in low for t in _BAD) and "returned error" not in low:
        return "remote_bad"
    return "remote_unreachable"
