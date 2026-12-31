"""TASK-300: the config files of HA for a machine agent (design-machine section
5.20).

The test plays the agent over its UNIX socket and the operator over the
management API. ``FakeConfigFiles`` plays the integration. The safety rules:

- A call without the right never reaches HA.
- Each write needs the approval of a person for exactly the content that the
  card showed. No right and no setting replaces it.
- A write goes over the old content that the person saw, or it does not happen.
- No log line and no audit row holds the content.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition, HATools, Tools
from hagent_app.ha.config_files import LinkState, digest
from hagent_app.machine.file_decisions import RELEASE_AFTER
from helpers.config_files import HEAT, SCRIPTS
from helpers.wait import wait_until
from test_machine_requests import KITCHEN, REASON, Env, env

__all__ = ["env"]

SECRET = "code-4711-private"
PATH = "packages/heat.yaml"
ODD = "packages/a\u00a0b.yaml"
NEW = f"{HEAT}    icon: mdi:fire\n# {SECRET}\n"


async def _agent(env: Env, right: bool = True, **ha: Any) -> Agent:
    return await env.agent(ha or KITCHEN, tools__config_files=right)


def file(path: str = PATH, old: str | None = HEAT, new: str | None = NEW) -> Any:
    return {"path": path, "base": digest(old), "content": new}


async def _ask(env: Env, agent: Agent, *files: Any, **more: Any) -> tuple[int, Any]:
    body = {"files": list(files) or [file()], "reason": REASON, **more}
    return await env.call(agent, "POST", "/config-files/changes", body)


async def _approve(env: Env, agent: Agent, request: Any, **body: Any) -> Any:
    body.setdefault("digest", request["change"]["digest"])
    return await env.manage(agent, "POST", f"/requests/{request['id']}/approve", body)


async def _undo(env: Env, agent: Agent, decided: Any) -> tuple[int, Any]:
    body = {"decided_at": decided["decision"]["at"]}
    return await env.manage(agent, "POST", f"/requests/{decided['id']}/undo", body)


async def _activate(env: Env, agent: Agent, request: Any, **body: Any) -> Any:
    return await env.manage(agent, "POST", f"/requests/{request['id']}/activate", body)


async def _get(env: Env, agent: Agent, request: Any) -> Any:
    _, found = await env.call(agent, "GET", f"/requests/{request['id']}")
    return found


async def _wakes(env: Env, agent: Agent) -> list[dict[str, Any]]:
    _, body = await env.call(agent, "GET", "/inbox")
    events = [i["data"] for i in body["items"] if i["kind"] == "wake"]
    return [e for e in events if str(e.get("event")).startswith("file_change")]


async def _audit(env: Env, agent: Agent) -> list[tuple[str, str, str]]:
    rows = await env.h.audit.entries(agent.id)
    return [(r.tool, r.decision, r.status) for r in reversed(rows)]


# ---------------------------------------------------------------- the right


def test_the_right_is_off_by_default_and_admin_does_not_have_it() -> None:
    assert Tools().config_files is False
    assert Tools(ha=HATools(admin=True)).enabled("config_files") is False
    # No other field of the definition is about config files: no setting writes
    # with no question.
    defs = AgentDefinition.model_json_schema()["$defs"]
    named = {
        (name, field)
        for name, model in defs.items()
        for field in model.get("properties", {})
        if "file" in field and "config" in field
    }
    assert named == {("Tools", "config_files")}


async def test_without_the_right_no_call_reaches_ha(env: Env) -> None:
    agent = await _agent(env, right=False, admin=True)
    calls = [
        ("GET", "/config-files", None),
        ("GET", f"/config-files/{PATH}", None),
        ("POST", "/config-files/changes", {"files": [file()], "reason": REASON}),
    ]
    for method, path, body in calls:
        status, found = await env.call(agent, method, path, body)
        assert (status, found["error"]["code"]) == (403, "scope_denied"), path
    assert env.files.calls == []
    assert [d for _, d, _ in await _audit(env, agent)] == ["denied"] * 3
    assert await env.db("SELECT * FROM machine_requests") == []


async def test_a_person_gives_the_right(env: Env) -> None:
    agent = await _agent(env, right=False)
    body = {"kind": "config_files", "reason": REASON}
    status, asked = await env.call(agent, "POST", "/requests", body)
    assert (status, asked["config_files"]) == (201, True)
    status, _ = await env.decide(agent, asked, "approve")
    assert status == 200
    assert (await env.current(agent)).definition.tools.config_files
    status, _ = await env.call(agent, "GET", "/config-files")
    assert status == 200
    # The approval gave no change.
    assert env.files.ops("write") == []


async def test_a_lost_right_stops_a_proposal_during_the_check(env: Env) -> None:
    agent = await _agent(env)
    _, older = await _ask(env, agent, file("a.yaml", None, "a: 1\n"))
    env.files.gate = asyncio.Event()
    task = asyncio.create_task(_ask(env, agent))
    await wait_until(lambda: len(env.files.ops("check")) == 2)
    current = await env.current(agent)
    data = current.definition.to_data()
    data["tools"]["config_files"] = False
    await env.h.agents.update(
        agent.id, AgentDefinition.model_validate(data, strict=False), current.version
    )
    env.files.gate.set()
    status, found = await task
    assert (status, found["error"]["code"]) == (403, "scope_denied")
    assert len(await env.db("SELECT * FROM machine_requests")) == 1
    # A person can still approve what the agent proposed before.
    env.files.gate = None
    assert (await _approve(env, agent, older))[0] == 200


# ----------------------------------------------------------------- the read


async def test_read(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    env.files.files[PATH] = NEW
    # The integration shows closed files: the app does not trust it.
    env.files.files |= {"secrets.yaml": "x", ".storage/auth": "x"}
    agent = await _agent(env)
    _, found = await env.call(agent, "GET", "/config-files")
    rows = {f["path"]: (f["read_only"], f["ha_writes"]) for f in found["files"]}
    assert rows == {
        "automations.yaml": (True, True),
        "configuration.yaml": (False, False),
        PATH: (False, False),
        "scripts.yaml": (False, True),
    }
    status, one = await env.call(agent, "GET", f"/config-files/{PATH}")
    assert status == 200
    assert (one["content"], one["digest"]) == (NEW, digest(NEW))
    status, _ = await env.call(agent, "GET", "/config-files/packages/none.yaml")
    assert status == 404
    rows_of_audit = await env.db("SELECT request, error FROM tool_audit")
    assert SECRET not in str([tuple(r) for r in rows_of_audit])
    assert SECRET not in caplog.text


async def test_a_closed_path_never_reaches_ha(env: Env) -> None:
    """All rules are in docs/config-file-rules.json. These are the routes."""
    agent = await _agent(env)
    for path in (
        "packages/secrets.yaml",
        ".storage/auth.yaml",
        "home-assistant.log",
        "packages/%2e%2e/secrets.yaml",
        "packages%2f..%2f..%2fetc%2fpasswd",
        "%2fetc%2fpasswd",
    ):
        # The client must send the path as it is.
        code, _ = await _raw(env, agent, f"/config-files/{path}")
        assert code in {400, 403, 404}, path
        plain = path.replace("%2e", ".").replace("%2f", "/")
        code, found = await _ask(env, agent, file(plain, None, "a: 1\n"))
        assert code in {400, 403}, found
    assert env.files.calls == []


async def _raw(env: Env, agent: Agent, path: str) -> tuple[int, bytes]:
    sock = env.root / "channels" / f"hagent-{agent.id}" / "hagent.sock"
    reader, writer = await asyncio.open_unix_connection(str(sock))
    head = f"GET {path} HTTP/1.1\r\nHost: hagent\r\nConnection: close\r\n\r\n"
    writer.write(head.encode())
    data = await reader.read()
    writer.close()
    return int(data.split()[1]), data


async def test_no_call_reaches_a_closed_link(env: Env) -> None:
    """No link, an old integration, and the option of HA that is off."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.calls.clear()
    for state, words in (
        (LinkState(), "is not connected"),
        (LinkState(connected=True), "must update the hagent integration"),
        (LinkState(True, True, False, "b"), "Devices & services > hagent > Configure"),
    ):
        env.files.state = state
        status, found = await env.call(agent, "GET", f"/config-files/{PATH}")
        assert (status, found["error"]["code"]) == (503, "ha_unavailable")
        assert words in found["error"]["message"]
        _, listed = await env.manage(agent, "GET", "/requests")
        assert words in listed["requests"][0]["change"]["link_problem"]
        assert (await _approve(env, agent, asked))[0] == 503
    assert env.files.calls == []
    assert (await _get(env, agent, asked))["state"] == "open"


# ------------------------------------------------------------- the proposal


async def test_a_person_sees_the_change_and_approves_it(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    agent = await _agent(env)
    script = "goodnight:\n  sequence:\n    - action: shell_command.x\n"
    files = [
        file(),
        file("scripts.yaml", SCRIPTS, script),
        file(ODD, None, "mqtt:\n  password: hunter2\n"),
        file("configuration.yaml", "default_config:\n", None),
    ]
    status, asked = await _ask(env, agent, *files)
    assert status == 201
    assert (asked["kind"], asked["state"]) == ("file_change", "open")
    change = asked["change"]
    assert [(f["path"], f["action"], f["ha_writes"]) for f in change["files"]] == [
        ("configuration.yaml", "delete", False),
        (ODD, "add", False),
        (PATH, "edit", False),
        ("scripts.yaml", "edit", True),
    ]
    assert change["reload"] == ["input_boolean.reload"]
    assert (change["writing"], change["problem"]) == (False, None)
    assert env.files.ops("write") == []
    # The same change again is the same request, with no new check.
    assert (await _ask(env, agent, *files[::-1]))[1]["id"] == asked["id"]
    assert len(env.files.ops("check")) == 1

    _, listed = await env.manage(agent, "GET", "/requests")
    card = listed["requests"][0]
    assert card["reason"] == REASON
    assert card["change"]["right_off"] is False
    assert card["change"]["link_problem"] is None
    _, shown = await env.manage(agent, "GET", f"/requests/{asked['id']}/content")
    assert shown["digest"] == change["digest"]
    # The card finds a file by its path. The name shows each character.
    names = {f["path"]: f["name"] for f in shown["files"]}
    assert names[ODD] == "packages/a[U+00A0]b.yaml"
    lines = {f["path"]: f["diff"] for f in shown["files"]}
    assert [(x["mark"], x["text"]) for x in lines[PATH]][-2:] == [
        ("+", "    icon: mdi:fire"),
        ("+", f"# {SECRET}"),
    ]
    assert [x["warnings"] for x in lines[ODD]] == [[], ["secret"]]
    assert lines["scripts.yaml"][-1]["warnings"] == ["runs"]
    assert {x["mark"] for x in lines["configuration.yaml"]} == {"-"}

    status, done = await _approve(env, agent, asked, note="Good")
    assert (status, done["state"]) == (200, "approved")
    assert env.files.files == {
        PATH: NEW,
        ODD: "mqtt:\n  password: hunter2\n",
        "scripts.yaml": script,
        "automations.yaml": "[]\n",
    }
    # HA reloaded nothing. The card and the agent see what is not active yet.
    assert env.ha_calls() == []
    assert (done["change"]["active"], done["change"]["reload"]) == (
        False,
        ["input_boolean.reload"],
    )
    (item,) = await env.items(agent)
    assert item["data"]["decision"] == "approved"
    assert (item["data"]["active"], item["data"]["reload"]) == (
        False,
        ["input_boolean.reload"],
    )
    assert (await _audit(env, agent))[-1] == ("config_files.change", "allowed", "ok")
    audit = await env.db("SELECT * FROM tool_audit")
    requests = await env.call(agent, "GET", "/requests?state=all")
    for text in (str([tuple(r) for r in audit]), str(requests), caplog.text):
        assert SECRET not in text
        assert "hunter2" not in text


async def test_a_bad_proposal(env: Env) -> None:
    agent = await _agent(env)
    big, tag = "#" * 400_000, "a: !env_var EXAMPLE x\n"
    many = [f"p{n}.yaml" for n in range(3)]
    env.files.files |= {"env.yaml": tag, **dict.fromkeys(many, big)}
    cases: list[tuple[Any, int]] = [
        ("x", 400),
        ([{"path": PATH, "content": "a: 1"}], 400),
        ([{**file(), "force": True}], 400),
        ([file(PATH, None, None)], 400),
        ([file(PATH, HEAT, " \n")], 400),
        ([file(), file()], 400),
        ([file("automations.yaml", "[]\n", "[1]\n")], 403),
        ([file("a.yaml", None, "a: !include /etc/passwd\n")], 400),
        ([file(PATH, HEAT, HEAT)], 409),
        ([file(PATH, "other\n", NEW)], 409),
        ([file(f"q{n}.yaml", None, "a: 1") for n in range(21)], 400),
        ([file(f"q{n}.yaml", None, big) for n in range(3)], 413),
        # The rules would refuse the undo of these two.
        ([file(name, big, None) for name in many], 413),
        ([file("env.yaml", tag, None)], 400),
    ]
    for files, status in cases:
        body = {"files": files, "reason": REASON}
        code, found = await env.call(agent, "POST", "/config-files/changes", body)
        assert code == status, found
    env.files.invalid = "Invalid config for 'input_boolean'"
    status, found = await _ask(env, agent)
    assert (status, found["error"]["message"]) == (400, env.files.invalid)
    assert await env.db("SELECT * FROM machine_requests") == []
    assert env.files.ops("write") == []


# ------------------------------------------------------------- the approval


async def test_the_approval_names_the_content_that_the_person_saw(env: Env) -> None:
    agent = await _agent(env)
    _, first = await _ask(env, agent)
    _, second = await _ask(env, agent, file(PATH, HEAT, "b: 2\n"))
    assert second["id"] != first["id"]
    for wrong in ("0" * 64, second["change"]["digest"], digest(NEW)):
        assert (await _approve(env, agent, first, digest=wrong))[0] == 409
    path = f"/requests/{first['id']}/approve"
    more = {"digest": first["change"]["digest"], "force": True}
    for body in ({}, {"digest": 1}, {"base_version": 1}, more):
        assert (await env.manage(agent, "POST", path, body))[0] == 400
    assert env.files.ops("write") == []
    # The stored content does not match the digests: nothing goes to HA.
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_request_files SET new = 'c: 3' WHERE request_id = ?",
            (first["id"][4:],),
        )
    )
    assert (await _approve(env, agent, first))[0] == 409
    assert env.files.ops("write") == []
    # An approval gives no right for the next change.
    assert (await _approve(env, agent, second))[0] == 200
    _, third = await _ask(env, agent, file(PATH, "b: 2\n", HEAT))
    assert third["state"] == "open"
    assert (await _approve(env, agent, second))[0] == 409
    assert len(env.files.ops("write")) == 1


async def test_nobody_but_a_person_decides(env: Env) -> None:
    """The agent, and another agent that sends the same change, cannot approve or
    change the open request."""
    agent, other = await _agent(env), await _agent(env)
    _, asked = await _ask(env, agent)
    _, twin = await _ask(env, other)
    assert twin["id"] != asked["id"]
    ident, body = asked["id"], {"digest": asked["change"]["digest"]}
    for who in (agent, other):
        for path in (
            f"/requests/{ident}/approve",
            f"/requests/{ident}/activate",
            f"/config-files/changes/{ident}/approve",
            f"/api/agents/{agent.id}/machine/requests/{ident}/approve",
        ):
            status, _ = await env.call(who, "POST", path, body)
            assert status in {404, 405, 501}, path
    assert (await env.call(other, "GET", f"/requests/{ident}"))[0] == 404
    assert (await env.call(other, "DELETE", f"/requests/{ident}"))[0] == 404
    # The management API reaches a request only through its own agent.
    assert (await _approve(env, other, asked))[0] == 404
    again = await _get(env, agent, asked)
    assert again == asked
    assert env.files.ops("write") == []
    # The approval of the one leaves the other one open, and it is too late then.
    assert (await _approve(env, other, twin))[0] == 200
    assert (await _get(env, agent, asked))["state"] == "open"
    assert (await _approve(env, agent, asked))[0] == 409
    assert len(env.files.results) == 2


async def test_a_refused_write(env: Env) -> None:
    """The configuration got worse, or a file changed, after the proposal. The person
    and the agent read why. A later approval can work."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.invalid = "Invalid config at line 4"
    assert (await _approve(env, agent, asked))[0] == 400
    env.files.invalid = None
    env.files.files[PATH] = "other: 1\n"
    status, found = await _approve(env, agent, asked)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert env.files.files[PATH] == "other: 1\n"
    now = await _get(env, agent, asked)
    assert (now["state"], now["change"]["writing"]) == ("open", False)
    assert now["change"]["problem"]["message"] == found["error"]["message"]
    one, two = await _wakes(env, agent)
    assert "line 4" in one["message"]
    assert (two["event"], two["code"]) == ("file_change_refused", "conflict")
    env.files.files[PATH] = HEAT
    status, done = await _approve(env, agent, asked)
    assert (status, done["change"]["problem"]) == (200, None)


# ------------------------------------------------- a write with no answer


@pytest.mark.parametrize(
    ("undo", "lose", "boot", "state", "active"),
    [
        (False, "before", "boot-1", "open", None),
        # HA started again after the write, so it uses the files.
        (False, "after", "boot-1", "approved", True),
        (True, "after", "boot-1", "revoked", True),
        # HA ended a cut write at its start. It read the files before that.
        (False, "after", "boot-2", "approved", False),
    ],
)
async def test_a_lost_answer(  # noqa: PLR0913, PLR0917
    env: Env, undo: bool, lose: str, boot: str, state: str, active: bool | None
) -> None:
    """The app asks for the result until it knows it. It never writes again."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    if undo:
        _, asked = await _approve(env, agent, asked)
    env.files.lose = lose
    status, _ = await (_undo if undo else _approve)(env, agent, asked)
    assert status == 503
    assert (await _get(env, agent, asked))["change"]["writing"] is True
    changes = env.machine.config_files
    assert changes is not None
    # HA is away, then it comes back after a new start.
    env.files.state = LinkState()
    assert await changes.settle() == 0
    env.files.state = LinkState(True, True, True, "boot-2")
    for result in env.files.results.values():
        result["written_at_boot"] = boot
    assert await changes.settle() == 1
    ended = await _get(env, agent, asked)
    assert (ended["state"], ended["change"]["writing"]) == (state, False)
    assert ended["change"]["active"] is active
    old = undo or lose == "before"
    assert env.files.files[PATH] == (HEAT if old else NEW)
    assert len(env.files.ops("write")) == 1 + undo


async def test_a_write_with_no_known_end(env: Env) -> None:
    """The disk of HA refuses a step after the files changed. Nobody may say that
    nothing is written, and no other write starts."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    _, other = await _ask(env, agent, file("new.yaml", None, "a: 1\n"))
    env.files.pending = True
    status, found = await _approve(env, agent, asked)
    assert (status, found["error"]["code"]) == (503, "ha_unavailable")
    changes = env.machine.config_files
    assert changes is not None
    assert await changes.settle() == 0
    waiting = await _get(env, agent, asked)
    assert (waiting["state"], waiting["change"]["writing"]) == ("open", True)
    assert waiting["change"]["problem"] is None
    assert (await _approve(env, agent, other))[0] == 409
    # A person cannot end the wait either: HA answers, and the journal is open.
    env.clock.shift = RELEASE_AFTER + timedelta(seconds=1)
    body = {"operation": waiting["change"]["operation"]}
    path = f"/requests/{asked['id']}/release"
    status, found = await env.manage(agent, "POST", path, body)
    assert (status, found["error"]["code"]) == (409, "conflict")
    env.files.pending = False
    assert await changes.settle() == 1
    assert (await _get(env, agent, asked))["state"] == "approved"
    assert len(env.files.ops("write")) == 1


async def test_a_person_ends_the_wait(env: Env) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.lose = "before"
    await _approve(env, agent, asked)
    operation = (await _get(env, agent, asked))["change"]["operation"]
    env.files.state = LinkState()
    path = f"/requests/{asked['id']}/release"
    assert (await env.manage(agent, "POST", path, {"operation": operation}))[0] == 409
    env.clock.shift = RELEASE_AFTER + timedelta(seconds=1)
    assert (await env.manage(agent, "POST", path, {"operation": "x"}))[0] == 409
    status, found = await env.manage(agent, "POST", path, {"operation": operation})
    assert (status, found["change"]["writing"]) == (200, False)
    assert found["state"] == "open"


async def test_no_write_without_an_audit_row(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)

    async def fails(*_args: Any, **_kwargs: Any) -> int:
        raise sqlite3.OperationalError

    monkeypatch.setattr(env.h.audit, "begin", fails)
    assert (await _approve(env, agent, asked))[0] == 502
    assert env.files.ops("write") == []
    assert (await _get(env, agent, asked))["change"]["writing"] is False


# ---------------------------------------------------- reload, restart, undo


async def test_a_person_reloads_and_restarts(env: Env) -> None:
    """A write starts nothing. The restart needs its own confirmation."""
    env.files.needs = {**env.files.needs, "restart": ["mqtt"]}
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    assert (await _activate(env, agent, asked, action="reload"))[0] == 409
    await _approve(env, agent, asked)
    for body in (
        {"action": "restart"},
        {"action": "restart", "confirm": "yes"},
        {"action": "homeassistant.stop", "confirm": True},
    ):
        assert (await _activate(env, agent, asked, **body))[0] == 400
    assert env.ha_calls() == []
    status, found = await _activate(env, agent, asked, action="reload")
    assert (status, found["change"]["active"]) == (200, False)
    status, _ = await _activate(env, agent, asked, action="restart", confirm=True)
    assert status == 200
    assert [(c["domain"], c["service"]) for c in env.ha_calls()] == [
        ("input_boolean", "reload"),
        ("homeassistant", "restart"),
    ]
    changes = env.machine.config_files
    assert changes is not None
    for boot, active in (("boot-1", False), ("boot-2", True)):
        env.files.state = LinkState(True, True, True, boot)
        await changes.settle()
        assert (await _get(env, agent, asked))["change"]["active"] is active


async def test_undo(env: Env) -> None:
    agent = await _agent(env)
    before = dict(env.files.files)
    files = [
        file(),
        file("packages/new.yaml", None, "a: 1\n"),
        file("scripts.yaml", SCRIPTS, None),
    ]
    _, asked = await _ask(env, agent, *files)
    _, done = await _approve(env, agent, asked)
    assert env.files.files != before
    # A later edit stops the undo, and stays.
    written, env.files.files[PATH] = env.files.files[PATH], "edited: 1\n"
    assert (await _undo(env, agent, done))[0] == 409
    assert env.files.files[PATH] == "edited: 1\n"
    env.files.files[PATH] = written
    status, undone = await _undo(env, agent, done)
    assert (status, undone["state"]) == (200, "revoked")
    assert env.files.files == before
    # The undo also needs a reload.
    assert undone["change"]["active"] is False
    (wake,) = await _wakes(env, agent)
    assert wake["event"] == "file_change_undone"
    assert (await _undo(env, agent, done))[0] == 409


async def test_a_change_with_no_undo(env: Env) -> None:
    """A repair. The approval names this state too: when it changes, a person decides
    again."""
    agent = await _agent(env)
    env.files.no_undo = "an undo would bring this problem back: a"
    _, asked = await _ask(env, agent)
    assert asked["change"]["no_undo"] == env.files.no_undo
    env.files.no_undo = "an undo would bring this problem back: b"
    status, found = await _approve(env, agent, asked)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert env.files.files[PATH] == HEAT
    # The agent can do nothing about it, so it hears nothing.
    assert await _wakes(env, agent) == []
    again = await _get(env, agent, asked)
    assert (again["state"], again["change"]["no_undo"]) == ("open", env.files.no_undo)
    # The approval of before does not count.
    assert (await _approve(env, agent, asked))[0] == 409
    assert len(env.files.ops("write")) == 1
    status, decided = await _approve(env, agent, again)
    assert (status, decided["state"]) == (200, "approved")
    status, found = await _undo(env, agent, decided)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert "has no undo" in found["error"]["message"]
    assert len(env.files.ops("write")) == 2
