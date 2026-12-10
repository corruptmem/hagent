- Machine agents: the chat no longer runs over AG-UI. The agent posts
  messages, drafts, steps and questions through its channel, and reads its
  work from an inbox with a lease and an ack: operator messages, answers,
  triggers, peer messages, invocations and wakes. An invocation ends when
  its item ends. A chat message also waits across a restart of the app. An
  operator cancel removes a message that the agent did not read yet.
  Questions are pins with choices; the operator answers
  them in the chat. New management routes give the chat entries, the
  answer of a question, the inbox items, the message options and the
  attachments (TASK-210.16).
- Machine agents: a message with `notify: "critical"` goes to the phones
  as a critical notice only when the definition sets
  `machine.notify_critical`. Otherwise it goes out as a normal notice.
- Machine agents: the port mode `agui`, the channel paths `/ui/events`
  and `/ui/thread`, and the AG-UI run records are removed. The migration
  drops the run tables and the `agui` ports.
- New `machine` options: `invocation_seconds` (the deadline of an
  invocation item, 60), and the attachment limits `file_mib` (25),
  `agent_files_gib` (1), `install_files_gib` (10) and
  `agent_uploads_per_hour` (120).
- Code agents: the retention now keeps a pinned chat post, as TASK-214
  intended. Before, it compared the post ID with the `post-<ID>` of the
  pin, so it deleted pinned posts with the other free posts.
- Machine agents: the operator messages and the agent messages of the chat
  follow the same retention rule, the limits `turn_days` and
  `turns_per_agent` of `code_retention`. Their files go with them.
- Machine agents: a release before this one cannot run on the migrated
  database, because the migration drops the AG-UI run tables. To go back,
  restore the database backup from before the update.
