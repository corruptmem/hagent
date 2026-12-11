- The chat and the `/status` panel of a machine agent warn when its machine runs
  and the agent does not read its inbox for 5 minutes while an item waits. The
  warning shows the last read and the next step. `GET machine/problems` has the
  new code `inbox_not_read` and the new field `last_read` (TASK-210.33).
