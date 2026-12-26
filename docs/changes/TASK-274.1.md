- Programs outside hagent, for example Claude Code, can connect to agents (TASK-274.1).
  Run `claude mcp add --transport http hagent https://<your hagent>/mcp`, then
  `claude mcp login hagent`. A page of hagent asks which agents the program can reach and
  what it can do. It can send messages, read the answers and read committed files.
- A message of a program shows its name and the person who connected it. It uses the normal
  budget of the agent, and it cannot answer a question or approve a request.
- This needs the login (`login.ha_url`). With the login off, no program can connect.
- New routes with no session, each with its own check: `/mcp`, `/oauth/token`,
  `/oauth/revoke`, `/oauth/device_authorization` and `/.well-known/...`.
