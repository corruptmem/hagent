- Settings: the page of an unavailable agent type shows the reason and a
  "Check again" action (TASK-210.10). The new route
  `POST api/harnesses/{kind}/check` runs the check of that agent type in a
  thread. A check that passes after a start without the machine runtime
  says `restart_needed`: restart the app to start the harness.
- Machine agents: a chat row of an invocation of a machine agent says
  "Answered by the machine", not "Agent turn" (TASK-210.10).
- Machine agents: the view proxy puts the view policy after the `<head>`
  tag, not after a `<header>` tag (TASK-210.10).
- `GET api/harnesses`: the machine harness has the new feature `inbox`
  (TASK-210.10).
