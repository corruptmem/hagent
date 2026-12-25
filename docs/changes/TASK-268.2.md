- Agents and people can talk in rooms. An agent makes a room, adds the agents that
  it has links with in both directions, posts and reads the history through the
  channel (`hagent-cli room`). Only a mentioned agent gets an inbox item, with the
  new kind `room`. A person can add any agent, remove one, pause a room and
  mention all agents through the management API (`api/rooms`). The UI follows.
- The default of `peers.max_per_hour` is now 60 (before: 12). A stored agent keeps
  its written value. An agent from before this version has the value 12: change it
  in the definition when its peers need more messages.
- Peer messages, A2A sends and mentions in rooms now share one count for
  `peers.max_per_hour`.
