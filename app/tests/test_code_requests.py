"""Change requests of code agents (TASK-66.9.1, design-code-first 7.3).

The tests run the settings, agents, repos and change requests components
through the HTTP server, with a real git command. An agent commit goes
through ``agent_git.commit``, as the ``git.commit`` tool does. They cover:

- With the setting ``code_agents`` off, the intake reads nothing and the
  routes refuse.
- A request changes no setting before the operator approves it.
- An approved core request makes a new definition version and an operator
  commit of ``core.toml``.
- The operator can edit a request before the approval.
- ``requests/OPERATOR.md`` changes the operator instructions, with a text
  preview.
- Each decision writes ``requests/decisions/<id>.toml``, removes the
  request file, commits both as ``operator`` and starts a
  ``request_decision`` wake.
- A hostile symlink or hard link in the tree never brings a file from
  outside the tree into a request (design-code-first 5.4).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.models import Agent
from hagent_app.app import App, AppContext
from hagent_app.change_requests.component import RequestsComponent
from hagent_app.change_requests.parse import (
    RequestInvalidError,
    parse_core,
    parse_operator,
    parse_packages,
)
from hagent_app.change_requests.service import (
    ChangeRequestService,
    RequestDecisions,
)
from hagent_app.config import Config
from hagent_app.http import ChangeEvent, HttpServer
from hagent_app.repos import ReposComponent, RepoService, agent_git
from hagent_app.repos.agent_git import AgentGitError
from hagent_app.repos.git import BRANCH_REF, Git
from hagent_app.repos.render import OPERATOR_HEADER
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA

GIT = shutil.which("git") or "git"
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

MARKER = "OUTSIDE-SECRET-7f3a9c"
CORE_REQUEST = """\
reason = "Turns run out before the evening."

[turns]
error_turns_per_day = 100
"""


@dataclass
class FakeWaker:
    decisions: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def request_decision(self, agent_id: str, decision: dict[str, Any]) -> None:
        self.decisions.append((agent_id, dict(decision)))


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    agents: AgentsComponent
    repos: ReposComponent
    requests: RequestsComponent
    events: list[ChangeEvent]
    waker: FakeWaker
    notices: list[tuple[str, str, str]]

    @property
    def service(self) -> ChangeRequestService:
        service = self.requests.service
        assert service is not None
        return service

    @property
    def decisions(self) -> RequestDecisions:
        decisions = self.requests.decisions
        assert decisions is not None
        return decisions

    @property
    def repo(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def flag(self, on: bool) -> None:
        status, data = await self.call("PATCH", "/api/settings", {"code_agents": on})
        assert status == 200, data

    async def create(self, **changes: Any) -> Agent:
        status, data = await self.call(
            "POST",
            "/api/agents",
            {"definition": definition(kind="code", **changes)},
        )
        assert status == 201, data
        await self.repos.idle()
        return await self.agent(data["id"])

    async def agent(self, agent_id: str) -> Agent:
        return await self.agents.service().get(agent_id)

    def tree(self, agent: Agent) -> Path:
        return self.repo.paths(agent.id).tree

    def git(self, agent: Agent) -> Git:
        return self.repo.git(agent.id)

    def write(self, agent: Agent, path: str, text: str) -> None:
        target = self.tree(agent) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    async def commit(self, agent: Agent, message: str = "Ask") -> agent_git.Commit:
        return await agent_git.commit(self.repo, await self.agent(agent.id), message)

    async def main_file(self, agent: Agent, path: str) -> bytes | None:
        return await self.git(agent).blob(path)

    def url(self, agent: Agent, rest: str = "") -> str:
        return f"/api/agents/{agent.id}/requests{rest}"


@pytest.fixture
async def rig(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Rig]:
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path / "data"
    )
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events, code_agents=settings.code_agents)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    requests = RequestsComponent(
        http.events, code_agents=settings.code_agents, agents=agents, repos=repos
    )
    http.add_routes(requests.routes())
    events: list[ChangeEvent] = []
    http.events.subscribe(events.append)
    app = App(config, [settings, agents, repos, requests, http])
    ctx = await app.start()
    await requests.idle()
    waker = FakeWaker()
    notices: list[tuple[str, str, str]] = []

    async def notify(tag: str, title: str, message: str) -> None:
        notices.append((tag, title, message))

    service = requests.service
    assert service is not None
    decisions = requests.decisions
    assert decisions is not None
    decisions.waker = lambda: waker  # type: ignore[assignment,return-value]
    service.notify = notify
    try:
        async with aiohttp.ClientSession() as session:
            yield Rig(
                session,
                f"http://127.0.0.1:{http.port}",
                ctx,
                agents,
                repos,
                requests,
                events,
                waker,
                notices,
            )
    finally:
        await app.stop()


async def _log(git: Git) -> list[tuple[str, str]]:
    """Each commit of main, newest first: author name and subject."""
    out = await git.text("log", "--format=%an%x00%s", BRANCH_REF)
    return [tuple(line.split("\0")) for line in out.splitlines()]  # type: ignore[misc]


async def _rows(rig: Rig) -> list[tuple[Any, ...]]:
    return await rig.ctx.db.run(
        lambda c: c.execute("SELECT * FROM code_requests ORDER BY rowid").fetchall()
    )


# ---------------------------------------------------------------- parsers


def test_parse_core_reads_the_reason_and_the_json_fields() -> None:
    parsed = parse_core(
        'reason = "why"\n[result]\nschema = \'{"type": "object"}\'\n'
        "[turns]\nerror_turns_per_day = {}\n"
    )
    assert parsed.reason == "why"
    assert parsed.patch == {
        "result": {"schema": {"type": "object"}},
        "turns": {"error_turns_per_day": {}},
    }


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("[turns]\nerror_turns_per_day = 3\n", "reason"),
        ('reason = "x"\n', "changes no field"),
        ('reason = "x"\nkind = "pipeline"\n', "cannot change kind"),
        ('reason = "x"\ninstructions = "y"\n', "cannot change instructions"),
        ('reason = "x"\n[result]\nschema = "{no"\n', "JSON text"),
        ('reason = "x"\nwhen = 2026-01-01\n', "no JSON form"),
        ("reason = \n", "not valid TOML"),
    ],
)
def test_parse_core_refuses(text: str, problem: str) -> None:
    with pytest.raises(RequestInvalidError) as err:
        parse_core(text)
    assert problem in str(err.value)


def test_parse_operator_strips_the_reason_and_the_rendered_header() -> None:
    text = "Reason: clearer rules\n" + OPERATOR_HEADER + "Rule one.\n"
    parsed = parse_operator(text)
    assert parsed.reason == "clearer rules"
    assert parsed.text == "Rule one."
    with pytest.raises(RequestInvalidError, match="first line"):
        parse_operator("Rule one.\n")
    with pytest.raises(RequestInvalidError, match="no text"):
        parse_operator("Reason: x\n\n")


def test_parse_packages_accepts_specifiers_only() -> None:
    parsed = parse_packages(
        '[[package]]\nname = "Scikit_Learn"\nspecifier = ">= 1.5, <2"\n'
        'reason = "a model"\n'
    )
    assert [p.requirement for p in parsed.packages] == ["scikit-learn>=1.5,<2"]
    assert parsed.dropped == ()
    dropped = parse_packages(
        '[[package]]\nname = "rich"\nreason = "r"\n[tool.uv]\nindex-url = "x"\n'
    )
    assert dropped.dropped == ("tool",)
    for text, problem in [
        ('[tool.uv]\nindex-url = "x"\n', "at least one [[package]]"),
        ('[project]\nname = "x"\n', "[[package]] tables only"),
        ('[[package]]\nname = "pip"\nreason = "r"\n', "must not hold pip"),
        (
            '[[package]]\nname = "HAgent"\nspecifier = ">=99"\nreason = "r"\n',
            "hagent is the client library of the app",
        ),
        (
            '[[package]]\nname = "x"\nspecifier = "@ https://e.invalid/x.whl"\n'
            'reason = "r"\n',
            "no URL",
        ),
        (
            '[[package]]\nname = "x"\nspecifier = ">=1; os_name == \'nt\'"\n'
            'reason = "r"\n',
            "no marker",
        ),
        ('[[package]]\nname = "x"\nindex = "y"\nreason = "r"\n', "unknown keys"),
        ('[[package]]\nname = "x"\n', "reason"),
        (
            '[[package]]\nname = "x"\nreason = "r"\n'
            '[[package]]\nname = "X"\nreason = "r"\n',
            "twice",
        ),
    ]:
        with pytest.raises(RequestInvalidError) as err:
            parse_packages(text)
        assert problem in str(err.value), text


# ------------------------------------------------------------- the flag


async def test_flag_off_reads_no_request_and_the_routes_refuse(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create()
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    await rig.flag(False)
    result = await rig.commit(agent)
    assert result.sha is not None
    assert result.requests == ()
    assert await _rows(rig) == []
    await rig.service.idle()  # the notice runs in the background
    assert rig.notices == []
    assert rig.waker.decisions == []
    assert await rig.requests.scan() == 0
    status, data = await rig.call("GET", rig.url(agent))
    assert status == 409
    assert data["error"]["code"] == "code_agents_off"
    assert not [e for e in rig.events if e.topic == "code_requests"]


async def test_a_pipeline_agent_has_no_requests(rig: Rig) -> None:
    await rig.flag(True)
    status, data = await rig.call("POST", "/api/agents", {"definition": definition()})
    assert status == 201
    status, data = await rig.call("GET", f"/api/agents/{data['id']}/requests")
    assert status == 409
    assert data["error"]["code"] == "not_code_agent"


# ------------------------------------------------------------ core flow


async def test_an_approved_core_request_makes_a_version_and_an_operator_commit(  # noqa: PLR0915 - one flow
    rig: Rig,
) -> None:
    await rig.flag(True)
    agent = await rig.create()
    core_before = await rig.main_file(agent, "core.toml")
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    result = await rig.commit(agent)
    [entry] = result.requests
    assert entry["status"] == "pending"
    assert entry["path"] == "requests/core.toml"
    request_id = entry["id"]
    # Nothing changes before the approval.
    now = await rig.agent(agent.id)
    assert now.version == 1
    assert now.definition.turns.error_turns_per_day == 12
    assert await rig.main_file(agent, "core.toml") == core_before
    await rig.service.idle()  # the notice runs in the background
    [(tag, _title, message)] = rig.notices
    assert tag == request_id
    assert "Turns run out before the evening." in message
    # The preview shows the change of the field.
    status, data = await rig.call("GET", rig.url(agent, f"/{request_id}"))
    assert status == 200, data
    assert data["status"] == "pending"
    assert data["preview"]["version"] == 1
    assert data["preview"]["changes"] == [
        {"path": "turns.error_turns_per_day", "old": 12, "new": 100}
    ]
    status, data = await rig.call("GET", rig.url(agent))
    assert data["pending"] == 1
    # The approval.
    status, data = await rig.call(
        "POST",
        rig.url(agent, f"/{request_id}/approve"),
        {"base_version": 1, "note": "Fine."},
    )
    assert status == 200, data
    assert data["status"] == "approved"
    assert data["result_version"] == 2
    assert data["decision_commit"]
    now = await rig.agent(agent.id)
    assert now.version == 2
    assert now.definition.turns.error_turns_per_day == 100
    core = tomllib.loads((await rig.main_file(agent, "core.toml") or b"").decode())
    assert core["turns"]["error_turns_per_day"] == 100
    log = await _log(rig.git(agent))
    assert log[0] == ("operator", f"Decide the change request {request_id} (approved)")
    assert log[1] == ("operator", "Apply the agent definition version 2")
    # The decision file is in main and in the tree; the request file is gone.
    decision_path = f"requests/decisions/{request_id}.toml"
    decision = tomllib.loads(
        (await rig.main_file(agent, decision_path) or b"").decode()
    )
    assert decision["status"] == "approved"
    assert decision["note"] == "Fine."
    assert decision["definition_version"] == 2
    assert decision["edited"] is False
    assert (rig.tree(agent) / decision_path).is_file()
    assert await rig.main_file(agent, "requests/core.toml") is None
    assert not (rig.tree(agent) / "requests/core.toml").exists()
    # The decision starts a request_decision wake.
    [(agent_id, wake)] = rig.waker.decisions
    assert agent_id == agent.id
    assert wake["request_id"] == request_id
    assert wake["status"] == "approved"
    assert wake["file"] == decision_path
    # The next commit adds no request, and a second approval is refused.
    rig.write(agent, "knowledge/notes.md", "x\n")
    assert (await rig.commit(agent)).requests == ()
    status, data = await rig.call("POST", rig.url(agent, f"/{request_id}/approve"), {})
    assert status == 409
    assert data["error"]["code"] == "not_pending"


async def test_the_operator_edits_a_request_before_the_approval(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create()
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    [entry] = (await rig.commit(agent)).requests
    url = rig.url(agent, f"/{entry['id']}")
    status, data = await rig.call(
        "PUT", url, {"text": 'reason = "x"\nkind = "pipeline"\n'}
    )
    assert status == 422
    assert data["error"]["code"] == "request_invalid"
    edited = CORE_REQUEST.replace("100", "50")
    status, data = await rig.call("PUT", url, {"text": edited})
    assert status == 200, data
    assert data["edited"] == edited
    assert data["preview"]["changes"][0]["new"] == 50
    assert (await rig.agent(agent.id)).definition.turns.error_turns_per_day == 12
    status, data = await rig.call("POST", f"{url}/approve", {"base_version": 1})
    assert status == 200, data
    assert (await rig.agent(agent.id)).definition.turns.error_turns_per_day == 50
    path = f"requests/decisions/{entry['id']}.toml"
    decision = tomllib.loads((await rig.main_file(agent, path) or b"").decode())
    assert decision["edited"] is True
    assert decision["applied_text"] == edited
    assert rig.waker.decisions[0][1]["edited"] is True


async def test_an_approval_with_an_old_base_version_is_refused(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create()
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    [entry] = (await rig.commit(agent)).requests
    status, data = await rig.call(
        "POST", rig.url(agent, f"/{entry['id']}/approve"), {"base_version": 7}
    )
    assert status == 409
    assert data["error"]["code"] == "version_conflict"
    assert (await rig.agent(agent.id)).version == 1


async def test_a_rejection_writes_the_decision_and_changes_no_setting(
    rig: Rig,
) -> None:
    await rig.flag(True)
    agent = await rig.create()
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    [entry] = (await rig.commit(agent)).requests
    status, data = await rig.call(
        "POST", rig.url(agent, f"/{entry['id']}/reject"), {"note": "Not now."}
    )
    assert status == 200, data
    assert data["status"] == "rejected"
    now = await rig.agent(agent.id)
    assert now.version == 1
    path = f"requests/decisions/{entry['id']}.toml"
    decision = tomllib.loads((await rig.main_file(agent, path) or b"").decode())
    assert decision["status"] == "rejected"
    assert decision["note"] == "Not now."
    assert await rig.main_file(agent, "requests/core.toml") is None
    assert rig.waker.decisions[0][1]["status"] == "rejected"
    # The same request again is a new request.
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    [again] = (await rig.commit(agent)).requests
    assert again["status"] == "pending"
    assert again["id"] != entry["id"]


# ------------------------------------------------------- OPERATOR.md flow


async def test_an_operator_md_request_updates_the_instructions(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create(operator_instructions="Old rule.")
    # The agent copies the rendered file, with its header.
    rendered = (await rig.main_file(agent, "OPERATOR.md") or b"").decode()
    rig.write(
        agent,
        "requests/OPERATOR.md",
        "Reason: a second rule\n" + rendered + "New rule.\n",
    )
    [entry] = (await rig.commit(agent)).requests
    assert entry["status"] == "pending", entry
    status, data = await rig.call("GET", rig.url(agent, f"/{entry['id']}"))
    assert data["reason"] == "a second rule"
    assert data["preview"]["old_text"] == "Old rule."
    assert data["preview"]["new_text"] == "Old rule.\nNew rule."
    assert data["preview"]["diff"][2:] == ["@@ -1 +1,2 @@", " Old rule.", "+New rule."]
    status, data = await rig.call(
        "POST", rig.url(agent, f"/{entry['id']}/approve"), {"base_version": 1}
    )
    assert status == 200, data
    now = await rig.agent(agent.id)
    assert now.definition.operator_instructions == "Old rule.\nNew rule."
    text = (await rig.main_file(agent, "OPERATOR.md") or b"").decode()
    assert text.count("OPERATOR.md: the instructions of the operator") == 1
    assert text.endswith("Old rule.\nNew rule.\n")


# ------------------------------------------------- invalid and replaced


async def test_invalid_superseded_and_withdrawn_requests(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create()
    rig.write(agent, "requests/core.toml", 'reason = "x"\nkind = "pipeline"\n')
    [entry] = (await rig.commit(agent)).requests
    assert entry["status"] == "invalid"
    assert "cannot change kind" in entry["problems"]
    await rig.service.idle()  # the notice runs in the background
    assert rig.notices == []
    # The same file again adds nothing.
    rig.write(agent, "knowledge/a.md", "a\n")
    assert (await rig.commit(agent)).requests == ()
    # A valid request, then a changed one: the first is superseded.
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    [first] = (await rig.commit(agent)).requests
    rig.write(agent, "requests/core.toml", CORE_REQUEST.replace("100", "90"))
    [second] = (await rig.commit(agent)).requests
    _status, data = await rig.call("GET", rig.url(agent, f"/{first['id']}"))
    assert data["status"] == "superseded"
    await rig.service.idle()  # the notice runs in the background
    assert len(rig.notices) == 2
    # The agent removes the file: the request is withdrawn.
    (rig.tree(agent) / "requests/core.toml").unlink()
    [gone] = (await rig.commit(agent)).requests
    assert gone == {
        "id": second["id"],
        "path": "requests/core.toml",
        "status": "withdrawn",
    }
    _status, data = await rig.call("GET", rig.url(agent) + "?status=pending")
    assert data["requests"] == []
    assert rig.waker.decisions == []


async def test_a_package_request_is_stored_and_can_be_rejected(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create()
    rig.write(
        agent,
        "requests/packages.toml",
        '[[package]]\nname = "rich"\nspecifier = ">=13"\nreason = "tables"\n',
    )
    [entry] = (await rig.commit(agent)).requests
    assert entry["status"] == "pending"
    status, data = await rig.call("GET", rig.url(agent, f"/{entry['id']}"))
    assert data["preview"]["packages"] == [
        {"name": "rich", "specifier": ">=13", "reason": "tables"}
    ]
    before = await rig.main_file(agent, "env/pyproject.toml")
    # A package request needs no approval (TASK-66.9.2).
    status, data = await rig.call("POST", rig.url(agent, f"/{entry['id']}/approve"), {})
    assert status == 409
    assert data["error"]["code"] == "applies_without_approval"
    # This rig has no environment service: the request stays pending, and
    # the operator can still reject it.
    status, data = await rig.call(
        "POST", rig.url(agent, f"/{entry['id']}/reject"), {"note": "no"}
    )
    assert status == 200, data
    assert await rig.main_file(agent, "env/pyproject.toml") == before


async def test_the_start_scan_takes_a_request_of_main(rig: Rig) -> None:
    await rig.flag(True)
    agent = await rig.create()
    # A commit whose intake did not run (for example an app stop).
    hook = rig.repo.after_commit
    rig.repo.after_commit = None
    rig.write(agent, "requests/core.toml", CORE_REQUEST)
    assert (await rig.commit(agent)).requests == ()
    rig.repo.after_commit = hook
    assert await rig.requests.scan() == 1
    assert await rig.requests.scan() == 0
    _status, data = await rig.call("GET", rig.url(agent))
    assert [r["status"] for r in data["requests"]] == ["pending"]


# ------------------------------------------------ hostile links (5.4)


def _git(git_dir: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(  # noqa: S603 - fixed git arguments
        [GIT, f"--git-dir={git_dir}", *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    ).stdout.strip()


async def test_hostile_links_never_bring_an_outside_file_into_a_request(
    rig: Rig, tmp_path: Path
) -> None:
    await rig.flag(True)
    agent = await rig.create()
    tree = rig.tree(agent)
    outside = tmp_path / "outside.toml"
    outside.write_text(
        f'reason = "{MARKER}"\n[turns]\nerror_turns_per_day = 1\n'
        f'[[package]]\nname = "x"\nreason = "{MARKER}"\n'
    )
    (tree / "requests").mkdir(exist_ok=True)
    (tree / "requests/core.toml").symlink_to(outside)
    os.link(outside, tree / "requests/packages.toml")
    # The agent commit refuses both entries.
    with pytest.raises(AgentGitError) as err:
        await rig.commit(agent)
    assert err.value.code == "refused_files"
    assert MARKER not in str(err.value)
    head = await rig.git(agent).head()
    assert head is not None
    assert await rig.service.intake(agent.id, head) == []
    # main holds a symlink to the outside file (as if git wrote it).
    git_dir = rig.repo.paths(agent.id).git_dir
    blob = subprocess.run(  # noqa: S603, ASYNC221 - fixed git arguments, a test
        [GIT, f"--git-dir={git_dir}", "hash-object", "-w", "--stdin"],
        input=str(outside),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    index = {"GIT_INDEX_FILE": str(tmp_path / "index")}
    _git(git_dir, "read-tree", BRANCH_REF, env=index)
    _git(
        git_dir,
        "update-index",
        "--add",
        "--cacheinfo",
        f"120000,{blob},requests/core.toml",
        env=index,
    )
    new_tree = _git(git_dir, "write-tree", env=index)
    commit = _git(
        git_dir,
        "-c",
        "user.name=x",
        "-c",
        "user.email=x@x.invalid",
        "commit-tree",
        new_tree,
        "-p",
        head,
        "-m",
        "link",
    )
    _git(git_dir, "update-ref", BRANCH_REF, commit, head)
    [entry] = await rig.service.intake(agent.id, commit)
    assert entry["status"] == "invalid"
    assert "not a regular file" in entry["problems"]
    # The outside text is nowhere: rows, routes, notices and wakes.
    assert MARKER not in json.dumps(await _rows(rig), default=str)
    _status, data = await rig.call("GET", rig.url(agent))
    assert MARKER not in json.dumps(data)
    for row in data["requests"]:
        _status, one = await rig.call("GET", rig.url(agent, f"/{row['id']}"))
        assert MARKER not in json.dumps(one)
    assert MARKER not in json.dumps(rig.notices)
    assert MARKER not in json.dumps(rig.waker.decisions)
    assert outside.read_text().count(MARKER) == 2
