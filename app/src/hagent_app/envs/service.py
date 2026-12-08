"""The environment service: when to build the environment of a code agent.

The service builds only when the setting ``code_agents`` is on, and only
for a live code agent. It builds one environment at a time for the whole
app, because a build downloads and unpacks large wheels. It skips a build
when the current build comes from the approved digest. It does not try a
failed digest again, except on a retry (at app start). An agent with no
build in force is an exception: a build on demand tries its failed digest
again, at most once each ``RETRY_MISSING_SECONDS`` (TASK-178). The removal
of half-built folders takes the same lock as a build.

The client wheel ``hagent`` belongs to the app. An app update can change
it, but it does not change the approved locks. So ``update_client`` writes
the wheel hash of the template lock into the approved lock of an agent and
builds again (TASK-93). It needs no approval and is no package request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.agents.service import AgentReader
from hagent_app.envs.builder import BuildError
from hagent_app.envs.files import EnvFiles, lock_entry, set_lock_hash, template
from hagent_app.envs.packages import (
    MergeError,
    current_requirements,
    lock_diff,
    lock_problems,
    set_requirements,
)
from hagent_app.envs.store import CLIENT_UPDATED, EnvStore
from hagent_app.harness.descriptor import Feature, has

if TYPE_CHECKING:
    from hagent_app.envs.builder import BuildResult, EnvBuilder
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

MIN_PACKAGE_AGE = timedelta(days=7)

# A build on demand for an agent with no build in force tries a failed
# digest again after this time (TASK-178). After a restore the backup holds
# no environment, so a temporary network failure must not stop the agent
# until the next app start. A far value: it only stops a rebuild loop.
RETRY_MISSING_SECONDS = 600.0

type Outcome = Literal["off", "not_code", "current", "failed_before", "built", "failed"]
type ClientOutcome = Literal[
    "off", "not_code", "current", "no_entry", "built", "failed"
]

# The change line of the event ``client_updated``, for the agent and the chat.
CLIENT_LINE = (
    "- env/uv.lock: the app updated the hagent client library to the version "
    "of the app. The environment now has it, with the hagent program."
)


class EnvService:
    """Builds the environment of each code agent from its approved files."""

    def __init__(
        self,
        db: Database,
        builder: EnvBuilder,
        *,
        enabled: Callable[[], bool],
        store: EnvStore | None = None,
    ) -> None:
        self._db = db
        self.builder = builder
        self._enabled = enabled
        self.store = store or EnvStore(db)
        self._reader = AgentReader(db)
        self._one = asyncio.Lock()
        self.last: BuildResult | None = None
        # Called with the agent ID after each good build (task-66.4: the code
        # runtime reloads the worker). A listener must not block.
        self.on_built: list[Callable[[str], None]] = []
        # The minimum age of a package version that a package request can
        # add (TASK-66.9.2): uv lock --exclude-newer <now - min_age>.
        self.min_age = MIN_PACKAGE_AGE
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        # The monotonic time of the last failed build of each agent, in
        # memory only (TASK-178). The start build after an app start runs
        # with retry, so the empty map after a start loses nothing.
        self.monotonic: Callable[[], float] = time.monotonic
        self._failed_at: dict[str, float] = {}

    async def apply_requirements(
        self,
        agent_id: str,
        wanted: Mapping[str, str | None],
        on_locked: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Set the requirements ``wanted`` (normalized name to requirement,
        or ``None`` to remove it) in the approved files of ``agent_id``
        (design-code-first 8.3, TASK-66.9.2). Return ``lock_diff`` and
        ``previous`` (the requirement of each name before the change, or
        ``None``).

        The steps run under the build lock: merge into the stored
        ``pyproject.toml``, ``uv lock`` with the minimum package age
        (``min_age``), the guard of the lock (``lock_problems``), report
        the lock (``on_locked``), build and check a new environment, then
        store the new files as approved. ``on_locked`` gets ``lock_diff``,
        ``previous`` and ``digest`` (the digest of the new files) before the
        build. After an app stop, the caller compares ``digest`` with the
        stored digest to see whether the change is in force. The approved files change
        only after the build and its import check passed, so a failure keeps
        the old files and the old environment. Raise ``BuildError`` with the
        step and the error text.
        """
        if not self._enabled():
            raise BuildError("off", "the setting code_agents is off")
        async with self._one:
            agent = await self._reader.get(agent_id)
            if agent is None or not has(agent.definition, Feature.WORKER):
                raise BuildError("files", "the agent is not a code agent")
            files = await self.store.ensure(agent_id)
            try:
                previous = current_requirements(files.pyproject, list(wanted))
                pyproject = set_requirements(files.pyproject, wanted)
            except MergeError as err:
                raise BuildError("files", str(err)) from err
            cutoff = self.clock() - self.min_age
            lock = await self.builder.lock(
                agent_id, EnvFiles(pyproject, files.lock), cutoff
            )
            problems = lock_problems(lock)
            if problems:
                raise BuildError("guard", "; ".join(problems[:20]))
            new = EnvFiles(pyproject, lock)
            diff = lock_diff(files.lock, lock)
            if on_locked is not None:
                await on_locked(
                    {"lock_diff": diff, "previous": previous, "digest": new.digest}
                )
            _LOG.info("building the requested environment of code agent %s", agent_id)
            result = await self.builder.build(agent_id, new)
            self.last = result
            if result.build is None:
                raise BuildError(result.stage or "build", result.error or "")
            await self.store.approve(agent_id, new, result.build)
            for item in diff["added"]:
                _LOG.warning(
                    "code agent %s: new package %s %s in environment %s",
                    agent_id,
                    item["name"],
                    item["version"],
                    result.build,
                )
            self._built(agent_id)
            return {"lock_diff": diff, "previous": previous}

    async def update_client(  # noqa: PLR0911 - one return for each outcome
        self, agent_id: str, target: tuple[str, str] | None = None
    ) -> ClientOutcome:
        """Write the hash of the client wheel into the approved lock of
        ``agent_id`` and build the environment again (TASK-93).

        ``target`` is the file name and the hash of the wheel; by default
        they come from the ``hagent`` entry of the template lock, which a
        test ties to the wheel of the image. Only that entry changes. With
        the hash already in place, the method does nothing (``current``).
        A lock with no single entry for the file name (for example an
        older client version) stays as it is (``no_entry``).

        The steps run under the build lock. The approved files change only
        after the build and its import check passed; the event
        ``client_updated`` goes with them. A failure keeps the old files
        and the old environment, records ``env_build_failed``, and the next
        start tries again.
        """
        if target is None:
            target = lock_entry(template().lock.decode())
            if target is None:
                _LOG.warning("the template lock has no single hagent wheel entry")
                return "no_entry"
        filename, digest = target
        if not self._enabled():
            return "off"
        async with self._one:
            if not self._enabled():
                return "off"
            agent = await self._reader.get(agent_id)
            if agent is None or not has(agent.definition, Feature.WORKER):
                return "not_code"
            files = await self.store.ensure(agent_id)
            text = files.lock.decode()
            try:
                lock = set_lock_hash(text, filename, digest)
            except ValueError:
                _LOG.warning(
                    "code agent %s: the approved lock has no single entry for %s; "
                    "the client wheel stays as it is",
                    agent_id,
                    filename,
                )
                return "no_entry"
            if lock == text:
                return "current"
            new = EnvFiles(files.pyproject, lock.encode())
            _LOG.info("code agent %s: new client wheel %s", agent_id, digest)
            result = await self.builder.build(agent_id, new)
            self.last = result
            if result.build is None:
                await self.store.failed(
                    agent_id, new.digest, result.stage or "build", result.error or ""
                )
                _LOG.warning(
                    "code agent %s: the build with the new client wheel failed "
                    "(%s): %s",
                    agent_id,
                    result.stage,
                    (result.error or "")[-500:],
                )
                return "failed"
            old = lock_entry(text)
            detail = {
                "digest": new.digest,
                "build": result.build,
                "wheel": filename,
                "old_hash": None if old is None else old[1],
                "hash": digest,
                "changes": [CLIENT_LINE],
            }
            await self.store.approve(
                agent_id, new, result.build, also=(CLIENT_UPDATED, detail)
            )
            self._built(agent_id)
            return "built"

    def _built(self, agent_id: str) -> None:
        for listener in list(self.on_built):
            try:
                listener(agent_id)
            except Exception:
                _LOG.exception("a build listener failed")

    async def cleanup(self) -> int:
        """Remove half-built folders, under the build lock. No build runs
        at the same time, so the cleanup never removes the folder of a
        build in progress. Return the count."""
        async with self._one:
            return await asyncio.to_thread(self.builder.cleanup)

    def _retry_missing(self, agent_id: str) -> bool:
        """Return whether a build on demand tries a failed digest again: the
        agent has no build in force, and its last failed build in this
        process is ``RETRY_MISSING_SECONDS`` old or more (TASK-178)."""
        if self.builder.current(agent_id) is not None:
            return False
        last = self._failed_at.get(agent_id)
        return last is None or self.monotonic() - last >= RETRY_MISSING_SECONDS

    async def build(  # noqa: PLR0911 - one return for each outcome
        self, agent_id: str, *, retry: bool = False
    ) -> Outcome:
        """Build the environment of ``agent_id`` if it needs a build."""
        if not self._enabled():
            return "off"
        async with self._one:
            if not self._enabled():
                return "off"
            agent = await self._reader.get(agent_id)
            if agent is None or not has(agent.definition, Feature.WORKER):
                return "not_code"
            files = await self.store.ensure(agent_id)
            record = await self.store.get(agent_id)
            digest = files.digest
            if (
                record is not None
                and record.built_digest == digest
                and self.builder.current(agent_id) is not None
            ):
                return "current"
            if (
                record is not None
                and record.failed_digest == digest
                and not retry
                and not self._retry_missing(agent_id)
            ):
                return "failed_before"
            _LOG.info("building the environment of code agent %s", agent_id)
            result = await self.builder.build(agent_id, files)
            self.last = result
            if result.build is not None:
                await self.store.built(agent_id, digest, result.build)
                _LOG.info(
                    "code agent %s: environment %s in force", agent_id, result.build
                )
                self._failed_at.pop(agent_id, None)
                self._built(agent_id)
                return "built"
            await self.store.failed(
                agent_id, digest, result.stage or "build", result.error or ""
            )
            self._failed_at[agent_id] = self.monotonic()
            _LOG.warning(
                "code agent %s: the environment build failed (%s): %s",
                agent_id,
                result.stage,
                (result.error or "")[-500:],
            )
            return "failed"
