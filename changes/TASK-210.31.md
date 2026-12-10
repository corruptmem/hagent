- Machine agents: the app limits the memory that the requests of one agent can
  use. Before, one agent could use gigabytes of memory and stop the app for
  more than a second.
  - A JSON body has a limit of 100,000 values and 4 MiB. A model request keeps
    its limits of 1,000,000 values and 32 MiB.
  - The open model calls of one agent hold at most 256 MiB together, and its
    other open requests 128 MiB. Past a limit, a request gets `rate_limited`
    and the agent can send it again.
  - One agent can have 32 open HA WebSocket connections.
  - The HA WebSocket of the channel answers a message that is not JSON with an
    error. Before, it gave no answer.
- Machine agents: a large answer of the `mcp` port now arrives in full (at most
  8 MiB). Before, the app read only the first part, and the view got an error.
