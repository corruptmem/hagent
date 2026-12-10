"""TASK-210.21: the metadata directory ``/hagent`` of a machine agent
(design-machine section 3.6).

The tests read the host source of the mount. The machine gets it through a
read-only disk device: ``test_machine_incus.py`` proves on a real Incus
that a write from the machine fails, and the allowlist tests here prove
that the outer shell can make no other device.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.machine import component, metadata
from hagent_app.machine.allowlist import (
    META_DEVICE,
    ForbiddenConfigError,
    check_create,
    check_devices,
    meta_device,
)
from hagent_app.machine.metadata import AGENTS_MD, write_set
from hagent_app.outputs import store as output_store
from hagent_app.scheduler import store as trigger_store
from hagent_app.skills import store as skill_store
from hagent_app.skills.format import compose_skill
from hagent_app.skills.service import SkillLibrary
from hagent_app.skills.store import SkillSource
from helpers.wait import wait_until
from test_machine_harness import Env, _env, _status

NAMES = [
    "AGENTS.md",
    "brief.md",
    "budget.json",
    "outputs.json",
    "permissions.json",
    "skills",
    "skills.json",
    "subscriptions.json",
]
NOW = "2026-12-10T10:00:00+00:00"


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        _use_library(item)
        yield item


def _use_library(env: Env) -> None:
    library = SkillLibrary(env.h.db)
    assert env.machine._metadata is not None
    env.machine._metadata._skills = lambda: library


async def _machine(env: Env, **changes: Any) -> Agent:
    agent = await env.h.agent(kind="machine", **changes)
    await wait_until(lambda: _status(env, agent.id) == "Running")
    return agent


async def _idle(env: Env) -> None:
    """Wait for the end of each converge: the check skips a held lock."""
    locks = env.machine._agent_locks
    await wait_until(lambda: not any(lock.locked() for lock in locks.values()))


async def _check(env: Env) -> None:
    await _idle(env)
    await env.machine.check_metadata()


def _folder(env: Env, agent: Agent) -> Path:
    return env.root / "meta" / f"hagent-{agent.id}"


def _read(env: Env, agent: Agent, name: str) -> Any:
    return json.loads((_folder(env, agent) / name).read_text())


async def _update(env: Env, agent: Agent, **changes: Any) -> Agent:
    data = agent.definition.to_data()
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target.setdefault(part, {})
        target[last] = value
    return await env.h.agents.update(
        agent.id, AgentDefinition.from_json(json.dumps(data))
    )


async def _skill(
    env: Env,
    name: str,
    body: str = "Do the work.",
    files: dict[str, str] | None = None,
    source: SkillSource | None = None,
) -> str:
    doc = compose_skill(name, f"About {name}.", body, files)
    skill = await env.h.db.run(
        lambda c: skill_store.create_skill(
            c,
            doc,
            owner_agent_id=None,
            source=source or SkillSource("operator"),
            author=None,
        )
    )
    return skill.id


def _state_changes(env: Env) -> list[Any]:
    assert env.fake is not None
    return [r for r in env.fake.writes() if r[1].endswith("/state")]


# ------------------------------------------------------------------- files


async def test_the_files_show_the_facts_of_the_agent(env: Env) -> None:
    peer = await env.h.agent(name="Peer agent")
    await _skill(env, "notes", files={"references/guide.md": "The guide."})
    agent = await _machine(
        env,
        operator_instructions="Watch the heat.\n",
        tools__ha={
            "level": "control",
            "scope": {"entities": ["light.hall"], "areas": ["kitchen"]},
            "services": ["script.turn_on"],
        },
        inputs__entities=["switch.kettle"],
        outputs=["input_boolean.guest"],
        peers__accept_from=[peer.id],
        budget__daily_usd=0.75,
        skills=[{"name": "notes"}],
    )
    folder = _folder(env, agent)
    assert sorted(p.name for p in folder.iterdir() if p.name[0] != ".") == NAMES
    assert (folder / "brief.md").read_text() == "Watch the heat.\n"
    skill = folder / "skills" / "notes"
    assert "Do the work." in (skill / "SKILL.md").read_text()
    assert (skill / "references" / "guide.md").read_text() == "The guide."

    found = _read(env, agent, "permissions.json")
    assert found == {
        "definition_version": 1,
        "ha": {
            "level": "control",
            "scope": {
                "all": False,
                "entities": ["light.hall"],
                "devices": [],
                "areas": ["kitchen"],
                "floors": [],
                "labels": [],
                "domains": [],
            },
            "inputs": {"entities": ["switch.kettle"], "devices": []},
            "outputs": ["input_boolean.guest"],
            "services": ["script.turn_on"],
            "live": "http://127.0.0.1:3180/self/scope",
        },
        "peers": {
            "send_to": [],
            "accept_from": [{"agent_id": peer.id, "name": "Peer agent"}],
        },
        "egress": {"allow": []},
    }
    assert _read(env, agent, "budget.json") == {
        "definition_version": 1,
        "daily_usd": 0.75,
        "live": "http://127.0.0.1:3180/self",
    }
    assert _read(env, agent, "outputs.json") == {
        "definition_version": 1,
        "entities": ["input_boolean.guest"],
        "managed": {"outputs": [], "devices": []},
    }
    assert _read(env, agent, "subscriptions.json") == {
        "definition_version": 1,
        "triggers": [],
    }
    assert _read(env, agent, "skills.json")["skills"] == [
        {
            "name": "notes",
            "state": "ok",
            "path": "skills/notes",
            "version": 1,
            "source": "operator",
            "trusted": True,
        }
    ]


async def test_agents_md_is_the_same_for_each_agent_and_only_points(env: Env) -> None:
    """AC #4."""
    first = await _machine(env, name="First", operator_instructions="Brief one.")
    second = await _machine(
        env, tools__ha={"level": "read", "scope": {"areas": ["kitchen"]}}
    )
    texts = {(_folder(env, a) / "AGENTS.md").read_text() for a in (first, second)}
    assert texts == {AGENTS_MD}
    assert "`/hagent`" in AGENTS_MD
    assert "/hagent/brief.md" in AGENTS_MD
    # It repeats no fact of another file.
    for word in ("First", "Brief one", "kitchen", "budget", "skill", "egress"):
        assert word not in AGENTS_MD


async def test_an_agent_with_no_brief_has_an_empty_file(env: Env) -> None:
    agent = await _machine(env)
    assert (_folder(env, agent) / "brief.md").read_text() == ""
    assert list((_folder(env, agent) / "skills").iterdir()) == []


async def test_no_secret_and_no_source_url_is_in_the_files(env: Env) -> None:
    token = env.h.ha.token
    source = SkillSource("git", "https://example.com/private-repo", "main", None, "c1")
    await _skill(env, "imported", source=source)
    agent = await _machine(env, skills=[{"name": "imported"}])
    (entry,) = _read(env, agent, "skills.json")["skills"]
    # An import is not trusted, and the file says it.
    assert (entry["source"], entry["trusted"]) == ("git", False)
    for path in _folder(env, agent).rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert token not in text
            assert "private-repo" not in text


async def test_every_user_of_the_machine_can_read_the_files(env: Env) -> None:
    old = os.umask(0o077)
    try:
        await _skill(env, "notes", files={"a/b.md": "x"})
        agent = await _machine(env, skills=[{"name": "notes"}])
    finally:
        os.umask(old)
    folder = _folder(env, agent)
    assert folder.parent.stat().st_mode & 0o777 == 0o711
    current = folder / os.readlink(folder / ".data")  # noqa: PTH115
    for path in (folder, current, *current.rglob("*")):
        want = 0o755 if path.is_dir() else 0o644
        assert path.stat().st_mode & 0o777 == want, path


# ----------------------------------------------------------------- refresh


async def test_a_definition_change_shows_before_the_wake_with_no_restart(
    env: Env,
) -> None:
    """AC #3: the brief, the skills and the scope. The files are new when
    the ``definition_changed`` wake goes into the inbox."""
    await _skill(env, "notes")
    agent = await _machine(env, operator_instructions="Old brief.")
    inode = _folder(env, agent).stat().st_ino
    before = len(_state_changes(env))
    inbox = env.machine.inbox
    assert inbox is not None
    put = inbox.put
    seen: list[tuple[int, int]] = []

    async def record(*args: Any, **kwargs: Any) -> Any:
        event = args[4]
        if event.get("event") == "definition_changed":
            version = _read(env, agent, "permissions.json")["definition_version"]
            seen.append((event["version"], version))
        return await put(*args, **kwargs)

    inbox.put = record  # type: ignore[method-assign]
    await _update(
        env,
        agent,
        operator_instructions="New brief.",
        skills=[{"name": "notes"}],
        tools__ha={"level": "read", "scope": {"entities": ["light.hall"]}},
    )
    await wait_until(lambda: bool(seen))
    assert seen == [(2, 2)]
    folder = _folder(env, agent)
    assert (folder / "brief.md").read_text() == "New brief."
    assert (folder / "skills" / "notes" / "SKILL.md").is_file()
    ha = _read(env, agent, "permissions.json")["ha"]
    assert (ha["level"], ha["scope"]["entities"]) == ("read", ["light.hall"])
    # The mount keeps the directory, and nothing restarted the machine.
    assert folder.stat().st_ino == inode
    # The converge sends a start, which does nothing on a running machine.
    actions = {r[2]["action"] for r in _state_changes(env)[before:]}
    assert actions <= {"start"}
    assert _status(env, agent.id) == "Running"


async def test_a_detached_skill_goes_away(env: Env) -> None:
    await _skill(env, "notes")
    agent = await _machine(env, skills=[{"name": "notes"}])
    path = _folder(env, agent) / "skills" / "notes"
    assert path.is_dir()
    await _update(env, agent, skills=[])
    await wait_until(lambda: not path.exists())
    assert _read(env, agent, "skills.json")["skills"] == []


async def test_the_check_shows_a_change_outside_the_definition(env: Env) -> None:
    """A new skill version, a trigger, an output and a peer name change no
    definition version. The check of each minute shows them."""
    skill_id = await _skill(env, "notes", "Version one.")
    await _skill(env, "pinned", "Pinned one.")
    peer = await env.h.agent(name="Old name")
    agent = await _machine(
        env,
        skills=[{"name": "notes"}, {"name": "pinned", "version": 1}],
        peers__accept_from=[peer.id],
    )
    folder = _folder(env, agent)

    def change(conn: Any) -> None:
        doc = compose_skill("notes", "About notes.", "Version two.")
        skill_store.add_version(conn, skill_id, doc, author=None)
        pinned = skill_store.find_skill(conn, "pinned", None)
        assert pinned is not None
        doc = compose_skill("pinned", "About pinned.", "Pinned two.")
        skill_store.add_version(conn, pinned.id, doc, author=None)
        trigger_store.insert_item(
            conn,
            agent_id=agent.id,
            kind="trigger",
            spec={"type": "time", "cron": "0 7 * * *", "note": "Morning"},
            run_at=None,
            limit=10,
            now=NOW,
        )
        output_store.insert(
            conn,
            agent.id,
            {"key": "target", "name": "Target", "platform": "sensor", "unit": "°C"},
            NOW,
        )

    await env.h.db.run(change)
    data = peer.definition.to_data()
    data["name"] = "New name"
    await env.h.agents.update(peer.id, AgentDefinition.from_json(json.dumps(data)))
    await _check(env)

    assert "Version two." in (folder / "skills/notes/SKILL.md").read_text()
    # A pinned version stays.
    assert "Pinned one." in (folder / "skills/pinned/SKILL.md").read_text()
    (trigger,) = _read(env, agent, "subscriptions.json")["triggers"]
    assert (trigger["cron"], trigger["note"]) == ("0 7 * * *", "Morning")
    assert trigger["enabled"] is True
    (output,) = _read(env, agent, "outputs.json")["managed"]["outputs"]
    assert (output["key"], output["unit"]) == ("target", "°C")
    assert "value" not in output
    (found,) = _read(env, agent, "permissions.json")["peers"]["accept_from"]
    assert found["name"] == "New name"


async def test_the_check_runs_by_itself(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change with no event reaches the files through the periodic check."""
    assert component.METADATA_SECONDS == 60
    peer = await env.h.agent(name="Peer")
    agent = await _machine(env, peers__accept_from=[peer.id])
    monkeypatch.setattr(component, "METADATA_SECONDS", 0.01)
    task = asyncio.create_task(env.machine._metadata_upkeep())
    try:
        await env.h.agents.delete(peer.id, "delete")
        path = _folder(env, agent) / "permissions.json"
        await wait_until(lambda: '"name": "Peer"' not in path.read_text())
    finally:
        task.cancel()


async def test_a_long_operation_of_one_machine_does_not_hold_the_others(
    env: Env,
) -> None:
    busy = await _machine(env, skills=[{"name": "notes"}])
    other = await _machine(env, skills=[{"name": "notes"}])
    await _skill(env, "notes")

    def state(agent: Agent) -> str:
        return str(_read(env, agent, "skills.json")["skills"][0]["state"])

    await _idle(env)
    async with env.machine._agent_lock(busy.id):
        async with asyncio.timeout(5):
            await env.machine.check_metadata()
        assert (state(busy), state(other)) == ("missing", "ok")
    await _check(env)
    assert state(busy) == "ok"


async def test_an_unchanged_agent_gets_no_new_set(env: Env) -> None:
    agent = await _machine(env)
    link = _folder(env, agent) / ".data"
    before = os.readlink(link)  # noqa: PTH115
    await _check(env)
    assert os.readlink(link) == before  # noqa: PTH115


async def test_a_failed_write_keeps_the_old_files_and_the_next_check_retries(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _machine(env, operator_instructions="Old.")
    brief = _folder(env, agent) / "brief.md"
    failed = threading.Event()

    def broken(*_: Any) -> None:
        failed.set()
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(metadata, "write_set", broken)
        await _update(env, agent, operator_instructions="New.")
        await wait_until(failed.is_set)
        assert brief.read_text() == "Old."
        assert _status(env, agent.id) == "Running"
    await _check(env)
    assert brief.read_text() == "New."


async def test_no_set_is_written_while_the_skill_library_does_not_run(
    env: Env,
) -> None:
    """Else each skill would show as missing after an app start."""
    await _skill(env, "notes")
    agent = await _machine(env, skills=[{"name": "notes"}])
    assert env.machine._metadata is not None
    env.machine._metadata._skills = lambda: None
    env.machine._metadata._written.clear()
    await _check(env)
    (entry,) = _read(env, agent, "skills.json")["skills"]
    assert entry["state"] == "ok"


# ------------------------------------------------------------------ limits


async def test_the_skills_have_a_size_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metadata, "MAX_SKILLS_BYTES", 1000)
    await _skill(env, "first", "a" * 500)
    await _skill(env, "large", "b" * 900)
    await _skill(env, "small", "c" * 100)
    names = ("first", "large", "small", "gone")
    agent = await _machine(env, skills=[{"name": n} for n in names])
    entries = _read(env, agent, "skills.json")["skills"]
    assert [(e["name"], e["state"]) for e in entries] == [
        ("first", "ok"),
        ("large", "too_large"),
        ("small", "ok"),
        ("gone", "missing"),
    ]
    folder = _folder(env, agent) / "skills"
    assert sorted(p.name for p in folder.iterdir()) == ["first", "small"]


@pytest.mark.parametrize(
    "files", [{"../../../x": "x"}, {"/etc/x": "x"}, {"a": "x", "a/b": "y"}]
)
async def test_a_skill_with_an_unsafe_path_is_left_out(
    env: Env, files: dict[str, str]
) -> None:
    """A stored row can be older than the checks of the skill format."""
    skill_id = await _skill(env, "bad")
    text = json.dumps(files)
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE skill_versions SET files = ? WHERE skill_id = ?", (text, skill_id)
        )
    )
    agent = await _machine(env, skills=[{"name": "bad"}])
    assert _read(env, agent, "skills.json")["skills"] == [
        {"name": "bad", "state": "invalid"}
    ]
    assert list((_folder(env, agent) / "skills").iterdir()) == []
    assert not (env.root / "meta" / "x").exists()


def test_a_json_file_past_its_limit_holds_the_error() -> None:
    text = metadata.json_file(3, {"triggers": ["x" * metadata.MAX_JSON_BYTES]})
    assert json.loads(text) == {"definition_version": 3, "error": "too_large"}


# ----------------------------------------------------------------- the disk


def _sets(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.startswith(".gen-"))


def test_a_reader_never_sees_a_half_file(tmp_path: Path) -> None:
    sizes = [200_000, 300_000]
    write_set(tmp_path, {"brief.md": "0" * sizes[0]})
    stop = threading.Event()
    bad: list[int] = []

    def read() -> None:
        while not stop.is_set():
            text = (tmp_path / "brief.md").read_text()
            if len(text) not in sizes or len(set(text)) != 1:
                bad.append(len(text))

    reader = threading.Thread(target=read)
    reader.start()
    try:
        for turn in range(1, 40):
            write_set(tmp_path, {"brief.md": str(turn % 2) * sizes[turn % 2]})
    finally:
        stop.set()
        reader.join()
    assert bad == []


def test_the_old_set_stays_for_the_grace_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_set(tmp_path, {"brief.md": "one"})
    (old,) = _sets(tmp_path)
    (tmp_path / ".tmp-left").symlink_to("x")
    write_set(tmp_path, {"brief.md": "two"})
    assert len(_sets(tmp_path)) == 2
    assert (tmp_path / old / "brief.md").read_text() == "one"
    monkeypatch.setattr(metadata, "GRACE_SECONDS", 0.0)
    metadata._clean(tmp_path)
    assert len(_sets(tmp_path)) == 1
    assert old not in _sets(tmp_path)
    assert not (tmp_path / ".tmp-left").is_symlink()
    assert (tmp_path / "brief.md").read_text() == "two"


def test_many_changes_in_a_short_time_keep_at_most_two_old_sets(
    tmp_path: Path,
) -> None:
    for turn in range(10):
        write_set(tmp_path, {"brief.md": str(turn)})
        assert len(_sets(tmp_path)) <= 1 + metadata.MAX_OLD_SETS
    assert (tmp_path / "brief.md").read_text() == "9"


# --------------------------------------------------------------- the device


async def test_a_new_machine_has_the_read_only_device(env: Env) -> None:
    """AC #2: the outer shell asks Incus for a read-only mount."""
    agent = await _machine(env)
    assert env.fake is not None
    devices = env.fake.instances[f"hagent-{agent.id}"]["devices"]
    assert devices[META_DEVICE] == {
        "type": "disk",
        "source": str(_folder(env, agent)),
        "path": "/hagent",
        "readonly": "true",
        "shift": "true",
    }


@pytest.mark.parametrize(
    "change",
    [
        {"readonly": "false"},
        {"path": "/etc"},
        {"source": "/"},
        {"source": "/var/lib/hagent-machines/meta"},
        {"source": "/var/lib/hagent-machines/meta/hagent-other"},
        {"recursive": "true"},
    ],
)
async def test_the_allowlist_refuses_another_metadata_device(
    env: Env, change: dict[str, str]
) -> None:
    machines = env.machine._machines()
    paths = machines.paths("a1")
    check_devices({META_DEVICE: meta_device(paths)}, paths)
    with pytest.raises(ForbiddenConfigError, match=META_DEVICE):
        check_devices({META_DEVICE: {**meta_device(paths), **change}}, paths)
    # A create without the device fails too.
    body: dict[str, Any] = {
        "name": paths.machine,
        "type": "container",
        "source": {"type": "image", "alias": paths.image},
        "profiles": [],
        "config": machines._instance_config(
            "a1", machines.config.idmap_base_first, paths
        ),
        "devices": machines._devices(paths, reserve=False),
    }
    check_create(body, paths, machines.config)
    del body["devices"][META_DEVICE]
    with pytest.raises(ForbiddenConfigError, match="exactly"):
        check_create(body, paths, machines.config)


async def test_a_machine_of_an_earlier_app_gets_the_device_with_no_stop(
    env: Env,
) -> None:
    agent = await _machine(env)
    assert env.fake is not None
    instance = env.fake.instances[f"hagent-{agent.id}"]
    device = instance["devices"].pop(META_DEVICE)
    await env.restart_machine()
    await wait_until(lambda: META_DEVICE in instance["devices"])
    assert instance["devices"][META_DEVICE] == device
    actions = [r[2]["action"] for r in _state_changes(env)]
    assert set(actions) == {"start"}


async def test_a_revert_to_a_version_without_the_device_sets_it_again(
    env: Env,
) -> None:
    agent = await _machine(env)
    assert env.fake is not None
    name = f"hagent-{agent.id}"
    instance = env.fake.instances[name]
    device = instance["devices"].pop(META_DEVICE)
    versions = env.machine.versions
    assert versions is not None
    saved = await versions.save(agent.id, "agent", "old")
    instance["devices"][META_DEVICE] = device
    await versions.revert(agent.id, saved.id, mount_broken=False)
    assert env.fake.instances[name]["devices"][META_DEVICE] == device


async def test_a_delete_removes_the_directory_of_that_agent_only(env: Env) -> None:
    first, second = await _machine(env), await _machine(env)
    await env.h.agents.delete(first.id, "delete")
    await wait_until(lambda: not _folder(env, first).exists())
    assert (_folder(env, second) / "brief.md").is_file()


async def test_the_check_skips_an_agent_that_is_off(env: Env) -> None:
    agent = await _machine(env, operator_instructions="Old.")
    await env.h.agents.set_enabled(agent.id, False)
    await wait_until(lambda: _status(env, agent.id) == "Stopped")
    agent = await env.h.agents.get(agent.id)
    await _update(env, agent, operator_instructions="New.")
    await _check(env)
    # The files are new before the next start.
    await env.h.agents.set_enabled(agent.id, True)
    await wait_until(lambda: _status(env, agent.id) == "Running")
    assert (_folder(env, agent) / "brief.md").read_text() == "New."


def _names(entries: Sequence[Any]) -> list[str]:
    return [s.name for s in entries]


async def test_the_skills_loader_of_the_harness_reads_the_directory(env: Env) -> None:
    """The loader that a Pydantic AI agent uses follows the symlinks of the
    directory (for the default agent, TASK-210.19)."""
    from pydantic_ai.workspaces import LocalWorkspaceBackend  # noqa: PLC0415
    from pydantic_ai_harness import Skills  # noqa: PLC0415

    await _skill(env, "notes")
    agent = await _machine(env, skills=[{"name": "notes"}])
    backend = LocalWorkspaceBackend(_folder(env, agent))
    catalog = await Skills("skills", workspace=backend).load(backend)
    assert _names(catalog.skills) == ["notes"]
