"""Tests of the repair issue of a blocked code agent (link revision 3,
TASK-66.8.1), of the repair issues of spent budgets (link revision 5,
TASK-131), and of the repair issue of the approval delivery (link revision
7, TASK-138), of the repair issue of a low credit balance (link
revision 12, TASK-186), and of the repair issue of a large database (link
revision 13, TASK-219).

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
    ISSUE_APPROVAL_DELIVERY,
    ISSUE_BLOCKED,
    ISSUE_DATABASE_SIZE,
    ISSUE_INSTALLATION_BUDGET,
    ISSUE_LOW_CREDIT,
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


DUPLICATE = (
    "approver 0123456789abcdef0123456789abcdef: notify.mobile_app_phone "
    'matches 2 mobile_app devices, not exactly 1: "Phone" (device d1), '
    '"Phone" (device d2)'
)


async def test_an_approval_delivery_problem_raises_one_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-138: the hello and the message ``approval_delivery`` raise one
    issue for the installation; an empty list removes it; a hello without
    the field changes nothing."""
    fake_app.revision = 7
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(fake_app.sockets))
    assert not issues(hass)
    await fake_app.push(
        {"type": "approval_delivery", "problems": [DUPLICATE, "a `b`\n# c"]}
    )
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.issue_id == f"{ISSUE_APPROVAL_DELIVERY}_{entry.entry_id}"
    assert issue.translation_key == ISSUE_APPROVAL_DELIVERY
    assert issue.severity == ir.IssueSeverity.ERROR
    assert issue.is_fixable is False
    placeholders = issue.translation_placeholders or {}
    assert placeholders["count"] == "2"
    # Each problem is one line of code text: no backtick, no line break.
    assert placeholders["problems"] == f"- `{DUPLICATE}`\n- `a 'b' # c`"
    await fake_app.push({"type": "approval_delivery", "problems": []})
    await wait_for(hass, lambda: not issues(hass))


async def test_a_hello_sets_the_approval_delivery_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 7
    fake_app.hello_extra = {"approval_delivery": [DUPLICATE]}
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    # A hello without the field keeps the issue.
    fake_app.hello_extra = {"approval_delivery": None}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1
    # A hello with an empty list removes it.
    fake_app.hello_extra = {"approval_delivery": []}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await wait_for(hass, lambda: not issues(hass))
    # The removal of the entry removes a raised issue.
    await fake_app.push({"type": "approval_delivery", "problems": [DUPLICATE]})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issues(hass)


async def test_the_issue_shows_at_most_20_problems(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 7
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(fake_app.sockets))
    await fake_app.push(
        {"type": "approval_delivery", "problems": [f"p{i}" for i in range(25)]}
    )
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    lines = (issue.translation_placeholders or {})["problems"].split("\n")
    assert len(lines) == 21
    assert lines[-1] == "- 5 more"


LOW = {"low": True, "balance_usd": 3.456, "threshold_usd": 5.0}


async def test_a_low_credit_balance_raises_one_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-186: the message ``credit`` with ``low`` raises one issue for
    the installation; a state that is not low (a top-up) removes it."""
    fake_app.revision = 12
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(fake_app.sockets))
    assert not issues(hass)
    await fake_app.push({"type": "credit", "credit": LOW})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.issue_id == f"{ISSUE_LOW_CREDIT}_{entry.entry_id}"
    assert issue.translation_key == ISSUE_LOW_CREDIT
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {"balance": "3.46", "threshold": "5.00"}
    await fake_app.push(
        {
            "type": "credit",
            "credit": {"low": False, "balance_usd": 25.0, "threshold_usd": 5.0},
        }
    )
    await wait_for(hass, lambda: not issues(hass))


async def test_a_hello_sets_the_low_credit_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 12
    fake_app.hello_extra = {"credit": LOW}
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    # A hello without the field (an older app) keeps the issue.
    fake_app.hello_extra = {"credit": None}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1
    # A hello before the first read of the app (low null) keeps the issue.
    fake_app.hello_extra = {
        "credit": {"low": None, "balance_usd": None, "threshold_usd": 5.0}
    }
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1
    # A hello with a balance that is not low removes it.
    fake_app.hello_extra = {"credit": {"low": False}}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await wait_for(hass, lambda: not issues(hass))
    # The removal of the entry removes a raised issue.
    await fake_app.push({"type": "credit", "credit": LOW})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issues(hass)


LARGE = {"large": True, "used_mb": 5120.4, "file_mb": 12000.0, "threshold_mb": 4096}


async def test_a_large_database_raises_one_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """TASK-219: the message ``database`` with ``large`` raises one issue for
    the installation; a state that is not large (after a prune) removes
    it."""
    fake_app.revision = 13
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: bool(fake_app.sockets))
    assert not issues(hass)
    await fake_app.push({"type": "database", "database": LARGE})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    [issue] = issues(hass)
    assert issue.issue_id == f"{ISSUE_DATABASE_SIZE}_{entry.entry_id}"
    assert issue.translation_key == ISSUE_DATABASE_SIZE
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {
        "used": "5120",
        "file": "12000",
        "threshold": "4096",
    }
    await fake_app.push(
        {
            "type": "database",
            "database": {**LARGE, "large": False, "used_mb": 2000.0},
        }
    )
    await wait_for(hass, lambda: not issues(hass))


async def test_a_hello_sets_the_database_issue(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    fake_app.revision = 13
    fake_app.hello_extra = {"database": LARGE}
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    # A hello without the field (an older app) keeps the issue.
    fake_app.hello_extra = {"database": None}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1
    # A hello before the first read of the app (large null) keeps the issue.
    fake_app.hello_extra = {"database": {**LARGE, "large": None}}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await hass.async_block_till_done()
    assert len(issues(hass)) == 1
    # A hello with a size that is not large removes it.
    fake_app.hello_extra = {"database": {"large": False}}
    connects = fake_app.connects
    await fake_app.drop()
    await wait_for(hass, lambda: fake_app.connects > connects)
    await wait_for(hass, lambda: not issues(hass))
    # The removal of the entry removes a raised issue.
    await fake_app.push({"type": "database", "database": LARGE})
    await wait_for(hass, lambda: len(issues(hass)) == 1)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issues(hass)
