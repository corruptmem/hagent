- The operator sees a problem for each inbox that no program reads for 5 minutes,
  also for a wrong name. The new problem `inbox_behind` shows an inbox where 20
  items or more each wait for 30 minutes although a program reads it. A problem
  has the new field `inbox` (TASK-266.3).
- The /inbox panel names the inbox of each item and counts the waiting items of
  each inbox. With only the inbox `default`, the panel looks as before. The answer
  of `GET api/agents/{id}/machine/inbox` has `inboxes` and `more_inboxes`
  (TASK-266.3).
- The ended events of one agent have at most 1 GiB. Past it, the app deletes the
  oldest ended events, and their keys are free sooner than after 30 days
  (TASK-266.3).
- The attribute `running` of the status sensor counts only the invocations of the
  inbox `default`, as the status does (TASK-266.3).
