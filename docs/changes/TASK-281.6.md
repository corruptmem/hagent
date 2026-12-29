- The permanent service of the playground can use real models. It reads the keys from a
  private file of the user, and its agents can use only the models that its settings name.
  With no file, it uses the scripted model as before (TASK-281.6).
- When the setting `allowed_models` does not allow the built-in default model, a new agent
  gets the first entry that names one model with no pattern. Before, the create from the
  page failed with such a list. It still fails with a list that has only patterns and does
  not allow the default (TASK-281.6).
- A playground with a real key gets the current prices of OpenRouter. Before, the app
  refused a new OpenRouter model, because it knew no price (TASK-281.6).
