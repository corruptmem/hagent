- The permanent service of the playground can use real models. It reads the keys from a
  private file of the user, and its agents can use only the models that its settings name.
  With no file, it uses the scripted model as before (TASK-281.6).
- When the setting `allowed_models` does not allow the built-in default model, the first
  model of a new agent is the first entry that names one model with no pattern. If the list
  has only patterns, it is the first match in the model catalogue. Before, the create from
  the page failed with such a list (TASK-281.6, TASK-247).
- A playground with a real key gets the current prices of OpenRouter. Before, the app
  refused a new OpenRouter model, because it knew no price (TASK-281.6).
