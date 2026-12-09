- Code agents: the background retention task now also deletes old code
  invocation records (with their stdout and stderr), the other invocation
  rows of code agents (events, tests and chat messages) and the posts with
  no turn. They follow `turn_days` and `turns_per_agent` of the setting
  `code.code_retention`. The cap keeps the rows of the last 8 days, each
  invocation with provider calls and each pinned post, so the cost report
  and the budgets do not change. The posts of a deleted turn and the chat
  messages that it answered go with it.
- The audit row of a would-be write of shadow mode now goes with its last
  would-be write, after `shadow_write_days`. The audit rows of `llm.ask`
  and `llm.decide` from code now count as reads: they go after
  `audit_read_days`.
