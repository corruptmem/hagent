"""TASK-261.2: a new machine agent starts from the default template, reaches
PyPI, and shows a failed setup (design-machine section 19).

The template is a local bare repository, as in ``test_machine_template.py``.
The scripts of the setup run here with ``sh`` in a temporary folder.
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition, fill_new_agent
from hagent_app.agents.store import parse_definition
from hagent_app.common.egress_hosts import PYPI_HOSTS
from hagent_app.harness.kinds import DEFAULT_TEMPLATE_URL
from hagent_app.http.errors import ApiError
from hagent_app.machine.allowlist import ForbiddenConfigError, check_exec
from hagent_app.machine.journal import AGENT_UNITS, command, source_of
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.setup_status import (
    MAX_OUTPUT,
    is_new_try,
    parse,
    setup_problem,
)
from hagent_app.machine.template import check_source
from hagent_app.machine.template_files import (
    APPLY_SCRIPT,
    REPORT_SCRIPT,
    SETUP_STATUS,
    SETUP_UNIT_TEXT,
    STATE_DIR,
    TARGET,
    env_text,
)
from hagent_app.settings.model import Actor, SettingsPatchError, parse_patch
from hagent_app.settings.service import SettingsPersonOnlyError
from helpers.agents import definition
from helpers.wait import wait_until
from test_egress_refused_networks import PERSON, _settings
from test_machine_harness import Env, _status

# ``api`` and ``env`` are fixtures.
from test_machine_template import (
    Api,
    _files,
    _machine_definition,
    _repo,
    _sub,
    api,  # noqa: F401
    env,  # noqa: F401
)

SETTING = "machine.default_template"
FAILED = b"failed exit-code 3 2026-12-23T10:00:00Z\nno such package\n"


# ------------------------------------------------------------- the setting


async def test_the_setting_of_the_default_template(tmp_path: Path) -> None:
    async with _settings(tmp_path) as settings:
        service, machine = settings.service(), settings.harness("machine")
        assert machine.default_template() == DEFAULT_TEMPLATE_URL
        other = "https://git.example.org/me/agent.git"
        await service.update({SETTING: other}, PERSON)
        assert machine.default_template() == other
        # The template is code that runs as root in each new machine.
        with pytest.raises(SettingsPersonOnlyError, match=SETTING):
            await service.update({SETTING: other}, Actor("agent", "a" * 32))
        await service.update({SETTING: ""}, PERSON)
        assert machine.default_template() is None
        await service.update({SETTING: None}, PERSON)
        assert machine.default_template() == DEFAULT_TEMPLATE_URL


@pytest.mark.parametrize(
    "url",
    [
        "http://git.example.org/a.git",
        "git@git.example.org:a.git",
        "file:///srv/a.git",
        "https://user:secret@git.example.org/a.git",
        "nothing",
    ],
)
def test_the_setting_takes_only_an_https_url(url: str) -> None:
    with pytest.raises(SettingsPatchError):
        parse_patch({SETTING: url})


def test_the_built_in_template_has_a_good_url() -> None:
    assert check_source(DEFAULT_TEMPLATE_URL).scheme == "https"
    parse_patch({SETTING: DEFAULT_TEMPLATE_URL})


# -------------------------------------------------------------- the egress


def test_only_a_new_agent_gets_the_hosts_of_pypi() -> None:
    raw = _machine_definition()
    assert fill_new_agent(raw)["machine"]["egress"] == list(PYPI_HOSTS)
    removed = {**raw, "machine": {"egress": []}}
    assert fill_new_agent(removed) == removed
    kept = fill_new_agent({**raw, "machine": {"notify_critical": True}})["machine"]
    assert kept == {"notify_critical": True, "egress": list(PYPI_HOSTS)}
    # A stored definition with no field, from an older app, gets no host.
    assert parse_definition(AgentDefinition(**raw).to_json()).machine.egress == ()


# -------------------------------------------------------------- the create


@pytest.fixture
def default(api: Api, tmp_path: Path) -> tuple[str, str]:  # noqa: F811
    """The URL and the head of a default template on this host."""
    repo, first = _repo(_sub(tmp_path, "d"), _files(tmp_path / "ran"))
    api.env.machine.default_template = lambda: repo.url
    return repo.url, first


async def _template(api: Api, agent_id: str) -> dict[str, Any] | None:  # noqa: F811
    _, found = await api.get(f"/api/agents/{agent_id}/machine/template")
    record: dict[str, Any] | None = found["template"]
    return record


async def test_a_create_with_no_template_takes_the_default_one(
    api: Api,  # noqa: F811
    default: tuple[str, str],
) -> None:
    url, first = default
    _, new = await api.get("/api/machine/new")
    assert new["template"] == url
    status, body = await api.post(
        "/api/machine/agents", {"definition": _machine_definition()}
    )
    assert status == 201, body
    record = await _template(api, body["id"])
    assert record is not None
    assert (record["url"], record["commit"]) == (url, first)
    agent = await api.env.h.agents.get(body["id"])
    assert agent.definition.machine.egress == PYPI_HOSTS


async def test_null_makes_a_machine_with_no_template(
    api: Api,  # noqa: F811
    default: tuple[str, str],
) -> None:
    machine: dict[str, Any] = {"egress": []}
    status, body = await api.post(
        "/api/machine/agents",
        {"definition": _machine_definition(machine=machine), "template": None},
    )
    assert status == 201, body
    assert await _template(api, body["id"]) is None
    agent = await api.env.h.agents.get(body["id"])
    assert agent.definition.machine.egress == ()


async def test_an_unreadable_default_template_makes_no_agent(
    api: Api,  # noqa: F811
    tmp_path: Path,
) -> None:
    api.env.machine.default_template = lambda: f"file://{tmp_path}/missing.git"
    status, body = await api.post(
        "/api/machine/agents", {"definition": _machine_definition()}
    )
    assert status in {422, 502}, body
    assert await api.env.h.agents.list_agents() == []


async def test_the_agents_api_and_a_copy_keep_the_template(
    api: Api,  # noqa: F811
    default: tuple[str, str],
) -> None:
    """``POST /api/agents`` and the copy use the same code."""
    new = api.env.machine.new_agent_api(api.agents)
    made = await new.create(AgentDefinition(**_machine_definition()), person=None)
    record = await _template(api, made.id)
    assert record is not None
    copied = await new.copy(made.id, "Second", person=None)
    again = await _template(api, copied.id)
    assert again is not None
    assert (again["url"], again["commit"]) == (record["url"], record["commit"])
    # The app builds the files again: the copy starts with its own.
    await wait_until(lambda: _status(api.env, copied.id) == "Running")
    again = await _template(api, copied.id)
    assert again is not None
    assert again["state"] == "applied"
    # A machine with no template gives a copy with none.
    plain = await api.agents.service().create(
        AgentDefinition(**definition(kind="machine", name="Plain"))
    )
    assert (
        await _template(api, (await new.copy(plain.id, "Third", person=None)).id)
        is None
    )


async def test_a_copy_of_a_private_template_is_refused(
    api: Api,  # noqa: F811
    default: tuple[str, str],
) -> None:
    new = api.env.machine.new_agent_api(api.agents)
    made = await new.create(AgentDefinition(**_machine_definition()), person=None)
    await api.env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_templates SET url = 'git@git.example.org:a.git'"
        )
    )
    with pytest.raises(ApiError) as caught:
        await new.copy(made.id, "Second", person=None)
    assert caught.value.code == "deploy_key_needed"
    assert len(await api.env.h.agents.list_agents()) == 1


# --------------------------------------------------------------- the setup


async def _codes(env: Env, agent_id: str, *, waiting: bool = False) -> list[str]:  # noqa: F811
    agent = await env.h.agents.get(agent_id)
    found = await env.machine.problems(agent, waiting=waiting)
    return [p.code for p in found if p.code.startswith(("setup", "inbox"))]


async def test_a_failed_setup_shows_until_a_new_try_works(
    api: Api,  # noqa: F811
    default: tuple[str, str],
) -> None:
    env = api.env  # noqa: F811
    assert env.fake is not None
    _, body = await api.post(
        "/api/machine/agents", {"definition": _machine_definition()}
    )
    agent_id = body["id"]
    await wait_until(lambda: _status(env, agent_id) == "Running")
    await wait_until(lambda: agent_id not in env.machine._moves)
    files = env.fake.files[machine_name(env.machine._machines().config, agent_id)]

    def says(state: str, seconds: int = 0) -> None:
        at = datetime.now(UTC) - timedelta(seconds=seconds)
        text = f"{state} {at:%Y-%m-%dT%H:%M:%SZ}\nno such package\n"
        files[SETUP_STATUS] = ("file", "0644", text.encode())

    # A machine from an older app has no file: no problem.
    assert await _codes(env, agent_id) == []
    says("running - -")
    assert await _codes(env, agent_id) == ["setup_running"]
    # This start failed: the time in the file has no fraction of a second.
    says("failed exit-code 3")
    # The setup is the cause: the inbox problem would only hide it.
    assert await _codes(env, agent_id, waiting=True) == ["setup_failed"]
    says("failed exit-code 3", seconds=60)
    # The next try is a restart of the machine. Until the setup writes its
    # state, the old failure does not show again.
    await env.machine.step(agent_id, "restart")
    await wait_until(lambda: agent_id not in env.machine._moves)
    assert await _codes(env, agent_id) == ["setup_running"]
    says("done - -")
    assert await _codes(env, agent_id) == []


async def test_a_template_that_the_app_cannot_write_is_a_failed_setup(
    api: Api,  # noqa: F811
    default: tuple[str, str],
) -> None:
    env = api.env  # noqa: F811
    _, body = await api.post(
        "/api/machine/agents", {"definition": _machine_definition()}
    )
    agent_id = body["id"]
    await wait_until(lambda: _status(env, agent_id) == "Running")
    await wait_until(lambda: agent_id not in env.machine._moves)
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_templates SET state = 'staged', error = 'git failed'"
        )
    )
    agent = await env.h.agents.get(agent_id)
    found = await env.machine.problems(agent, waiting=False)
    (problem,) = [p for p in found if p.code == "setup_failed"]
    assert "git failed" in problem.message


def test_only_a_machine_that_boots_hides_an_old_failure() -> None:
    failed = parse(FAILED)
    assert failed is not None
    assert failed.at is not None
    at = failed.at
    for started, now, new in (
        (30, 40, True),
        # The failure is of this start. The file has no fraction of a second.
        (0.5, 40, False),
        (-30, 40, False),
        # The setup did not run after this start.
        (30, 30 + 121, False),
    ):
        begun, seen = (at + timedelta(seconds=n) for n in (started, now))
        assert is_new_try(failed, begun, seen) is new


@pytest.mark.parametrize(
    "data",
    [None, b"", b"\xff\xfe", b"failed\n", b"failed a b yesterday\n", b"{}" * 2000],
)
def test_a_bad_status_file_is_no_problem(data: bytes | None) -> None:
    assert parse(data) is None


def test_the_error_of_a_setup_is_plain_text() -> None:
    text = "\x1b[31mred\x1b[0m\u202e\x07 end\n" + "x" * 5000
    found = parse(f"failed timeout TERM 2026-12-23T10:00:00Z\n{text}".encode())
    assert found is not None
    assert len(found.output) == MAX_OUTPUT
    found = parse(b"failed exit-code 1 2026-12-23T10:00:00Z\n\x1b[31mred\x1b[0m\x07")
    assert found is not None
    problem = setup_problem(found)
    assert problem is not None
    assert problem.message.endswith("exit code 1.\nred")


class Machine:
    """The setup scripts with their folders in ``root``."""

    def __init__(self, root: Path, setup: str) -> None:
        self.root = root
        for path in (STATE_DIR, TARGET, "bin"):
            (root / path.lstrip("/")).mkdir(parents=True)
        self.status = root / SETUP_STATUS.lstrip("/")
        (root / TARGET.lstrip("/") / "setup.sh").write_text(setup)
        values = env_text("setup.sh", None, "a" * 40)
        (self.status.parent / "template.env").write_text(values)
        (self.status.parent / "unpacked").touch()
        # The journal of the machine: the fake gives a fixed output.
        journal = root / "bin/journalctl"
        journal.write_text('#!/bin/sh\n[ "$1" = --sync ] || echo "no such package"\n')
        journal.chmod(0o755)

    def run(self, script: str, **variables: str) -> int:
        for path in (STATE_DIR, TARGET):
            script = script.replace(path, f"{self.root}{path}")
        known = {"PATH": f"{self.root}/bin:{os.environ['PATH']}", **variables}
        done = subprocess.run(["sh", "-c", script], env=known, check=False)  # noqa: S603, S607
        return done.returncode


def test_the_scripts_write_the_state_of_the_setup(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "[ -e ok ] || exit 3\n")
    assert machine.run(APPLY_SCRIPT) == 3
    found = parse(machine.status.read_bytes())
    assert found is not None
    assert found.state == "running"
    variables = {"EXIT_STATUS": "3", "INVOCATION_ID": "b" * 32}
    assert machine.run(REPORT_SCRIPT, SERVICE_RESULT="exit-code", **variables) == 0
    found = parse(machine.status.read_bytes())
    assert found is not None
    assert (found.state, found.cause) == ("failed", "it ended with exit code 3")
    assert found.output == "no such package"
    assert found.at is not None
    assert abs(datetime.now(UTC) - found.at) < timedelta(minutes=1)
    assert not (machine.status.parent / "done").exists()

    # The next start runs the setup again. The report of a good end, or of a
    # stop of the machine, keeps the state.
    (tmp_path / TARGET.lstrip("/") / "ok").touch()
    assert machine.run(APPLY_SCRIPT) == 0
    assert machine.run(REPORT_SCRIPT, SERVICE_RESULT="success", **variables) == 0
    found = parse(machine.status.read_bytes())
    assert found is not None
    assert found.state == "done"
    assert (machine.status.parent / "done").exists()


def test_the_unit_reports_each_end() -> None:
    """A kill and the time limit end the script with no chance to write."""
    assert "\nExecStopPost=/usr/local/lib/hagent-template/report\n" in SETUP_UNIT_TEXT


# ----------------------------------------------------------------- the log


def test_the_log_of_the_agent_has_both_agent_units() -> None:
    sent = command("info", 5, 14, None, "agent")
    assert sent[-2:] == tuple(f"_SYSTEMD_UNIT={u}" for u in AGENT_UNITS)
    check_exec(sent)
    assert source_of("hagent-template-agent.service") == "agent"
    assert source_of("hagent-template.service") == "hagent-template"
    with pytest.raises(ForbiddenConfigError):
        check_exec([*sent, "_SYSTEMD_UNIT=a.service"])
