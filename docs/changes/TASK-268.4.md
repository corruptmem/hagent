- An agent can call an `api` port of a linked agent through its channel:
  `/apis/<agent>/<port>/<path>`. The port is closed until its declaration has
  `peers: true`. Each existing port stays closed.
- hagent-cli has `agent list-ports` and `agent call`, and `port set` has
  `--peers`. Exit status 11 tells that the other agent answered with an HTTP
  error.
- The /peers panel shows each API call in one line, with the query and the two
  bodies after a click. The /status panel marks a port that is open to agents.
- The stored bodies of the calls to one agent have a total limit of 64 MiB. The
  oldest go first.
