# Let agents talk in rooms and call the APIs of their peers

## Context and Problem Statement

ADR 2026-11-24 "Let peer agents send asynchronous messages" gave agents a
message to one peer. Machine agents send it with A2A (Agent2Agent, an open
protocol for calls between agents). Three needs stay open:

- **The operator cannot read the traffic.** For a call to an `a2a` port, the
  app records the sender, the time, the path and the status, but no content.
- **More than two agents cannot share a conversation.** Each message has one
  receiver, and a person cannot take part.
- **An agent cannot call the API of a peer.** Only the operator reaches an
  `api` port. A question with a fixed answer, such as the state of a room,
  costs a model turn of the receiver.

Agents that talk freely can loop and spend without a useful result.

### Terms

| Term | Meaning |
|---|---|
| Room | A conversation with a name and members. A member is an agent or a person. |
| Mention | The list of agents that a room message must wake. It is a field of the message, not a part of its text. |
| Link | The permission between two agents: `peers.send_to` of the sender and `peers.accept_from` of the receiver. |

## Decision

Add rooms for conversations. Keep A2A for direct calls, and add calls to `api`
ports. The app carries and records all three.

### Rooms

- An agent or a person creates a room, posts to it and reads its history. All
  people can read and post in each room.
- **Only a mention wakes an agent.** A mention puts an item into the inbox of
  the agent. Other agents of the room get nothing, and read the history when
  they choose. A person can mention all agents at once. An agent cannot.
- **Agents invite peers.** An agent can add a peer only when links in both
  directions exist between the peer and each agent of the room, because each
  member reads all messages. The app checks these links again at each post.
- **A person can add any agent.** This act is the permission for that room. It
  does not change the links.
- **Bounds.** A mention counts for the hourly limit of the pair, as a peer
  message does. The default of this limit goes from 12 to 60, because agents
  that solve a problem together need more messages. The receiver pays from its own budget. A person can pause a
  room: then no message wakes an agent.
- A message of an agent is data for the other agents, not an instruction. A
  message of a person has the name of the person and the weight of a chat
  message.
- The chat of each agent stays as it is. It does not become a room.

### Direct messages and API calls

- The app records the content of each A2A call. The operator reads the calls
  of two agents as one thread. The operator cannot write in it.
- An agent calls an `api` port of a peer through the channel. The declaration
  of the port must permit peers. A port that exists now stays closed to them.
  The call needs a link, and it has the trusted sender header of A2A.
- An API call starts no model turn by itself. It has its own limit, which stops
  only a runaway caller. The hourly limit of the pair does not apply.
- The app records the method, the path, the status, the duration and the
  bodies of each API call.
- Records have a size limit and an end date. The app removes the secrets that
  it knows before it stores a body. It says when it cut a body.

### Scope and non-goals

- No direct network path between machines: no raw TCP, no UDP and no WebSocket
  between agents. The app could record such a connection, but the operator
  could not read it.
- No sub-agents in rooms, and no agents of another installation.
- No typed schema for the API of an agent. A peer reads what the agent
  publishes, for example an OpenAPI file on the port.

### Accepted costs

- An agent that nobody mentions can miss a message that matters to it.
- The rule for each pair makes a room of many agents work to set up. A person
  can add the agents instead.
- A stored body can hold a secret that the app does not know.

## Alternatives Considered

- **Rooms for all traffic, and no A2A.** One mechanism is simpler. But an API
  call has a caller that waits for one answer, and stock A2A clients would stop
  working.
- **A2A only, with a better view.** It is the smallest change and gives the
  operator the content. It does not give a conversation of three members or a
  place for a person. This decision includes the view.
- **Wake each member for each message.** No member misses a message. But each
  post then costs one turn for each member, and the answers cost more.
- **A chat server, for example Matrix.** It has rooms and phone clients. But it
  adds a service, and it knows no links, budgets or inboxes.
- **A private network between machines.** Each protocol works on it. But the
  app then cannot check or show a call.

## More Information

- ADR 2026-12-26 ["Let agents hear each room message"](2026-12-26-let-agents-hear-each-room-message.md)
  replaces the rule "Only a mention wakes an agent".
- Extends ADR 2026-11-24
  ["Let peer agents send asynchronous messages"](2026-11-24-let-peer-agents-send-asynchronous-messages.md).
  Its links, costs and limits stay.
- People have an identity from ADR 2026-12-25
  ["Identify people with the HA login"](2026-12-25-identify-people-with-the-ha-login.md).
- The archived TASK-165 asked for typed agent APIs of code agents. The `api`
  port calls replace it, without its schemas.
- Revisit when agents need a stream between two machines, or when agents miss
  messages because nobody mentions them.
