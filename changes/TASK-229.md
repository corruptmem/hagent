- Each model of the model catalogue has the field `has_key`: true when an
  API key is set for its provider. The app does not call the provider to
  test the key. `self.list_models` and `llm.list_models` give the field too.
  The chat model picker and the machine chat model panel show a model with
  no key as "No key" and do not let the operator pick it. A current choice
  with no key stays visible (TASK-229).
