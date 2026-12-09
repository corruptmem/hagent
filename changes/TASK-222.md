- The model catalogue (`GET api/models/catalogue`), `self.list_models` and
  `llm.list_models` give a `usage` block for each model: the measured use
  of the model by all agents in the last 7 or 30 days, for each purpose
  (calls, error rate and error classes, time to first token, decode rate,
  USD per call). A figure is `null` below 20 samples. The new arguments
  `usage` (`none`, `7d`, `30d`) and `purpose` choose the window and one
  purpose. The app caches the figures for 10 minutes. A new index on
  `provider_calls` serves the query (TASK-222).
- The model menu of `delegate_task` shows the mean cost of one sub-agent
  call of each model, with the call count of the last 7 days. The figures
  change once a day, so the prompt cache of a turn stays. The
  `delegate_task` guidance and the `llm.ask` description tell an agent to
  compare models with `llm.list_models`.
