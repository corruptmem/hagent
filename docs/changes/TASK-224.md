- The goal verifier and the trajectory judge write one row for each verdict
  and each review (table `code_goal_outcomes`), with the invocation ID of
  the turn and the provider and the model of the turn. The `usage` block of
  the model catalogue, `self.list_models` and `llm.list_models` gets
  `outcomes`: the verifier acceptance rate and the steers per judged turn
  for each model, `null` below 20 verdicts or judged turns. The code
  retention deletes the rows of a turn with the turn (TASK-224).
