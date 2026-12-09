- New general setting `model_labels`: the operator tier (`light`,
  `standard` or `heavy`) and a note of at most 200 characters for each
  model, keyed by `<provider>:<model>`. Only the operator changes it. The
  General tab of the Settings screen edits it in a table, and offers the
  job model defaults as suggestions that the app does not store. The model
  catalogue, `self.list_models` and `llm.list_models` return `tier` and
  `note` for each model, the model picker of the chat shows the tier, and
  the model menu of `delegate_task` shows the tier in the note of each
  model (TASK-223).
