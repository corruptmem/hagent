"""A code runtime with real workers for tests (task-66.4).

The rig makes a database with one code agent, its repository (real git),
an empty environment build, and a sandbox runtime on the host ``/usr``
with the host CPython 3.14 at ``/opt/python/3.14``. The tests need no image
and no network. ``make_rig`` skips when bwrap or git cannot run.

As root (for example in the app image), the rig works as the app does: the
tree belongs to the outer UID of the agent (``RepoService`` ``owner``) and
each worker runs as that UID (``uid_for``). Both come from
``SandboxUids``, keyed by the agent ID (review-66.4 S3).

``make_rig(db=...)`` uses a database of another harness, for example the
tool harness of ``helpers.tools``, so that the calls of the client library
reach its executor. ``client=True`` installs the client library ``hagent``
and Pydantic into each build (``install_client``).
"""

from __future__ import annotations

import compileall
import importlib.util
import json
import os
import shutil
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.agents.models import Agent
from hagent_app.code.fixed import Capabilities
from hagent_app.code.runtime import CodeRuntime, RuntimeParts, quota_of
from hagent_app.outputs.spec import OutputSpec
from hagent_app.repos.service import RepoService
from hagent_app.router.models import InvocationRequest
from hagent_app.sandbox.launcher import Runtime
from hagent_app.sandbox.service import Sandbox, SandboxUids
from hagent_app.storage import Database

from helpers.fixed import apply_fixed, pop_fixed
from helpers.sandbox import host_runtime, open_to_others

PYTHON_HOME = Path(sys.base_prefix)
INTERPRETER = "/opt/python/3.14/bin/python3.14"
MIB = 1024 * 1024
CODE_DEFINITION: dict[str, Any] = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}


def worker_runtime(base: Path) -> Runtime:
    """A host runtime with the mount points of the worker."""
    runtime = host_runtime(base)
    for name in ("code", "repo", "env", "shared/skills", "opt/python/3.14"):
        (runtime.rootfs / name).mkdir(parents=True, exist_ok=True)
    return Runtime(
        rootfs=runtime.rootfs,
        host_binds=(*runtime.host_binds, (str(PYTHON_HOME), "/opt/python/3.14")),
        chain_path=runtime.chain_path,
        seccomp=runtime.seccomp,
        new_keyring=runtime.new_keyring,
    )


class Clock:
    """A clock for the idle and life times."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Rig:
    """One code agent with a repository and a runtime."""

    db: Database
    repos: RepoService
    runtime: CodeRuntime
    sandbox_runtime: Runtime
    builds: dict[str, Path]
    base: Path
    clock: Clock
    settings: dict[str, Any] = field(default_factory=dict)
    specs: dict[str, dict[str, OutputSpec]] = field(default_factory=dict)
    set_values: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    # When set, the next output write raises it.
    outputs_error: Exception | None = None
    flag: list[bool] = field(default_factory=lambda: [True])
    agents: list[Agent] = field(default_factory=list)
    # True: each build gets the client library (``install_client``).
    client: bool = False
    # False: the database belongs to another harness; ``close`` keeps it.
    owns_db: bool = True

    async def close(self) -> None:
        """Stop the runtime, and close the database if the rig made it."""
        await self.runtime.close()
        if self.owns_db:
            await self.db.close()

    async def add_agent(self, **changes: Any) -> Agent:
        """A new code agent with its repository and an empty build."""
        fixed = pop_fixed(changes)
        data = json.loads(json.dumps(CODE_DEFINITION)) | changes

        def create(conn: Any) -> Agent:
            return store.create_agent(conn, store.parse_definition(json.dumps(data)))

        agent = await self.db.run(create)
        apply_fixed(agent.id, fixed)
        await self.repos.sync(agent.id)
        build = self.base / "envs" / agent.id / "b-test"
        build.mkdir(parents=True)
        if self.client:
            install_client(build)
        self.builds[agent.id] = build
        self.agents.append(agent)
        return agent

    async def agent(self, agent_id: str) -> Agent:
        found = await self.db.run(lambda conn: store.get_agent(conn, agent_id))
        assert found is not None
        return found

    def tree(self, agent: Agent) -> Path:
        return self.repos.paths(agent.id).tree

    def write(self, agent: Agent, path: str, text: str) -> None:
        target = self.tree(agent) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def handler(self, agent: Agent, body: str) -> None:
        """Write ``src/agent/__init__.py`` with ``body``."""
        self.write(agent, "src/agent/__init__.py", body)

    async def invoke(
        self,
        agent: Agent,
        invocation_id: str = "inv-1",
        source: str = "event",
        **request: Any,
    ) -> Any:
        fresh = await self.agent(agent.id)
        return await self.runtime.invoke(
            fresh, invocation_id, InvocationRequest(agent.id, source, **request)
        )


async def _specs(rig: Rig, agent_id: str) -> Mapping[str, OutputSpec]:
    return rig.specs.get(agent_id, {})


# The packages that the client library needs in the worker.
CLIENT_PACKAGES = (
    "hagent",
    "pydantic",
    "pydantic_core",
    "typing_extensions",
    "annotated_types",
    "typing_inspection",
)
_CLIENT_SITE: list[Path] = []


def _client_site() -> Path:
    """One copy of the client packages under TMPDIR, made once per run.

    The builds hard-link it, as the uv cache does in the app.
    """
    if _CLIENT_SITE and _CLIENT_SITE[0].exists():
        return _CLIENT_SITE[0]
    import atexit  # noqa: PLC0415 - only for the client tests
    import tempfile  # noqa: PLC0415 - only for the client tests

    site = Path(tempfile.mkdtemp(prefix="hagent-client-site-"))
    # The copy lives for the test run, then goes.
    atexit.register(shutil.rmtree, site, ignore_errors=True)
    for name in CLIENT_PACKAGES:
        spec = importlib.util.find_spec(name)
        assert spec is not None, name
        if spec.submodule_search_locations:
            source = Path(next(iter(spec.submodule_search_locations)))
            shutil.copytree(source, site / name)
        else:
            assert spec.origin is not None, name
            shutil.copy2(spec.origin, site / Path(spec.origin).name)
    # The app compiles each build (``envs/builder.py``). Without the bytecode,
    # each worker compiles pydantic again at its start. This call keeps the
    # bytecode files of the copy that are up to date.
    assert compileall.compile_dir(site, quiet=1)
    open_to_others(site)
    _CLIENT_SITE[:] = [site]
    return site


def install_client(build: Path) -> None:
    """Put the client library and its dependencies in the site packages of
    ``build``, as the base template does."""
    target = build / "lib" / "python3.14" / "site-packages"
    target.parent.mkdir(parents=True, exist_ok=True)

    def link(source: str, dest: str) -> None:
        try:
            os.link(source, dest)
        except OSError:
            shutil.copy2(source, dest)

    shutil.copytree(_client_site(), target, copy_function=link, dirs_exist_ok=True)
    open_to_others(build)


async def make_rig(
    base: Path, *, db: Database | None = None, client: bool = False, **extra: Any
) -> Rig:
    """A rig on ``base``. Skip when bwrap or git cannot run."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    open_to_others(base)
    sandbox_runtime = worker_runtime(base / "sbx")
    probe = Sandbox(None, base / "data", sandbox_runtime, allow_same_uid=True)
    status = await probe.probe()
    if not status.available:
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    owns_db = db is None
    if db is None:
        db = await Database.open(base / "hagent.db")
    owner = None
    if os.geteuid() == 0:
        # As in repos/component.py and code/component.py.
        owner = SandboxUids(db).uid_for
        extra.setdefault("uid_for", owner)
    repos = RepoService(db, base / "agents", owner=owner)
    clock = Clock()
    rig_ref: list[Rig] = []

    async def set_outputs(
        agent_id: str, values: Mapping[str, Any], invocation_id: str
    ) -> None:
        error = rig_ref[0].outputs_error
        if error is not None:
            raise error
        rig_ref[0].set_values.append((agent_id, dict(values)))

    def specs(agent_id: str) -> Awaitable[Mapping[str, OutputSpec]]:
        return _specs(rig_ref[0], agent_id)

    builds: dict[str, Path] = {}
    settings: dict[str, Any] = {}
    flag = [True]
    parts = RuntimeParts(
        db=db,
        runtime=lambda: sandbox_runtime,
        repos=lambda: repos,
        build=builds.get,
        enabled=lambda: flag[0],
        settings_limits=lambda: settings,
        quota=lambda definition: quota_of(definition, 100, 10_000),
        min_free_disk_bytes=lambda: 1 * MIB,
        specs=specs,
        set_outputs=set_outputs,
        interpreter=INTERPRETER,
        clock=clock,
        start_seconds=60.0,
        **extra,
    )
    rig = Rig(
        db=db,
        repos=repos,
        runtime=CodeRuntime(parts),
        sandbox_runtime=sandbox_runtime,
        builds=builds,
        base=base,
        clock=clock,
        settings=settings,
        flag=flag,
        client=client,
        owns_db=owns_db,
    )
    rig_ref.append(rig)
    return rig


Factory = Callable[..., Awaitable[Rig]]


# The capabilities of a code turn all off (TASK-66.19). The tests of one
# part of a turn use it, so that no capability changes the requests of the
# turn. ``test_code_capabilities.py`` tests the capabilities.
PLAIN_CAPABILITIES: dict[str, bool] = dict.fromkeys(Capabilities.model_fields, False)
