- A coding agent on another computer finds out by itself how to use hagent (TASK-298). Give it
  only the address of hagent. hagent serves `/llms.txt` and three skills at
  `/.well-known/agent-skills/index.json` (Agent Skills Discovery 0.2.0). They explain how to
  connect, how to send messages and read files, and how to propose a change with git.
- These texts need no session, and they hold nothing of your installation. With the login
  off, the answer is 404.
- Settings > Connected programs shows the address of these texts.
