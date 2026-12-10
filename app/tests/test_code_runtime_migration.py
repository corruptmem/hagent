"""Tests of the move of the runtime settings out of the definition
(TASK-82.2, AC3).

A code definition no longer holds the runtime settings: an old definition
loads, drops them, and the next save leaves them out. A pipeline
definition keeps them. A machine definition keeps only ``concurrency`` and
``on_failure`` (TASK-210.13). The first repository sync of an agent of an
older release moves the old values of ``[core]`` into ``[runtime]`` of
``agent.toml``, once, as an accepted app write.
"""

from __future__ import annotations

import json
import tomllib
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.runtime import RUNTIME_KEY
from hagent_app.code.agent_toml import Declarations, parse
from hagent_app.repos import render
from hagent_app.repos import service as repo_service
from hagent_app.repos.accepted import read_record
from hagent_app.repos.git import BRANCH_REF
from hagent_app.repos.render import AGENT_TOML, core_data
from hagent_app.repos.runtime_rewrite import add_runtime, runtime_values
from test_code_repos import Api, _log, api  # noqa: F401 - fixture

OLD = {
    "concurrency": {
        "mode": "single",
        "queue_size": 4,
        "coalesce": False,
        "coalesce_sources": ["event"],
        "coalesce_max_changes": 50,
    },
    "on_failure": {"mode": "fixed", "value": 3},
    "scheduling": {
        "min_interval_seconds": 5,
        "max_schedules": 7,
        "debounce_seconds": 2.0,
    },
    "tool_results": {"threshold_chars": 9000},
}


def _definition(kind: str, **extra: Any) -> AgentDefinition:
    data: dict[str, Any] = {
        "name": "Agent",
        "kind": kind,
        "instructions": "x",
        "models": {
            "chat": {"provider": "openai", "model": "gpt-5-mini"},
            "cache_lifetime": "1h",
        },
        **OLD,
        **extra,
    }
    return AgentDefinition.from_json(json.dumps(data))


# ------------------------------------------------------------ the definition


def test_an_old_code_definition_loads_and_the_next_save_drops_the_fields() -> None:
    """AC3: a code definition with the moved fields loads. It holds the
    defaults, and no dump holds the fields."""
    code = _definition("code")
    assert code.concurrency.mode == "queued"
    assert code.on_failure.mode == "last_result"
    assert code.scheduling.max_schedules == 20
    assert code.tool_results.threshold_chars is None
    assert code.models.cache_lifetime is None
    # The chat model stays: the seed of a new agent.
    assert code.models.chat.model == "gpt-5-mini"
    data = code.to_data()
    for name in ("concurrency", "on_failure", "scheduling", "tool_results"):
        assert name not in data
    assert "cache_lifetime" not in data["models"]
    assert "concurrency" not in json.loads(code.to_json())
    # The core of agent.toml holds them no more.
    core = core_data(code)
    assert "concurrency" not in core
    assert "on_failure" not in core
    # The dump loads again.
    assert AgentDefinition.from_json(code.to_json()) == code


def test_a_pipeline_definition_keeps_the_fields() -> None:
    definition = _definition("pipeline")
    assert definition.concurrency.queue_size == 4
    assert definition.on_failure.value == 3
    assert definition.scheduling.max_schedules == 7
    assert definition.models.cache_lifetime == "1h"
    data = definition.to_data()
    assert data["concurrency"]["mode"] == "single"
    assert data["models"]["cache_lifetime"] == "1h"


def test_a_machine_definition_keeps_only_the_fields_the_router_reads() -> None:
    """TASK-210.13: the router reads ``concurrency`` and ``on_failure`` of
    a machine agent. The machine creates no schedules, has no tool results
    and makes no call through the app models, so the other runtime fields
    get their defaults."""
    definition = _definition("machine", tool_results=OLD["tool_results"])
    assert definition.concurrency.queue_size == 4
    assert definition.on_failure.value == 3
    assert definition.scheduling.max_schedules == 20
    assert definition.models.cache_lifetime is None
    data = definition.to_data()
    assert data["concurrency"]["mode"] == "single"
    assert "scheduling" not in data
    assert "tool_results" not in data
    assert "cache_lifetime" not in data["models"]


# ------------------------------------------------------------- the rewrite


def _old_core() -> dict[str, Any]:
    core = core_data(_definition("code"))
    core["models"]["cache_lifetime"] = "1h"
    on_failure = {"mode": "fixed", "value": json.dumps(3)}
    return {**core, **OLD, "on_failure": on_failure}


def test_the_old_values_of_the_core_become_runtime_values() -> None:
    values = runtime_values(_old_core())
    assert values == {
        "models.chat": {"provider": "openai", "model": "gpt-5-mini"},
        "models.cache_lifetime": "1h",
        "concurrency.mode": "single",
        "concurrency.queue_size": 4,
        "concurrency.coalesce": False,
        "concurrency.coalesce_sources": ["event"],
        "concurrency.coalesce_max_changes": 50,
        "on_failure": {"mode": "fixed", "value": 3},
        # The floor of the app lifts the old interval.
        "scheduling.min_interval_seconds": 10,
        "scheduling.max_schedules": 7,
        "scheduling.debounce_seconds": 2.0,
    }


def _file(core: dict[str, Any], head: str = 'entry = "agent:handle"\n') -> bytes:
    return (head + "\n" + render.toml_document({"core": core})).encode()


def test_the_rewrite_adds_runtime_once_and_keeps_the_rest() -> None:
    data = _file(_old_core())
    new = add_runtime(data)
    assert new != data
    parsed = parse(new)
    assert isinstance(parsed, Declarations), parsed
    assert parsed.runtime == runtime_values(_old_core())
    assert parsed.runtime_errors == ()
    loaded = tomllib.loads(new.decode())
    assert loaded["core"] == tomllib.loads(data.decode())["core"]
    assert loaded["entry"] == "agent:handle"
    # A file with a [runtime] table does not change.
    assert add_runtime(new) == new
    # A core with no old table does not change.
    plain = _file(core_data(_definition("code")))
    assert add_runtime(plain) == plain
    # A file that is not TOML does not change.
    assert add_runtime(b"entry = [") == b"entry = ["


async def test_the_sync_moves_the_runtime_of_an_old_file_once(
    api: Api,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3: the first sync of an agent of an older release writes the old
    values into [runtime] and the core without them, as an app write in the
    commit of the sync and in the accepted snapshot. A second sync changes
    nothing."""
    await api.flag(True)
    old_render = render.core_data

    def core_before(definition: AgentDefinition) -> dict[str, Any]:
        core = old_render(definition)
        return {**core, **OLD, "on_failure": {"mode": "fixed", "value": "3"}}

    with monkeypatch.context() as patch:
        patch.setattr(render, "core_data", core_before)
        # The old release had no move.
        patch.setattr(repo_service, "add_runtime", lambda data: data)
        agent = await api.create(kind="code")
    tree = api.tree(agent)
    git = api.git(agent)
    before = tomllib.loads((tree / AGENT_TOML).read_text())
    assert "concurrency" in before["core"]
    assert RUNTIME_KEY not in before
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is not None
    assert report.restored == ()
    text = (tree / AGENT_TOML).read_bytes()
    after = tomllib.loads(text.decode())
    assert "concurrency" not in after["core"]
    assert after[RUNTIME_KEY]["concurrency"]["queue_size"] == 4
    assert after[RUNTIME_KEY]["on_failure"] == {"mode": "fixed", "value": 3}
    committed = await git.text("show", f"{BRANCH_REF}:{AGENT_TOML}")
    assert tomllib.loads(committed)[RUNTIME_KEY] == after[RUNTIME_KEY]
    assert not await git.dirty()
    # The accepted snapshot holds the new bytes: the guard sees no change
    # of the agent. With no record, the snapshot is the commit of main.
    record = read_record(api.service.paths(agent["id"]).git_dir)
    accepted = (
        committed
        if record is None
        else await git.text("cat-file", "-p", record[AGENT_TOML])
    )
    assert accepted.encode() == text
    assert await api.service.events(agent["id"]) == []
    # The reload reads the moved values.
    parsed = parse(text)
    assert isinstance(parsed, Declarations)
    assert parsed.runtime["concurrency.queue_size"] == 4
    # A second sync changes nothing: the core has no old table any more.
    count = len(await _log(git))
    again = await api.service.sync(agent["id"])
    assert again is None or again.commit is None
    assert len(await _log(git)) == count
