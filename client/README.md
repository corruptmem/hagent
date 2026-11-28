# hagent client library

The code of a code agent uses this package to call the tools of the agent.
Each call goes to the app on the channel of the worker. The app runs the
scope check, the approval check, the budget and the audit log. See
`docs/design-code-first.md`, section 10.

The modules `ha`, `knowledge`, `llm`, `output`, `peer` and `_models` come
from the tool registry of the app. Do not edit them. After a change of a
code tool, run:

```
uv run python -m hagent_app.code.library
```
