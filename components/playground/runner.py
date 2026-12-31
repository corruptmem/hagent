"""The first program of a machine container of the playground.

A real machine is a system container: systemd starts the agent, and Incus
connects the machine to the app. This program does the parts of both that the
agent needs:

- it forwards 127.0.0.1:3180 and 127.0.0.1:3128 to the two sockets of the app in
  ``/hagent/ipc``. The container has no other network;
- it starts and stops the agent when the stand-in for Incus (``incus.py``) says
  so, and starts it again after a crash;
- it copies a changed source of the agent into the machine and starts the agent
  again;
- it opens the ports and the terminal, and it answers the log command of the app;
- it gives the files of the machine to read (``files.py``), and the numbers of the
  kernel for this container (``use.py``).

It connects to the stand-in, never the other way round, and its folder of the
control socket is read-only. So a program of the agent cannot put a file or a link
there that another container opens.

**This program ends each other process of its machine and empties the home folders.**
So it runs only in a container of the playground, and no test loads it elsewhere. The
part that talks to the stand-in is in ``wire.py``: that part touches only the
processes that it started.

Only the standard library: it runs with the Python of the machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import filecmp
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from use import Use
from wire import CONTROL, Commands, Journal, join

# The source of the agent of the person: only the files that ``incus.Mirror`` takes.
SOURCE = Path("/playground/agentd")
IPC = Path("/hagent/ipc")
RUN_ENV = Path("/hagent/run/env")
FORWARDS = {3180: "hagent.sock", 3128: "egress.sock"}

AGENT = Path("/srv/agent")
STATE = Path("/var/lib/agentd")
COMMAND = (f"{AGENT}/.venv/bin/python", "-m", "agentd")
# The folders of the image that an agent can write to (compose.yaml, `pristine`).
PRISTINE = Path("/playground/pristine")
BASE_ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/root",
    "LANG": "C.UTF-8",
    "STATE_DIRECTORY": str(STATE),
}

# As in agentd.service.
RESTART_SECONDS = 2.0
# Less than the 20 s of the unit: the app waits 30 s for a stop.
STOP_SECONDS = 10.0
LAST_LINES_SECONDS = 1.0
SCAN_SECONDS = 0.5
CONNECT_SECONDS = 0.3
MAX_LINE = 1024 * 1024
# The log shows it below "system". So a person knows why nothing else is there.
NO_SYSTEMD = (
    "this machine has no systemd. So its log has only the output of the agent and of"
    " the programs that the agent started with it. There is no log of another service"
    " and no log of the system"
)


async def forward(port: int, name: str) -> asyncio.Server:
    """Forward the TCP port to the socket ``name`` of the app. Each connection
    opens the path again: after a restart of the app, the socket is a new file."""

    async def connected(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            app = await asyncio.open_unix_connection(str(IPC / name))
        except OSError:
            writer.close()
            return
        await join((reader, writer), app)

    return await asyncio.start_server(connected, "127.0.0.1", port)


def read_env(path: Path) -> dict[str, str]:
    """The variables of an ``EnvironmentFile`` of systemd, in its simple form."""
    try:
        text = path.read_text()
    except OSError:
        return {}
    pairs = (line.partition("=") for line in text.splitlines() if "=" in line)
    return {k.strip(): v.strip() for k, _, v in pairs if not k.startswith("#")}


class Source:
    """The copy of the source of the agent in the machine. The agent can change
    its own program, so a file of the person replaces the copy only when the person
    changed it."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[int, int]] = {}

    def begin(self) -> None:
        """Start with the files of the image, so the first copy also removes a file
        that the person removed after the build."""
        for path in AGENT.glob("src/**/*"):
            if path.suffix in {".py", ".md"}:
                self._seen[str(path.relative_to(AGENT))] = (0, 0)

    @staticmethod
    def scan() -> dict[str, tuple[int, int]]:
        found = {}
        for path in SOURCE.glob("src/**/*"):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            facts = path.stat()
            name = str(path.relative_to(SOURCE))
            found[name] = (facts.st_mtime_ns, facts.st_size)
        return found

    def copy(self) -> bool:
        """Copy the changes. True when a file of the machine changed."""
        now, before = self.scan(), self._seen
        changed = False
        for name, facts in now.items():
            if before.get(name) == facts:
                continue
            target = AGENT / name
            same = target.is_file() and filecmp.cmp(
                SOURCE / name, target, shallow=False
            )
            if not same:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SOURCE / name, target)
                changed = True
        for name in before.keys() - now.keys():
            (AGENT / name).unlink(missing_ok=True)
            changed = True
        self._seen = now
        return changed

    @property
    def stale(self) -> bool:
        return self.scan() != self._seen


def in_container() -> bool:
    """True below the init of a container of the playground."""
    return (
        os.getppid() == 1
        and "PLAYGROUND_SLOT" in os.environ
        and Path("/playground/ctl").is_dir()
        and any(Path(m).exists() for m in ("/.dockerenv", "/run/.containerenv"))
    )


def processes(spare: set[int]) -> list[int]:
    """The processes of the machine without the init of the container, this
    program and the sessions ``spare``. A process that ended and waits for its
    parent (a zombie) does not count. A session that came from outside with
    ``docker exec`` is no part of the agent, so it does not count either.

    The caller kills them, so outside a container this is an error."""
    if not in_container():
        msg = "this program runs only in a machine container of the playground"
        raise RuntimeError(msg)
    found: list[tuple[int, int]] = []
    outside = set()
    for path in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            fields = path.joinpath("stat").read_text().rpartition(")")[2].split()
            pid, parent, session = int(path.name), int(fields[1]), int(fields[3])
            if parent == 0 and pid != 1:
                outside.add(session)
            kept = pid in {1, os.getpid()} or session in spare
            if not kept and fields[0] != "Z":
                found.append((pid, session))
    return [pid for pid, session in found if session not in outside]


class Machine:
    """The agent and all its processes."""

    def __init__(self) -> None:
        self.journal = Journal()
        self.use = Use()
        self.source = Source()
        self.terminals: set[int] = set()
        self.left = asyncio.Event()
        self._filled = False
        self._lock = asyncio.Lock()
        self._on = False
        self._agent: asyncio.subprocess.Process | None = None
        self._keeper: asyncio.Task[None] | None = None

    async def start(self) -> None:
        async with self._lock:
            if not self._on:
                # Only now, so a machine with no agent uses little memory.
                if not self._filled:
                    await asyncio.to_thread(fill)
                    self.source.begin()
                    self._filled = True
                self.use.begin()
                self.journal.explain(NO_SYSTEMD)
                self._on = True
                await asyncio.to_thread(self.source.copy)
                self._keeper = asyncio.create_task(self._keep())

    async def stop(self) -> None:
        async with self._lock:
            self._on = False
            await self._end(set())

    def leave(self) -> None:
        """End the container: its agent is deleted. Docker starts it again, with
        empty folders and no process for the next agent."""
        self.left.set()

    def _wanted(self) -> bool:
        """The stand-in started the machine. A method, because another task changes
        the value during a wait, and mypy does not know that."""
        return self._on

    async def watch(self) -> None:
        """Start the agent again after a change of its source."""
        while True:
            await asyncio.sleep(SCAN_SECONDS)
            if not self._wanted():
                continue
            if not await asyncio.to_thread(lambda: self.source.stale):
                continue
            # An editor can write more than one file.
            await asyncio.sleep(SCAN_SECONDS)
            async with self._lock:
                # A stop can come during the wait.
                if self._wanted() and await asyncio.to_thread(self.source.copy):
                    self.journal.note("the source changed, the agent starts again")
                    await self._end(self.terminals)
                    self._keeper = asyncio.create_task(self._keep())

    async def _keep(self) -> None:
        """Run the agent, again and again."""
        while True:
            STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            code = await self._run()
            self.journal.note(f"the agent ended with {code}")
            await asyncio.sleep(RESTART_SECONDS)

    async def _run(self) -> int:
        """Run the agent once, and end what it leaves.

        The pipe for the output is one of this program. The end of the agent counts,
        not the end of its output: a child can hold the output open for ever."""
        env = BASE_ENV | read_env(AGENT / "settings.env") | read_env(RUN_ENV)
        read, write = os.pipe()
        with os.fdopen(read, "rb", 0) as output:
            try:
                agent = self._agent = await asyncio.create_subprocess_exec(
                    *COMMAND,
                    cwd=AGENT,
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=write,
                    stderr=write,
                    start_new_session=True,
                )
            finally:
                os.close(write)
            reader = asyncio.StreamReader(limit=MAX_LINE)
            transport, _ = await asyncio.get_running_loop().connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(reader), output
            )
            log = asyncio.create_task(self._log(reader))
            try:
                code = await agent.wait()
                await self._kill(self.terminals)
                # The last lines. A shell of a person can still hold the output.
                await asyncio.wait({log}, timeout=LAST_LINES_SECONDS)
            finally:
                log.cancel()
                transport.close()
        return code

    async def _log(self, output: asyncio.StreamReader) -> None:
        while True:
            try:
                line = await output.readline()
            except ValueError:  # a longer line than the limit
                continue
            if not line:
                return
            self.journal.add(line.decode("utf-8", "replace").rstrip("\n"))

    async def _end(self, spare: set[int]) -> None:
        agent, self._agent = self._agent, None
        if agent is not None and agent.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                agent.terminate()
            # The keeper still reads the output, so the agent can write until its end.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(STOP_SECONDS):
                    await agent.wait()
        if self._keeper is not None:
            self._keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._keeper
            self._keeper = None
        await self._kill(spare)

    async def _kill(self, spare: set[int]) -> None:
        """End each process of the machine but the sessions ``spare``, as systemd ends
        each process of a unit with it. A program can start another one during a pass,
        so the passes go on until nothing is left."""
        for _ in range(100):
            left = processes(spare)
            if not left:
                return
            for pid in left:
                # Linux can refuse the signal to a program of `docker exec`.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGKILL)
            await asyncio.sleep(0.05)


def fill() -> None:
    """Fill the writable folders as the image made them. They are in memory and
    empty at each start of the container (compose.yaml)."""
    if not in_container():
        msg = "this program runs only in a machine container of the playground"
        raise RuntimeError(msg)
    for folder in sorted(PRISTINE.iterdir()):
        subprocess.run(  # noqa: S603 - a fixed command
            ["/usr/bin/cp", "-a", f"{folder}/.", f"/{folder.name}/"], check=True
        )


async def serve(machine: Machine) -> None:
    """Take commands. After a restart of the stand-in, connect again: the agent
    goes on in the meantime."""
    tasks: set[asyncio.Task[None]] = set()
    contract = Path("/etc/hagent-image").read_text()
    # An image can have no manifest (design-machine section 3.5.1).
    manifest = Path("/etc/hagent-manifest.json")
    offers = manifest.read_text() if manifest.is_file() else ""
    # The same after a reconnect, and another one in each new container.
    start = os.urandom(16).hex()
    while True:
        try:
            reader, writer = await asyncio.open_unix_connection(CONTROL)
            slot = os.environ["PLAYGROUND_SLOT"]
            hello = {
                "hello": slot,
                "image": contract,
                "manifest": offers,
                "start": start,
                "limits": machine.use.limits(),
            }
            writer.write(json.dumps(hello).encode() + b"\n")
            commands = Commands(machine, writer)
            while line := await reader.readline():
                task = asyncio.create_task(commands.run(json.loads(line)))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except OSError:
            pass
        await asyncio.sleep(CONNECT_SECONDS)


async def main() -> None:
    if not in_container():
        sys.exit("runner.py runs only in a machine container of the playground")
    machine = Machine()
    servers = [await forward(port, name) for port, name in FORWARDS.items()]
    serving = asyncio.gather(serve(machine), machine.watch())
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, machine.leave)
    leaving = asyncio.create_task(machine.left.wait())
    both: set[asyncio.Future[Any]] = {serving, leaving}
    await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
    failed = serving.done() and not serving.cancelled() and serving.exception()
    serving.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await serving
    for server in servers:
        server.close()
    await machine.stop()
    if failed:
        raise failed


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
