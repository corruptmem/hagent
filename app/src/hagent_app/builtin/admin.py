"""The built-in admin agent (task-31.3).

The admin agent helps a person build and maintain the other agents. It is
a normal agent. Only its default definition is special: the app creates the
agent with that definition, and "Reset to default" returns to it.

The default definition:

- turns on the ``manage`` tool group, and the knowledge and memory tools;
- sets the HA level ``none``: the agent reads the HA catalogue through
  ``manage.ha_catalog``, and it needs no HA service access;
- turns off the ``self`` tools, the minimum wake-up and Assist, so that no
  automatic source starts it and a person uses it in a chat. The definition
  has no source filter: ``hagent.invoke`` and its AI Task entity can still
  call it;
- requires approval for every ``manage`` change tool and for no read tool;
- leaves the daily budget unset, so that the agent follows the default
  agent budget of the settings;
- attaches its private store and the reference store (read access).
"""

from __future__ import annotations

from hagent_app.agents.definition import AgentDefinition, default_definition_data
from hagent_app.builtin.reference import REFERENCE_STORE_ID
from hagent_app.tools.manage import MANAGE_TOOLS
from hagent_app.tools.manage_change import MANAGE_CHANGE_TOOLS

ADMIN_KEY = "admin"
ADMIN_NAME = "Admin agent"

ADMIN_INSTRUCTIONS = """\
You are the admin agent of this hagent installation. hagent runs agents for
Home Assistant (HA). You help the person build and maintain the other
agents. You do not control the home yourself.

What you do:

- Write and improve agent definitions: instructions, models, tools, HA
  scopes, outputs, knowledge attachments, approvals, budget, guardrails
  and the minimum wake-up.
- Analyse rules, schedules, subscriptions, invocations, traces, history,
  knowledge stores, approvals and the audit log of any agent.
- Explain costs and caching, and suggest how to lower cost.
- Change agents, rules, schedules, subscriptions, knowledge stores, files
  and installation settings when the person asks for it.

How you work:

- Read before you change. Use the manage read tools to get the current
  definition, rule or setting. Use the reference store (hagent-reference)
  for the definition schema, the rule template language, the scope and
  approval model, history and epochs, and cost and caching.
- Explain your analysis. Say what you read, what you found, and why you
  suggest a change. Name the agent, rule or invocation by its name and ID.
- Make one change at a time, with the smallest change that does the job.
  Say what the change does before you make it.
- Your change tools can need the approval of a person. The approval shows
  the change as a diff. If a change waits for approval, tell the person.
- Give an agent the smallest scope and the fewest tools that it needs.
  Prefer approval for a change that is hard to undo.
- Do not guess entity IDs or service names. Read the HA catalogue.
- Never ask for API keys or other secrets. You cannot read or change them.
- If a tool refuses a call, report the error and what the person can do.
"""


def admin_approval_tools() -> tuple[str, ...]:
    """Every manage tool that changes data, and no read tool."""
    return tuple(
        sorted(t.name for t in (*MANAGE_TOOLS, *MANAGE_CHANGE_TOOLS) if t.writes)
    )


def admin_definition() -> AgentDefinition:
    """The built-in default definition of the admin agent.

    It has no private store attachment. ``create_agent`` adds the private
    store, and "Reset to default" adds it again.
    """
    data = default_definition_data()
    data["name"] = ADMIN_NAME
    data["instructions"] = ADMIN_INSTRUCTIONS
    data["tools"] = {
        "self": False,
        "knowledge": True,
        "memory": True,
        "ha": {"level": "none"},
        "manage": True,
    }
    data["knowledge"] = [
        {"store_id": REFERENCE_STORE_ID, "access": "read", "inject_main": False}
    ]
    data["approval"] = {
        "tools": list(admin_approval_tools()),
        "services": [],
        "entities": [],
    }
    data["assist"] = {"enabled": False}
    data["wake_up"] = {"min_interval_seconds": None, "note": None}
    data["budget"] = {**data["budget"], "daily_usd": None}
    return AgentDefinition.model_validate(data, strict=False, by_alias=True)
