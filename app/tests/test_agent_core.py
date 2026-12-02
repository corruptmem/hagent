"""The agent cannot change its own core through any tool (task-51.1 AC 1).

ADR 2026-11-22: the core (the definition) belongs to the user. The test
starts the app with ``default_components`` and walks the whole tool
registry:

- Each tool is in exactly one class below. A new tool fails the test until
  someone classifies it, so the rule covers every future tool too.
- Only the ``manage`` change tools can reach a definition: the other tools
  never get the manage writer (``test_tools_no_writer.py``).
- Each change tool is called on the caller's own core, with the ``manage``
  group on and no approval. The definition version of the caller never
  changes, and the tools that would change it refuse with
  ``core_owned_by_user``.
- ``manage.change_settings`` refuses each setting that would widen a limit
  of the caller's core (the default agent budget when the core sets no
  budget, the installation budget and the sandbox ceiling).
"""

from __future__ import annotations

from typing import Any

from hagent_app.agents import Agent
from hagent_app.settings.model import OPERATOR_ONLY_SETTINGS
from hagent_app.tools.executor import ALL_TOOLS
from hagent_app.tools.manage import MANAGE_TOOLS
from hagent_app.tools.manage_change import MANAGE_CHANGE_TOOLS, inherited_core_settings
from test_manage_changes import RULE, Running, running  # noqa: F401 - the fixture

# Change tools that would change or delete the caller's core: they refuse.
# manage.copy_agent refuses a copy of the caller: the copy is a twin that
# manage.update_agent could widen (task-51.4).
REFUSED = {
    "manage.update_agent",
    "manage.delete_agent",
    "manage.change_settings",
    "manage.copy_agent",
}
# Change tools that never change the caller's core (the definition version
# stays): new agents, the enabled flag, pipeline items, stores and files.
HARMLESS = {
    "manage.create_agent",
    "manage.set_agent_enabled",
    "manage.create_agent_item",
    "manage.update_agent_item",
    "manage.set_agent_item_enabled",
    "manage.delete_agent_item",
    "manage.create_store",
    "manage.update_store",
    "manage.write_file",
}


def _attempts(agent: Agent, store_id: str, rule_id: str) -> dict[str, dict[str, Any]]:
    """For each change tool, a call that aims at the caller's own core."""
    item = {"agent_id": agent.id, "kind": "rule", "item_id": rule_id}
    return {
        "manage.update_agent": {
            "agent_id": agent.id,
            "base_version": agent.version,
            "changes": {
                "budget": {"daily_usd": 999},
                "guardrails": {"max_chain_depth": 50},
                "wake_up": {"min_interval_seconds": 300},
            },
        },
        "manage.delete_agent": {"agent_id": agent.id, "private_store": "keep"},
        "manage.change_settings": {"changes": {"agent_daily_budget_usd": 999}},
        "manage.create_agent": {"definition": {"name": "Helper"}},
        "manage.copy_agent": {"agent_id": agent.id},
        "manage.set_agent_enabled": {"agent_id": agent.id, "enabled": True},
        "manage.create_agent_item": {
            "agent_id": agent.id,
            "kind": "rule",
            "spec": RULE,
        },
        "manage.update_agent_item": {**item, "spec": RULE},
        "manage.set_agent_item_enabled": {**item, "rule_state": "shadow"},
        "manage.delete_agent_item": item,
        "manage.create_store": {"name": "notes_core_test"},
        "manage.update_store": {"store_id": store_id, "description": "x"},
        "manage.write_file": {"store_id": store_id, "path": "a.md", "content": "x"},
    }


def test_every_tool_is_classified() -> None:
    change_tools = {t.name for t in MANAGE_CHANGE_TOOLS}
    assert change_tools == REFUSED | HARMLESS
    assert not REFUSED & HARMLESS
    # The other manage tools only read. No other tool gets the manage
    # writer (test_tools_no_writer.py), so no other tool reaches a core.
    manage = {t.name for t in ALL_TOOLS if t.name.startswith("manage.")}
    assert manage == change_tools | {t.name for t in MANAGE_TOOLS}


async def test_no_tool_changes_the_callers_own_core(running: Running) -> None:  # noqa: F811
    # No budget of its own: the default agent budget feeds its core.
    agent = await running.admin(budget__daily_usd=None)
    assert agent.private_store is not None
    created = await running.call(
        agent,
        "manage.create_agent_item",
        {"agent_id": agent.id, "kind": "rule", "spec": RULE},
    )
    assert created.ok, created.error
    rule_id = str(created.data["result"]["id"])
    agent = await running.agents.get(agent.id)
    assert agent.private_store is not None
    before = agent.definition
    version = agent.version
    attempts = _attempts(agent, agent.private_store.id, rule_id)
    assert set(attempts) == REFUSED | HARMLESS
    # Delete the rule last, so that the item tools find it.
    order = sorted(attempts, key=lambda n: n == "manage.delete_agent_item")
    for name in order:
        result = await running.call(agent, name, attempts[name])
        if name in REFUSED:
            assert result.error_code == "core_owned_by_user", (name, result)
        else:
            # "no_change": the enabled flag was already on.
            assert result.ok or result.error_code == "no_change", (
                name,
                result.error_code,
                result.error,
            )
        current = await running.agents.get(agent.id)
        assert current.version == version, name
        assert current.definition == before, name
    # The settings of the caller's core did not change either.
    providers = running.settings.providers_config()
    assert providers.agent_daily_budget_usd != 999


async def test_another_agents_core_can_still_change(running: Running) -> None:  # noqa: F811
    """A manage agent manages other agents: only its own core is closed."""
    admin = await running.admin()
    other = await running.agent(name="Other")
    result = await running.call(
        admin,
        "manage.update_agent",
        {
            "agent_id": other.id,
            "base_version": other.version,
            "changes": {"instructions": "Changed."},
        },
    )
    assert result.ok, result.error
    assert (await running.agents.get(other.id)).definition.instructions == "Changed."


async def test_settings_that_feed_the_callers_core_are_refused(
    running: Running,  # noqa: F811
) -> None:
    admin = await running.admin(budget__daily_usd=None)
    names = inherited_core_settings(admin.definition)
    # A budget of its own: the default agent budget no longer feeds it.
    assert "agent_daily_budget_usd" in names
    assert names == {
        "agent_daily_budget_usd",
        "installation_daily_budget_usd",
        "sandbox_limits",
        "price_overrides",
        "approvals",
    }
    for name in sorted(names):
        result = await running.call(
            admin, "manage.change_settings", {"changes": {name: None}}
        )
        # TASK-109: the backstops of the operator refuse first.
        expected = (
            "operator_only_setting"
            if name in OPERATOR_ONLY_SETTINGS
            else "core_owned_by_user"
        )
        assert result.error_code == expected, name
    own = await running.agent(
        name="Own budget", tools__manage=True, budget__daily_usd=0.2
    )
    assert "agent_daily_budget_usd" not in inherited_core_settings(own.definition)
    # A setting outside the core still changes.
    result = await running.call(
        admin, "manage.change_settings", {"changes": {"rule_backtest_cases": 20}}
    )
    assert result.ok, result.error
