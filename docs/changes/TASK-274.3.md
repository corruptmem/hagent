- `hagent-remote` is a command-line program for a computer outside hagent (TASK-274.3).
  It lists the agents, sends a message, waits for the reply, reads committed files and
  clones a repository. hagent serves it at `/hagent-remote`, with no session. It is one
  file and needs only Python 3.9 on macOS or Linux. A person signs in with a browser or
  with a short code. A script uses `HAGENT_URL` and `HAGENT_TOKEN`. See
  `docs/hagent-remote.md`.
