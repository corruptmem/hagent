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
from hagent_app.machine import file_decisions
from hagent_app.machine.file_decisions import RELEASE_AFTER
from helpers.config_files import HEAT, SCRIPTS
from helpers.wait import wait_until
from test_machine_requests import KITCHEN, REASON, Env, env

__all__ = ["env"]

SECRET = "code-4711-private"
PATH = "packages/heat.yaml"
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


@pytest.mark.parametrize("ha", [{"admin": True}, {"control": {"all": True}}])
async def test_without_the_right_no_call_reaches_ha(env: Env, ha: Any) -> None:
    agent = await _agent(env, right=False, **ha)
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
    env.files.gate = asyncio.Event()
    task = asyncio.create_task(_ask(env, agent))
    await wait_until(lambda: bool(env.files.ops("check")))
    current = await env.current(agent)
    data = current.definition.to_data()
    data["tools"]["config_files"] = False
    await env.h.agents.update(
        agent.id, AgentDefinition.model_validate(data, strict=False), current.version
    )
    env.files.gate.set()
    status, found = await task
    assert (status, found["error"]["code"]) == (403, "scope_denied")
    assert await env.db("SELECT * FROM machine_requests") == []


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


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("secrets.yaml", 403),
        ("packages/secrets.yaml", 403),
        (".storage/auth.yaml", 403),
        ("custom_components/x/services.yaml", 403),
        ("home-assistant_v2.db", 403),
        ("home-assistant.log", 403),
        ("backups/a.yaml", 403),
        ("packages/%2e%2e/secrets.yaml", 400),
        ("%2e%2e/x.yaml", 400),
        ("packages%2f..%2f..%2fetc%2fpasswd", 400),
        ("%2fetc%2fpasswd", 400),
    ],
)
async def test_a_closed_path_never_reaches_ha(env: Env, path: str, status: int) -> None:
    agent = await _agent(env)
    # The client must send the path as it is.
    code, _ = await _raw(env, agent, f"/config-files/{path}")
    assert code in {status, 404}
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


@pytest.mark.parametrize(
    ("state", "words"),
    [
        (LinkState(), "is not connected"),
        (LinkState(connected=True), "must update the hagent integration"),
        (
            LinkState(True, True, False, "b"),
            "Settings > Devices & services > hagent > Configure",
        ),
    ],
)
async def test_the_message_says_what_a_person_must_do(
    env: Env, state: LinkState, words: str
) -> None:
    """No link, an old integration, and the option of HA that is off."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.calls.clear()
    env.files.state = state
    new = {"files": [file("x.yaml", None, "a: 1")], "reason": "x"}
    for method, path, body in (
        ("GET", "/config-files", None),
        ("GET", f"/config-files/{PATH}", None),
        ("POST", "/config-files/changes", new),
    ):
        status, found = await env.call(agent, method, path, body)
        assert (status, found["error"]["code"]) == (503, "ha_unavailable")
        assert words in found["error"]["message"]
    _, listed = await env.manage(agent, "GET", "/requests")
    assert words in listed["requests"][0]["change"]["link_problem"]
    status, found = await _approve(env, agent, asked)
    assert status == 503
    assert words in found["error"]["message"]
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
        file("packages/new.yaml", None, "mqtt:\n  password: hunter2\n"),
        file("configuration.yaml", "default_config:\n", None),
    ]
    status, asked = await _ask(env, agent, *files)
    assert status == 201
    assert (asked["kind"], asked["state"]) == ("file_change", "open")
    change = asked["change"]
    assert [(f["path"], f["action"], f["ha_writes"]) for f in change["files"]] == [
        ("configuration.yaml", "delete", False),
        (PATH, "edit", False),
        ("packages/new.yaml", "add", False),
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
    title = "Config file request: change 4 config files of Home Assistant"
    assert card["title"] == title
    assert card["reason"] == REASON
    assert card["change"]["right_off"] is False
    assert card["change"]["link_problem"] is None
    _, shown = await env.manage(agent, "GET", f"/requests/{asked['id']}/content")
    assert shown["digest"] == change["digest"]
    lines = {f["path"]: f["diff"] for f in shown["files"]}
    assert [(x["mark"], x["text"]) for x in lines[PATH]][-2:] == [
        ("+", "    icon: mdi:fire"),
        ("+", f"# {SECRET}"),
    ]
    assert [x["warnings"] for x in lines["packages/new.yaml"]] == [[], ["secret"]]
    assert lines["scripts.yaml"][-1]["warnings"] == ["runs"]
    assert {x["mark"] for x in lines["configuration.yaml"]} == {"-"}

    status, done = await _approve(env, agent, asked, note="Good")
    assert (status, done["state"]) == (200, "approved")
    assert env.files.files == {
        PATH: NEW,
        "packages/new.yaml": "mqtt:\n  password: hunter2\n",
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
    assert await _audit(env, agent) == [
        ("config_files.propose", "allowed", "ok"),
        ("config_files.propose", "allowed", "ok"),
        ("config_files.change", "allowed", "ok"),
    ]
    audit = await env.db("SELECT * FROM tool_audit")
    requests = await env.call(agent, "GET", "/requests?state=all")
    for text in (str([tuple(r) for r in audit]), str(requests), caplog.text):
        assert SECRET not in text
        assert "hunter2" not in text


@pytest.mark.parametrize(
    ("files", "status"),
    [
        ([], 400),
        ("x", 400),
        ([{"path": PATH, "content": "a: 1"}], 400),
        ([{**file(), "force": True}], 400),
        ([file(PATH, None, None)], 400),
        ([file(PATH, HEAT, " \n")], 400),
        ([file(), file()], 400),
        ([file("automations.yaml", "[]\n", "[1]\n")], 403),
        ([file(PATH, HEAT, "a: [\n")], 400),
        ([file("a.yaml", None, "a: !include /etc/passwd\n")], 400),
        ([file(PATH, HEAT, "a: !include ../secrets.yaml\n")], 400),
        ([file("a.yaml", None, "a: !env_var SUPERVISOR_TOKEN\n")], 400),
        ([file(PATH, HEAT, HEAT)], 409),
        ([file(PATH, "other\n", NEW)], 409),
        ([file(f"p{n}.yaml", None, "a: 1") for n in range(21)], 400),
        ([file("a.yaml", None, "#" * 600_000)], 413),
        ([file(f"p{n}.yaml", None, "#" * 400_000) for n in range(3)], 413),
    ],
)
async def test_a_bad_proposal(env: Env, files: Any, status: int) -> None:
    agent = await _agent(env)
    body = {"files": files, "reason": REASON}
    code, found = await env.call(agent, "POST", "/config-files/changes", body)
    assert code == status, found
    assert await env.db("SELECT * FROM machine_requests") == []
    assert env.files.ops("write") == []


async def test_the_agent_reads_the_error_of_ha(env: Env) -> None:
    agent = await _agent(env)
    env.files.invalid = "Invalid config for 'input_boolean'"
    status, found = await _ask(env, agent)
    assert (status, found["error"]["code"]) == (400, "bad_request")
    assert "Invalid config for 'input_boolean'" in found["error"]["message"]


# ------------------------------------------------------------- the approval


async def test_the_approval_names_the_content_that_the_person_saw(env: Env) -> None:
    agent = await _agent(env)
    _, first = await _ask(env, agent)
    _, second = await _ask(env, agent, file(PATH, HEAT, "b: 2\n"))
    assert second["id"] != first["id"]
    for wrong in ("0" * 64, second["change"]["digest"], digest(NEW)):
        assert (await _approve(env, agent, first, digest=wrong))[0] == 409
    for body in ({}, {"digest": ""}, {"digest": 1}, {"base_version": 1}):
        path = f"/requests/{first['id']}/approve"
        assert (await env.manage(agent, "POST", path, body))[0] == 400
    more = {"digest": first["change"]["digest"], "force": True}
    path = f"/requests/{first['id']}/approve"
    assert (await env.manage(agent, "POST", path, more))[0] == 400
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


async def test_one_approval_is_for_one_change(env: Env) -> None:
    """An approval and an undo give no right for the next change."""
    agent = await _agent(env)
    _, first = await _ask(env, agent)
    assert (await _approve(env, agent, first))[0] == 200
    _, second = await _ask(env, agent, file(PATH, NEW, HEAT))
    assert second["state"] == "open"
    assert len(env.files.ops("write")) == 1
    assert (await _approve(env, agent, first))[0] == 409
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


async def test_a_file_that_changed_stops_the_approval(env: Env) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.files[PATH] = "other: 1\n"
    status, found = await _approve(env, agent, asked)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert "hagent wrote nothing" in found["error"]["message"]
    assert env.files.files[PATH] == "other: 1\n"
    now = await _get(env, agent, asked)
    assert (now["state"], now["change"]["writing"]) == ("open", False)
    assert now["change"]["problem"]["code"] == "conflict"
    (wake,) = await _wakes(env, agent)
    assert (wake["event"], wake["code"]) == ("file_change_refused", "conflict")


async def test_an_invalid_change_does_not_stay(env: Env) -> None:
    """The configuration got worse after the proposal. The person and the agent
    read the error of HA."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.invalid = "Invalid config for 'input_boolean' at line 4"
    status, found = await _approve(env, agent, asked)
    assert (status, found["error"]["code"]) == (400, "bad_request")
    assert "at line 4" in found["error"]["message"]
    assert env.files.files[PATH] == HEAT
    _, listed = await env.manage(agent, "GET", "/requests")
    assert "at line 4" in listed["requests"][0]["change"]["problem"]["message"]
    (wake,) = await _wakes(env, agent)
    assert "at line 4" in wake["message"]
    # A later approval of the same content can work.
    env.files.invalid = None
    status, done = await _approve(env, agent, asked)
    assert (status, done["change"]["problem"]) == (200, None)


async def test_the_approval_works_after_the_right_is_gone(env: Env) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    current = await env.current(agent)
    data = current.definition.to_data()
    data["tools"]["config_files"] = False
    await env.h.agents.update(
        agent.id, AgentDefinition.model_validate(data, strict=False), current.version
    )
    _, listed = await env.manage(agent, "GET", "/requests")
    assert listed["requests"][0]["change"]["right_off"] is True
    assert (await _approve(env, agent, asked))[0] == 200


async def test_deny_and_withdraw_write_nothing(env: Env) -> None:
    agent = await _agent(env)
    _, one = await _ask(env, agent)
    status, _ = await env.decide(agent, one, "deny", note="No")
    assert status == 200
    _, two = await _ask(env, agent)
    assert two["id"] != one["id"]
    assert (await env.call(agent, "DELETE", f"/requests/{two['id']}"))[0] == 200
    assert (await _approve(env, agent, two))[0] == 409
    assert env.files.ops("write") == []


# ------------------------------------------------- a write with no answer


async def test_a_slow_write_shows_on_the_card(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_decisions, "ANSWER_SECONDS", 0.05)
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    _, next_one = await _ask(env, agent, file("b.yaml", None, "b: 1\n"))
    env.files.gate = asyncio.Event()
    status, found = await _approve(env, agent, asked)
    assert (status, found["state"], found["change"]["writing"]) == (200, "open", True)
    # Nothing else happens to it, and no other write starts.
    assert (await _approve(env, agent, asked))[0] == 409
    assert (await _approve(env, agent, next_one))[0] == 409
    assert (await env.decide(agent, asked, "deny"))[0] == 409
    assert (await env.call(agent, "DELETE", f"/requests/{asked['id']}"))[0] == 409
    changes = env.machine.config_files
    assert changes is not None
    assert await changes.settle() == 0
    env.files.gate.set()
    await wait_until(lambda: not changes.lock.locked())
    assert (await _get(env, agent, asked))["state"] == "approved"
    assert len(env.files.ops("write")) == 1


@pytest.mark.parametrize(("lose", "state"), [("before", "open"), ("after", "approved")])
async def test_a_lost_answer(env: Env, lose: str, state: str) -> None:
    """The app asks for the result until it knows it. It never writes again."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.lose = lose
    status, found = await _approve(env, agent, asked)
    assert (status, found["error"]["code"]) == (503, "ha_unavailable")
    waiting = await _get(env, agent, asked)
    assert (waiting["state"], waiting["change"]["writing"]) == ("open", True)
    changes = env.machine.config_files
    assert changes is not None
    # HA is away, then it comes back after a new start.
    boot, env.files.state = env.files.state, LinkState()
    assert await changes.settle() == 0
    env.files.state = LinkState(True, True, True, "boot-2")
    assert await changes.settle() == 1
    ended = await _get(env, agent, asked)
    assert (ended["state"], ended["change"]["writing"]) == (state, False)
    assert env.files.files[PATH] == (HEAT if lose == "before" else NEW)
    assert len(env.files.ops("write")) == 1
    if lose == "after":
        # HA started again after the write, so the change is active.
        assert (await _get(env, agent, asked))["change"]["active"] is True
    assert boot.boot == "boot-1"


async def test_a_lost_answer_of_an_undo(env: Env) -> None:
    """HA started again after the undo, so the old content is active."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    _, decided = await _approve(env, agent, asked)
    env.files.lose = "after"
    assert (await _undo(env, agent, decided))[0] == 503
    changes = env.machine.config_files
    assert changes is not None
    env.files.state = LinkState(True, True, True, "boot-2")
    assert await changes.settle() == 1
    ended = await _get(env, agent, asked)
    assert (ended["state"], ended["change"]["active"]) == ("revoked", True)


async def test_a_late_result_of_this_start_is_not_active(env: Env) -> None:
    """HA ended a cut write at its start: it read the files before that."""
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    env.files.lose = "after"
    await _approve(env, agent, asked)
    changes = env.machine.config_files
    assert changes is not None
    env.files.state = LinkState(True, True, True, "boot-2")
    for result in env.files.results.values():
        result["written_at_boot"] = "boot-2"
    assert await changes.settle() == 1
    assert (await _get(env, agent, asked))["change"]["active"] is False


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


async def test_a_person_reloads(env: Env) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    assert (await _activate(env, agent, asked, action="reload"))[0] == 409
    await _approve(env, agent, asked)
    assert env.ha_calls() == []
    status, found = await _activate(env, agent, asked, action="reload")
    assert (status, found["change"]["active"]) == (200, True)
    assert [(c["domain"], c["service"]) for c in env.ha_calls()] == [
        ("input_boolean", "reload")
    ]
    assert (await _activate(env, agent, asked, action="reload"))[0] == 409
    assert (await _audit(env, agent))[-1] == ("config_files.reload", "allowed", "ok")


async def test_a_restart_needs_its_own_confirmation(env: Env) -> None:
    env.files.needs = {"reload": [], "restart": ["mqtt"], "unused": [], "unchecked": []}
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    await _approve(env, agent, asked)
    for body in (
        {"action": "restart"},
        {"action": "restart", "confirm": "yes"},
        {"action": "homeassistant.stop", "confirm": True},
        {},
    ):
        assert (await _activate(env, agent, asked, **body))[0] == 400
    assert (await _activate(env, agent, asked, action="reload"))[0] == 409
    assert env.ha_calls() == []
    status, _ = await _activate(env, agent, asked, action="restart", confirm=True)
    assert status == 200
    assert [(c["domain"], c["service"]) for c in env.ha_calls()] == [
        ("homeassistant", "restart")
    ]
    changes = env.machine.config_files
    assert changes is not None
    await changes.settle()
    found = await _get(env, agent, asked)
    assert (found["change"]["active"], found["change"]["restart"]) == (False, ["mqtt"])
    env.files.state = LinkState(True, True, True, "boot-2")
    await changes.settle()
    found = await _get(env, agent, asked)
    assert (found["change"]["active"], found["change"]["restart"]) == (True, [])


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
    status, undone = await _undo(env, agent, done)
    assert (status, undone["state"]) == (200, "revoked")
    assert env.files.files == before
    # The undo also needs a reload.
    assert undone["change"]["active"] is False
    assert (await _activate(env, agent, asked, action="reload"))[0] == 200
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


async def test_the_app_checks_the_way_back_too(env: Env) -> None:
    agent = await _agent(env)
    big = "#" + "x" * 400_000
    for name in ("a.yaml", "b.yaml", "c.yaml"):
        env.files.files[name] = big
    env.files.files["env.yaml"] = tag = "a: !env_var EXAMPLE x\n"
    many = [file(name, big, None) for name in ("a.yaml", "b.yaml", "c.yaml")]
    for files, code in ((many, "too_large"), ([file("env.yaml", tag, None)], None)):
        status, found = await _ask(env, agent, *files)
        assert status in {400, 413}
        assert "undo" in found["error"]["message"]
        assert code in {None, found["error"]["code"]}
    assert await env.db("SELECT * FROM machine_requests") == []


async def test_the_card_finds_a_file_with_a_strange_name(env: Env) -> None:
    """The path is the one of the change. Only the name shows each character."""
    agent = await _agent(env)
    path = "packages/a\u00a0b.yaml"
    env.files.files[path] = ""
    _, asked = await _ask(env, agent, file(path, "", None))
    _, content = await env.manage(agent, "GET", f"/requests/{asked['id']}/content")
    row = content["files"][0]
    assert row["path"] == asked["change"]["files"][0]["path"] == path
    assert row["name"] == "packages/a[U+00A0]b.yaml"
    assert row["diff"] == []


async def test_no_undo_over_a_later_edit(env: Env) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    _, done = await _approve(env, agent, asked)
    env.files.files[PATH] = "edited: by a person\n"
    status, found = await _undo(env, agent, done)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert "Undo the later change first" in found["error"]["message"]
    assert env.files.files[PATH] == "edited: by a person\n"
    now = await _get(env, agent, asked)
    assert (now["state"], now["change"]["problem"]["undo"]) == ("approved", True)


async def test_the_content_goes_with_the_request(env: Env) -> None:
    agent = await _agent(env)
    _, asked = await _ask(env, agent)
    assert len(await env.db("SELECT * FROM machine_request_files")) == 1
    await env.h.db.run(
        lambda c: c.execute(
            "DELETE FROM machine_requests WHERE id = ?", (asked["id"][4:],)
        )
    )
    assert await env.db("SELECT * FROM machine_request_files") == []
