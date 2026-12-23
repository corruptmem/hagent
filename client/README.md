# hagent client library

The code of an agent repository (`agent.toml` and `handle()`) uses this
package to call the tools of the agent. The code-agent runner runs the
repository in the machine of the agent, and sends each call to the app on the
channel of the machine. The app runs the scope check, the budget and the audit
log. See `docs/design-code-first.md`, section 10, and
`docs/design-machine.md`, section 20.

The modules `ha`, `knowledge`, `llm`, `output`, `peer` and `_models` come
from the tool registry of the app. Do not edit them. After a change of a
code tool, run:

```
uv run python -m hagent_app.client_library.generate
```
