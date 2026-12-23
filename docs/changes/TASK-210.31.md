- Machine agents: the app limits the memory that the requests of one agent can
  use. Before, one agent could use gigabytes of memory and stop the app for
  more than a second.
  - A JSON body has a limit of 100,000 values and 4 MiB. A model request keeps
    its limits of 1,000,000 values and 32 MiB.
  - The open requests of one agent hold at most half of the memory for all
    agents, and its requests other than model calls at most a quarter. Past a
    limit, a request gets `rate_limited` and the agent can send it again.
  - An upload ends after 30 s with no new part.
  - One agent can have 16 open HA WebSocket connections.
  - The HA WebSocket of the channel answers a message that is not JSON with an
    error. Before, it gave no answer.
- Machine agents: a large answer of the `mcp` port now arrives in full (at most
  8 MiB). Before, the app read only the first part, and the view got an error.
- Machine agents: the open requests of all agents together hold at most 128 to
  512 MiB. The default depends on the memory of the host, and
  `machine.held_mib` sets another value. The smallest supported host has 2 GiB.
  The app parses one large JSON body at a time for all
  agents. The default agent sends a call again when the app is full.
- A service call or a command with 4 MiB or more for Home Assistant now fails
  with `too_large`. Before, it closed the connection to Home Assistant for all
  agents.
- An event subscription that Home Assistant refuses no longer stops the
  connection for all agents or the app start. The app drops only this
  subscription. The Triggers view shows `denied` for the trigger, and a machine
  agent gets an error for the subscription. The app refuses new triggers for
  `state_reported` events.
- The app waits before it connects to Home Assistant again after a failed setup.
  Before, it connected again at once, many times in a second.
