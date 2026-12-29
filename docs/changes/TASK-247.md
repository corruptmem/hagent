- Machine programs choose their model and reasoning effort. Ask the default
  agent in chat to change them. Permissions shows the allowed models, their
  availability and any effort limits. The relay enforces each limit.
  Existing machines keep their previous model and effort on an app upgrade.
  A copy of a machine agent keeps them too.
- An effort limit is a new field of the definition (`machine.effort_caps`). Only
  the management API can set or remove it. It holds only for the exact model key.
  A limit for a model that the app does not know or allow has no effect.
- When the app blocks the first model of a machine, the problem box shows the
  cause and the steps to another model. It also shows a call that an effort
  limit refused.
- To go back to an older release, first run the revert file
  `20261229173537_machine_legacy_models.sql`. Without it, the older release cannot
  list the agents. `components/hagentd/README.md` gives the steps.
