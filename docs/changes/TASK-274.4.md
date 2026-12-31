- A connected program can clone a repository of an agent and push a branch with git
  (TASK-274.4). Run `git clone https://<your hagent>/git/<agent ID>/<repository>.git` with the
  token of the program as the password. Then push a branch.
- The agent sees the branch in its own git origin and gets a message (TASK-299.2). The app
  never writes into the machine.
- The MCP tool `list_agents` gives `git_urls`.
- New routes with no session, each with its own check: `/git/<agent ID>/<repository>.git/...`.
- hagent limits what one connected program can use with git: 300 s of git time in an hour,
  256 MiB in upload, and a smallest average speed for a fetch. When a person ends an
  access, its transfers stop.
