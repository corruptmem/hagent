"""Tests of the repair issue of a blocked code agent (link revision 3,
TASK-66.8.1), and of the repair issues of spent budgets (link revision 5,
TASK-131).

A fake app sends agent snapshots with the field ``blocked``. The tests check
that a non-empty list raises one HA repair issue, that an empty list, an
``agent_removed`` message, a hello without the agent and the removal of the
config entry remove it, and that a snapshot without the field changes no
issue.
"""

from __future__ import annotations

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import (
    DOMAIN,
    ISSUE_AGENT_BUDGET,
    ISSUE_BLOCKED,
    ISSUE_INSTALLATION_BUDGET,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .conftest import FakeApp, agent, setup_entry, wait_for

AGENT = "agent-1"


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)


def issues(hass: HomeAssistant) -> list[ir.IssueEntry]:
    return [
        issue
        for (domain, _ident), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
    ]


async def test_a_blocked_code_agent_raises_one_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 3
    fake_app.agents = [agent(blocked=["exception:ValueError:agent/a.py:handle"])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.issue_id == f"{ISSUE_BLOCKED}_{entry.entry_id}_{AGENT}"
    assert issue.translation_key == ISSUE_BLOCKED
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {"agent": "Heating", "count": "1"}
    # An empty list removes the issue.
    await fake_app.push({"type": "agent", "agent": agent(blocked=[])})
    await wait_for(hass, lambda: not issues(hass))
    # A new block raises it again; the removal of the agent removes it.
    await fake_app.push({"type": "agent", "agent": agent(blocked=["a", "b"])})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    await fake_app.push({"type": "agent_removed", "agent_id": AGENT})
    await wait_for(hass, lambda: not issues(hass))


async def test_the_issue_shows_no_text_of_the_agent_code(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """Agent code controls the fingerprint texts, and HA shows the issue as
    Markdown: the issue shows only the count."""
    fake_app.revision = 3
    link = "exception:[Open this](https://example.invalid):agent/a.py:f"
    fake_app.agents = [agent(blocked=[link, "`x`\n# y"])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.translation_placeholders == {"agent": "Heating", "count": "2"}
    shown = " ".join((issue.translation_placeholders or {}).values())
    assert "example.invalid" not in shown
    assert "`" not in shown


async def test_a_snapshot_without_the_field_keeps_the_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 3
    fake_app.agents = [agent(blocked=["a"])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    await fake_app.push({"type": "agent", "agent": agent()})
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1


async def test_a_hello_without_the_agent_removes_its_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 3
    fake_app.agents = [agent(blocked=["a"])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    fake_app.agents = []
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await wait_for(hass, lambda: not issues(hass))


async def test_the_removal_of_the_entry_removes_its_issues(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 3
    fake_app.agents = [agent(blocked=["a"])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issues(hass)


# --------------------------------------------- spent budgets (TASK-131)

AGENT_BUDGET = {
    "scope": "agent",
    "agent_id": AGENT,
    "budget_usd": 0.5,
    "spent_usd": 0.51,
    "resets_at": "2026-12-03T00:00:00+00:00",
}
INSTALLATION_BUDGET = {
    "scope": "installation",
    "budget_usd": 5.0,
    "spent_usd": 5.02,
    "resets_at": "2026-12-03T00:00:00+00:00",
}


def budget_issues(hass: HomeAssistant, key: str) -> list[ir.IssueEntry]:
    return [i for i in issues(hass) if i.translation_key == key]


async def test_a_spent_agent_budget_raises_one_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 5
    fake_app.agents = [agent(budgets=[AGENT_BUDGET])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.issue_id == f"{ISSUE_AGENT_BUDGET}_{entry.entry_id}_{AGENT}"
    assert issue.translation_key == ISSUE_AGENT_BUDGET
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    placeholders = issue.translation_placeholders or {}
    assert (placeholders["agent"], placeholders["budget"], placeholders["spent"]) == (
        "Heating",
        "0.50",
        "0.51",
    )
    assert placeholders["resets"].startswith("2026-12-0")
    # The budget is free again: an empty list removes the issue.
    await fake_app.push({"type": "agent", "agent": agent(budgets=[])})
    await wait_for(hass, lambda: not issues(hass))
    # A snapshot without the field changes no issue.
    await fake_app.push({"type": "agent", "agent": agent(budgets=[AGENT_BUDGET])})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    await fake_app.push({"type": "agent", "agent": agent()})
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1
    # The removal of the agent removes it.
    await fake_app.push({"type": "agent_removed", "agent_id": AGENT})
    await wait_for(hass, lambda: not issues(hass))


async def test_a_spent_installation_budget_raises_one_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """Each agent reports the spent installation budget; HA shows one
    issue. It clears when no snapshot reports it any more."""
    fake_app.revision = 5
    fake_app.agents = [
        agent(budgets=[INSTALLATION_BUDGET]),
        agent(id="agent-2", name="Lights", budgets=[INSTALLATION_BUDGET]),
    ]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.issue_id == f"{ISSUE_INSTALLATION_BUDGET}_{entry.entry_id}"
    assert issue.translation_key == ISSUE_INSTALLATION_BUDGET
    placeholders = issue.translation_placeholders or {}
    assert (placeholders["budget"], placeholders["spent"]) == ("5.00", "5.02")
    await fake_app.push({"type": "agent", "agent": agent(budgets=[])})
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1  # agent-2 still reports it
    await fake_app.push(
        {"type": "agent", "agent": agent(id="agent-2", name="Lights", budgets=[])}
    )
    await wait_for(hass, lambda: not issues(hass))


async def test_both_budgets_raise_two_issues_and_a_hello_clears_them(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 5
    fake_app.agents = [agent(budgets=[AGENT_BUDGET, INSTALLATION_BUDGET])]
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 2)
    assert len(budget_issues(hass, ISSUE_AGENT_BUDGET)) == 1
    assert len(budget_issues(hass, ISSUE_INSTALLATION_BUDGET)) == 1
    fake_app.agents = []
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await wait_for(hass, lambda: not issues(hass))


async def test_the_removal_of_the_entry_removes_the_budget_issues(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 5
    fake_app.agents = [agent(budgets=[AGENT_BUDGET, INSTALLATION_BUDGET])]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 2)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issues(hass)
