"""No path leads from a tool to a definition writer (task-7 AC #4).

TASK-255.3 and TASK-255.4 removed the paths of the pipeline harness and of
the code harness.

The approval of a harness request (TASK-210.17, ``machine/decisions.py``)
is no path of a tool: only the management API holds ``RequestDecisions``.

``AgentReader`` holds the database, and ``Database.run`` can run any SQL, so
an object walk alone proves little. These tests prove two things:

- the tools package does not import ``AgentService``, the SQL module of the
  agents area, or the management API;
- no ``AgentService`` instance is reachable from the executor of the test
  harness or from an unwired tools component.
  The walk stops at the shared core services (``HAClient``, ``Database``,
  ``ChangeEvents``), because every component registers callbacks there.
"""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import dataclasses
import gc
import threading
import types
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from hagent_app.agents import AgentService
from hagent_app.app import App
from hagent_app.config import Config
from hagent_app.ha import HAClient
from hagent_app.http import ChangeEvents
from hagent_app.storage import Database
from hagent_app.tools import ToolsComponent
from helpers.fake_ha import FakeHA
from helpers.source import trees_with
from helpers.tools import Harness, harness

TOOLS_DIR = Path(__file__).resolve().parents[1] / "src" / "hagent_app" / "tools"
FORBIDDEN_MODULES = {
    "hagent_app.agents.service",
    "hagent_app.agents.store",
    "hagent_app.agents.api",
    "hagent_app.agents.component",
}
FORBIDDEN_NAMES = {"AgentService", "AgentsComponent", "AgentsApi", "store"}


def test_tools_package_imports_no_definition_writer() -> None:
    found = []
    for path in sorted(TOOLS_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found += [
                    (path.name, a.name)
                    for a in node.names
                    if a.name in FORBIDDEN_MODULES
                ]
            elif isinstance(node, ast.ImportFrom):
                if node.module in FORBIDDEN_MODULES:
                    found.append((path.name, node.module))
                if node.module and node.module.startswith("hagent_app.agents"):
                    found += [
                        (path.name, a.name)
                        for a in node.names
                        if a.name in FORBIDDEN_NAMES
                    ]
    assert found == []


def test_only_the_peer_tools_use_the_peer_service() -> None:
    """Task-55: ``env.peers`` serves the peer tools only, and only the
    peers component holds the peer service, which can submit (the
    sub-agents component held it before TASK-255.3)."""
    src = TOOLS_DIR.parent
    env_users = []
    service_users = []
    for path, tree in trees_with(src, "peers"):
        name = str(path.relative_to(src))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "peers":
                owner = node.value
                on_env = (isinstance(owner, ast.Name) and owner.id == "env") or (
                    isinstance(owner, ast.Attribute) and owner.attr == "env"
                )
                if on_env and name != "tools/peer_tools.py":
                    env_users.append(name)
            if isinstance(node, ast.ImportFrom) and node.module == (
                "hagent_app.peers.service"
            ):
                service_users += [name for a in node.names if a.name == "PeerService"]
    assert env_users == []
    assert service_users == ["peers/component.py"]


# Objects that link to the whole running program, not to the tool's own
# state: the event loop, its tasks and coroutine frames, and threads.
_STOP_TYPES: tuple[type, ...] = (
    type,
    types.ModuleType,
    types.FrameType,
    types.CoroutineType,
    asyncio.AbstractEventLoop,
    asyncio.Future,
    threading.Thread,
    concurrent.futures.Executor,
    # The shared core services. Every component receives them, and they
    # hold callbacks of every component. None of them writes definitions;
    # the import check above covers SQL access through the database.
    HAClient,
    Database,
    ChangeEvents,
)


def _referents(obj: object) -> list[object]:
    """The references of ``obj``. A function leads to its closure and its
    defaults, but not to its module globals, which reach the whole program.
    A bound method leads to its ``self``."""
    if isinstance(obj, types.FunctionType):
        refs: list[object] = [c.cell_contents for c in obj.__closure__ or ()]
        refs += list(obj.__defaults__ or ())
        refs += list((obj.__kwdefaults__ or {}).values())
        return refs
    return list(gc.get_referents(obj))


def _path_to(root: object, cls: type, stop: tuple[type, ...] = ()) -> list[str]:
    """The reference chain from ``root`` to an instance of ``cls``, or [].

    The walk does not pass an instance of a ``stop`` type."""
    parents: dict[int, tuple[object, int | None]] = {}
    stack: list[tuple[object, int | None]] = [(root, None)]
    while stack:
        obj, parent = stack.pop()
        if id(obj) in parents:
            continue
        parents[id(obj)] = (obj, parent)
        if isinstance(obj, cls):
            chain = []
            key: int | None = id(obj)
            while key is not None:
                item, key = parents[key]
                chain.append(type(item).__qualname__)
            return chain[::-1]
        if isinstance(obj, _STOP_TYPES + stop):
            continue
        stack.extend((ref, id(obj)) for ref in _referents(obj))
    return []


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


async def test_executor_reaches_no_agent_service(h: Harness) -> None:
    # The harness holds an AgentService, so one exists in this process.
    assert isinstance(h.agents, AgentService)
    # TASK-255.3 removed the one path of the tool rig, the sub-agent
    # service: the executor reaches no AgentService at all.
    assert _path_to(h.executor, AgentService) == []


async def test_walk_finds_a_planted_writer(h: Harness) -> None:
    """A control: the walk finds a writer in an attribute and in a closure."""
    holder = types.SimpleNamespace(service=h.agents)
    assert _path_to(holder, AgentService)[-1] == "AgentService"
    service = h.agents

    def closure() -> object:
        return service

    assert _path_to(types.SimpleNamespace(fn=closure), AgentService) != []
    assert _path_to(types.SimpleNamespace(fn=h.agents.update), AgentService) != []


async def test_wired_tools_reach_no_writer(fake_ha: FakeHA, tmp_path: Path) -> None:
    """The walk covers the tools component that the app wires (review N1).

    No field of the wired tool env, and not the scope monitor, reaches an
    ``AgentService``.
    """
    from hagent_app.app import default_components  # noqa: PLC0415
    from hagent_app.machine.component import MachineComponent  # noqa: PLC0415
    from hagent_app.machine.decisions import RequestDecisions  # noqa: PLC0415

    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    components = default_components()
    app = App(config, components)
    await app.start()
    try:
        tools = next(c for c in components if isinstance(c, ToolsComponent))
        env = tools.executor().env
        for item in dataclasses.fields(env):
            value = getattr(env, item.name)
            path = _path_to(value, AgentService)
            assert path == [], (item.name, " > ".join(path))
        assert tools.monitor is not None
        assert _path_to(tools.monitor, AgentService) == []
        assert _path_to(tools.executor(), AgentService) == []
        # A control: the app holds a writer, through the agents component.
        assert _path_to(app, AgentService) != []
        # TASK-210.17: only the management API holds the decisions of the
        # harness requests. No tool and no machine channel reaches them.
        machine = next(c for c in components if isinstance(c, MachineComponent))
        for root in (tools.executor(), env, machine):
            path = _path_to(root, RequestDecisions)
            assert path == [], " > ".join(path)
        assert _path_to(app, RequestDecisions) != []
    finally:
        await app.stop()
