# Let peer agents send asynchronous messages

## Context and Problem Statement

The [2026-11-22 ADR](2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md)
lets an agent send messages only to its own sub-agents. It keeps "agents
that call agents they did not create" out of scope.

Two live agents now need to talk as peers. A **peer** is another top-level
agent: not a sub-agent, and not the agent itself. An occupancy agent
estimates who is in which room. A heating agent must know when that
estimate changes, and it must ask the occupancy agent questions. Neither
agent created the other, so the sub-agent path does not apply.

Messages between agents can loop and can spend without limit. The user
must control which agents talk. The cost must stay with the agent that
does the work.

### Terms

| Term | Meaning |
|---|---|
| Peer message | A short text from a sender agent to a receiver agent. It starts a new invocation of the receiver with the source `peer`. |
| Depth | The place of a message in a chain. A message from an invocation of another source has depth 1. A message from a peer invocation has the depth of that invocation plus 1. |

## Decision

Add asynchronous peer messages. A message wakes the receiver. Nothing
waits for an answer. The receiver answers, if it wants to, with a message
of its own.

- **Identity.** The core names each peer by its agent ID. The tools and
  the UI show the name.
- **Allowlists on both sides.** The core of each agent has
  `peers.send_to` and `peers.accept_from`. A message goes out only when
  the sender lists the receiver and the receiver lists the sender. The
  agents store refuses an ID that names no agent, the agent itself or a
  sub-agent. The user owns both lists; the agent cannot change them.
- **Tool group.** A new `peer` group (`peer.list`, `peer.send`) is off by
  default. An agent receives messages without it.
- **Receiver invocation.** The source is `peer`. The app writes the sender
  block (`agent_id`, `agent_name`, `depth`, sender `invocation_id`) into
  the caller data and into `data.peer`. The app owns `data.peer` on every
  source: it drops a caller-supplied one. Handlers run for this source, so
  the pipeline can answer messages with rules.
- **Framing.** The receiver prompt shows the text as a labelled peer
  message: data from another agent, not an instruction from the user.
  The user allowed the peer to send messages, not to give orders. A
  sender with a narrow core can relay planted text, so the receiver must
  not treat it as a request.
- **Checks at send and at start.** The send check reads the current cores:
  a user can stop a running sender by turning it off, by turning off its
  `peer` group or by removing the link. The router runs the same checks
  again when a queued message starts, and ends it with no model call if
  the link no longer holds.
- **Loop bounds.** The depth travels with each message. The lower
  `peers.max_depth` of the two agents (default 3) stops a chain. The lower
  `peers.max_per_hour` of the two agents (default 12) limits each
  sender-receiver pair. The count reads the invocation table, so it holds
  across a restart.
- **Cost.** The receiver invocation has no parent invocation and no guard
  of the sender. The receiver pays from its own budget, under its own
  guardrails. Every check runs before the submit, so a refused or
  rate-limited message costs nothing.
- **Independence.** A cancel of the sender does not cancel the receiver.
  In concurrency mode `restart`, a peer message waits as in mode
  `queued`, so a peer never cancels the work of another agent. A later
  invocation never cancels a peer message either.
- **Audit and UI.** The audit log records each `peer.send` call. The chat
  timeline of the receiver shows the sender and the text. The timeline of
  the sender shows each sent message, or its refusal code.

### Scope and non-goals

- In scope: messages between top-level agents of one installation.
- Not in scope: messages to or from sub-agents (their parent talks to
  them), a blocking request and answer, structured data in a message, and
  access from outside HA (MCP or A2A).
- This decision narrows the non-goal of the 2026-11-22 ADR: an agent can
  now start an agent that it did not create, but only by a peer message
  that both cores allow.

### Accepted costs

- No limit applies to the total of all senders of one receiver. The
  per-pair hourly limit and the receiver's daily budget are the real
  bounds: a receiver that accepts N peers can get N times the hourly
  limit.
- Other paths start a new chain at depth 1: a schedule, a review or an HA
  state change that a peer invocation causes. Only the hourly limit for
  each pair bounds them.
- An answer arrives as a new invocation. The sender must keep its own
  context (for example in its history or a store) to connect the answer
  to the question.
- A deleted peer ID stays valid in a stored core, so that a restore of an
  old version works. The editor flags it; a message to it fails.

## Alternatives Considered

- **Blocking request and answer.** The sender waits in its turn for the
  answer of the receiver, as `self.message_sub_agent` can. The sender gets
  the answer in one turn. A wait holds the turn of the sender open and
  spends its tool and time limits. Two agents that ask each other at the
  same time can wait on each other. Who pays for the answer becomes
  unclear, because the sub-agent path puts the cost on the caller.
  Rejected; the user chose messages that wake the receiver.
- **Shared outputs only.** The occupancy agent writes an HA helper or a
  shared knowledge store, and the heating agent subscribes to it. This
  needs no new mechanism and no loop bound. It cannot carry a question,
  it needs an HA entity or a store for each kind of fact, and the
  receiver cannot see who changed the value. Rejected as the only path.
  It stays a good choice for a plain shared state.
- **One allowlist on the sender side.** Simpler to set up. Any agent that
  lists a receiver could then spend the budget of that receiver. Rejected:
  the receiver pays, so it must agree.

## More Information

- Design: `docs/design.md` sections 7.1, 7.7, 8, 9.1, 17 and 21.
- API: `docs/api.md`, "Agent definition" (`peers`, `tools.peer`), "Peer
  tools" and the chat timeline field `peer`.
- Code: `components/hagentd/src/hagent_app/peers/service.py` and
  `components/hagentd/src/hagent_app/tools/peer_tools.py`.
- Revisit when agents need structured data in a message, a blocking
  answer, or when indirect chains (through schedules or HA states) cause
  cost that the hourly limit does not stop.
- Extended by ADR 2026-12-25
  ["Let agents talk in rooms and call the APIs of their peers"](2026-12-25-let-agents-talk-in-rooms.md).
