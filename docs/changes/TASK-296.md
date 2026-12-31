- A new agent starts with `openai/gpt-6-luna` in place of `openai/gpt-5-mini`, which OpenAI
  no longer serves. An agent that exists keeps its model. When `allowed_models` names
  `openai/gpt-6-luna` itself, the order of the list decides the first model (TASK-296).
