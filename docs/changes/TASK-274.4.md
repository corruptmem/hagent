- A connected program can clone a repository of an agent and propose a change with git
  (TASK-274.4). Run `git clone https://<your hagent>/git/<agent ID>/<repository>.git` with the
  token of the program as the password. Then push a branch.
- The agent gets a message for each new commit of a proposal. It reads the change with
  `hagent-cli proposal bundle`, and it merges it or runs `hagent-cli proposal decline`. The
  app never writes into the machine.
- MCP has the new tool `list_proposals`, and `list_agents` gives `git_urls`.
- New routes with no session, each with its own check: `/git/<agent ID>/<repository>.git/...`.
- hagent limits what one connected program can use with git: 300 s of git time in an hour,
  256 MiB in upload, and a smallest average speed for a fetch. When a person ends an
  access, its transfers stop.
- Settings > Connected programs shows the proposed changes and their state.
