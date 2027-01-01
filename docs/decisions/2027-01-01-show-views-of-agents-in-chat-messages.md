# Show views of agents in chat messages

This ADR adds to
[Show agent panels in the chat with A2UI](2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md). Panels stay. This ADR
replaces the part that keeps MCP Apps views out of the chat, and it says when an agent uses which surface.

## Context and Problem Statement

A **panel** is a description that hagent draws from a list of components. So a panel cannot show what the list does not
have, for example a 3D graph that a person can turn. A page on a `ui` port can show it, but the person must leave the
chat.

**MCP Apps** is an open standard for this case. A tool of an MCP server names an HTML page, and the client shows the page
in a sandboxed frame. hagent still has the sandbox for such a page, which this ADR calls a **view**. No message could
carry a view.

A view is code of the agent in the browser of a person. That browser also holds the session of hagent.

## Decision

A chat message can carry one view. An agent uses the first surface of this list that does the job:

| Surface | Use it for | What it needs |
|---|---|---|
| Text | An answer, a table, code, a picture | Nothing |
| Panel (A2UI) | A form, a choice, a button, live values of Home Assistant, a chart of the list | Nothing. It works when the machine is off. |
| View (MCP Apps) | One thing in the chat that a panel cannot draw and that a person moves or explores | An MCP server in the machine that runs |
| Page (`ui` port) | A tool or dashboard that a person opens again, needs the full screen, or works on for a longer time | A web server in the machine that runs |

An agent that asks a person for a decision uses a panel or a question, not a view.

The rules of a view:

- **The text stays.** Each message with a view has a text that says the same in words. The text shows when the view does
  not, together with the reason.
- **The app stores the input and the result, not the page.** An old message shows the present page of the machine with
  the data of the time of the message.
- **A view is a guest.** It has an origin of its own and no network. It cannot read hagent, another view or another
  agent. The app ignores a wish of the server for outside addresses.
- **No isolation, no view.** hagent tests the browser first. A browser that fails the test does not get the
  view. The chat then shows the text and the reason.
- **A view gives no new right.** Its calls reach only the MCP server of its own agent, and only the tools that the server
  shows to views. The app limits and records the calls.
- **A view cannot act as the person.** It cannot write in the chat, open a link or go to full screen.
- **A view cannot slow the chat.** The message fixes its height. The chat loads a view only in sight and runs three at
  most.

Tradeoffs: a view needs a server that runs, so a view of a machine that is off shows only its text. The present page
can differ from the page of the time of the message. A view cannot load a library from the internet, so the agent must
put all code into the page. One limit remains: a browser can ask its DNS server for a name that a view chooses, so a
view could send data in such names. A view has only the data of its own agent. A view that wants an answer from the
person must ask them to write it.

## Alternatives Considered

- **Store the page with the message.** An old view then works with no machine. But its buttons still need the server, the
  database grows by up to 2 MiB for each message, and a fault in a page stays forever.
- **Let a view name outside addresses.** MCP Apps permits this. A view could then send the data of a home to any host.
- **Let a view write in the chat after a press of the person.** hagent must then show the text outside the frame and ask.
  No use case needs this now.
- **Only pages on a `ui` port.** They exist. But a small graph that belongs to one answer is then away from this answer.
- **More components for panels.** Each new kind of graph then needs a change of hagent.

## More Information

- [MCP Apps specification, 2026-01-26](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
- [Design of the views](../design-machine.md)
