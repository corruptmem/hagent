# Show agent panels in the chat with A2UI

The ADR [Show views of agents in chat messages](2027-01-01-show-views-of-agents-in-chat-messages.md) adds to this
decision. A message can also carry an MCP Apps view since then. That ADR says when an agent uses which surface.

## Context and Problem Statement

A **panel** is an interactive view that an agent shows in a chat message, for example a status card, a form or a
chart. The chat has no panels since the channel split of 2026-12-10. The app still has code for MCP Apps views, but no
message can carry such a view. The ADR
[Split the machine channel into messages, harness requests and traces](2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md)
left the carrier of rich views to a later decision.

Two open standards exist:

- **MCP Apps**: a tool of an MCP server names an HTML page. The client shows the page in a sandboxed frame. The page
  calls the tools of the server through the client.
- **A2UI**: the agent sends a description of the panel as data. The client draws it from a **catalog**, a list of
  components that the client permits.

## Decision

The chat shows panels with A2UI.

- A message carries the panel. The app stores the panel with the message, so an old chat still shows it.
- The UI of hagent draws the panel in its own style. The panel runs no code of the agent.
- An action of a person, for example a button press, goes into an inbox of the agent as one item. The item names the
  person. An agent that must answer fast can name an inbox that a program reads with no model call.
- A panel gives an agent no new right. Each HA call after an action passes the scope check as before.
- The message has its own format around the A2UI data, so that a new A2UI version does not change the channel.

The app system that exists stays as it is for now: the pages that an agent hosts on a `ui` port, and the code for MCP
Apps views with the port mode `mcp`. An agent that needs a page of its own uses a `ui` port.

Tradeoffs: a panel shows only the components of the catalog. An action that starts a model turn takes seconds and has a
cost. A2UI 1.0 is new, and its React renderer has no 1.0 release, so upgrades will need work.

## Alternatives Considered

- **MCP Apps in the chat.** A panel action calls the server with no model, and a panel can show any HTML. But each
  agent with panels must run a server. When the server is off or its tools change, the buttons of old panels fail. The
  code of the agent needs strong isolation in the browser.
- **Only pages on a `ui` port.** They exist and can show anything. But they are not part of the chat, and they do not
  keep the state of the time of a message.
- **An own panel format.** It has no outside changes. But each agent and model must learn it, and hagent must design
  each component.

## More Information

- [A2UI 1.0 specification](https://a2ui.org/specification/v1.0-a2ui/)
- [MCP Apps specification](https://modelcontextprotocol.io/seps/1865-mcp-apps-interactive-user-interfaces-for-mcp)
