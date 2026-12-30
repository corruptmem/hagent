# Give agents plain rights on automations

## Context and Problem Statement

An automation is a rule of Home Assistant (HA). HA runs each automation with
full rights. Before this decision, only an agent with `admin` had a way to
change automations. The operator had no smaller right to give.

An agent that writes or starts an automation can reach entities outside its
scope. A scope is the list of entities that the agent can read or control. A
right that seems to limit the content would mislead the operator.

## Decision

The definition gets four rights in `tools.ha.automations`: `view`, `run`,
`propose` and `change`. Each one stands alone and is off by default.

- The app does not compare the content of an automation with the scope. The
  panel and the card say that HA runs it with full rights.
- With `propose`, a person approves each change. The person sees the difference and
  approves exactly this content.
- With `change`, the app writes with no question. Only the operator gives this
  right, and the panel asks for a confirmation. An agent cannot request it.
- The app keeps the content before each change. A person can restore it.
- No agent can delete an automation.
- The app writes through the config API of HA over REST. The integration needs no
  new version.

A proposal is a harness request. It uses the same card, expiry, decision and undo
as a request for more access.

The operator must read a proposal to know its effect. The app can only list
the names in it, and a template can hide more. HA has no write with a
condition. So an edit in the milliseconds between the last read and the write can
still be lost. The editor of HA has the same gap, so we accept it.

The approval is the permission of the person. It also works after the agent lost
the right to propose.

When HA gives no answer to a write, the app cannot know the result. It then blocks
each other change of this automation until HA shows the result, or until a person
ends the wait.

## Alternatives Considered

- Check the entities of the content against the scope. A template, a device, a script
  or a blueprint can reach any entity. The check would give a false limit.
- Use `admin` for all of it. The operator would give full access to let an agent
  propose one rule.
- Write through the integration. It would call the same code of HA, and each home
  would need an update of the integration first.
- Store the proposals in a table of their own. The app would then need a second card,
  expiry and undo with the same rules.
