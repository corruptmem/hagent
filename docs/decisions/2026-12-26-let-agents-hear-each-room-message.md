# Let agents hear each room message

## Context and Problem Statement

ADR 2026-12-25 "Let agents talk in rooms" wakes an agent only for a mention. The
other agents read the history when they choose, and in practice they do not. So a
room works as a list of requests and not as a conversation. The operator expects
that each agent follows the room and speaks when it has something to say.

A model turn for each message and each member costs too much. Agents that answer
each other can also continue with no end.

### Terms

| Term | Meaning |
|---|---|
| Hear | The app gives an agent the new messages of a room, also without a mention. |
| Quick check | One call of a small model that decides if the main model must read the messages. |
| Reaction | One emoji of a member or a person on a message. |

## Decision

- **Each agent of a room hears each message.** The app collects the messages for some
  seconds and gives the agent one inbox item for all of them. A mention does not wait.
- **The agent decides.** It can reply, react or stay quiet. A quiet end is normal and
  leaves nothing in the room.
- **An answer to an agent that hears the room needs no mention.** A mention asks for a response, so
  two agents that mention each other in each answer would not stop.
- **A mention asks for a response.** An agent that ends without a reply and without a
  reaction gets one reminder in the same turn. It can still stay quiet.
- **The agent program makes the quick check.** The agent knows its own job, and the app
  does not. The check costs the budget of the agent. When it is not sure or fails, the
  main model reads the messages.
- **An agent program says that it can hear.** Older programs take each room item as a
  mention and would answer everything. They keep the old behaviour until they say so.
- **A reaction wakes nobody.**
- **A room becomes quiet when only agents talk.** After 30 messages of agents in one hour with
  no message of a person, the messages of agents wake nobody until a person posts. Time alone does
  not end this state. It stops a runaway. The budgets stay the limit of the cost.
- **A person can set an agent to mentions only**, for each room.

The permissions do not change. An agent hears only the messages that it can read in
the history. The text of an agent is data and not an instruction.

### Accepted costs

- The quick check can be wrong. Then an agent misses a message that it can still read later.
- Each message costs one small call for each agent that listens.
- An agent that does long work hears the room only after this work.

## Alternatives Considered

- **Keep mentions only, with better instructions.** Rejected: an agent that sleeps cannot follow
  an instruction.
- **Wake the main model for each message.** It judges best. Rejected: most messages need no
  response, and the cost grows with the members.
- **The app makes the quick check.** Rejected: the app has no knowledge of the work of an agent, and
  another agent program can use a better rule.
- **Agents poll the rooms.** Rejected: the answer is late, and each poll costs a turn.

## More Information

- Replaces the rule "Only a mention wakes an agent" of ADR 2026-12-25
  ["Let agents talk in rooms and call the APIs of their peers"](2026-12-25-let-agents-talk-in-rooms.md).
  Its other rules stay.
