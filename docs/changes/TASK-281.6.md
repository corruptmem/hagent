- The permanent service of the playground can use real models. It reads the keys from a
  private file of the user, and its agents can use only the models that its settings name.
  With no file, it uses the scripted model as before (TASK-281.6).
- A new agent gets a model that the setting `allowed_models` allows. When the list does not
  allow the built-in default model, the agent gets the first entry with no pattern. Before,
  the create of each new agent failed with such a list (TASK-281.6).
- A playground with a real key gets the current prices of OpenRouter. Before, the app
  refused a new OpenRouter model, because it knew no price (TASK-281.6).
