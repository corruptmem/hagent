- The default agent has a new way to answer, for models that do better with it: the tool
  `reply`. Such a model sends each message with the tool, also in the middle of its work.
  All its other texts are remarks. Muse Ember 1.1 uses it. OpenAI models keep their labels,
  and the other models keep the rule that the last text is the answer.
- Channel: the final `PATCH /messages/<id>` takes `in_reply_to: null`. The message is then an
  ordinary one that the agent wrote before its answer. A `PATCH` with only `in_reply_to`
  makes such a message the answer later. `GET /self` has `early_replies: true` when the app
  knows both.
- The default agent learns three ways to wake itself when something ends: behind the
  command, with `waitpid` for a command that runs already, and with systemd for a file, a
  state or a time. The machine image has the Debian package `util-linux-extra` for `waitpid`.
