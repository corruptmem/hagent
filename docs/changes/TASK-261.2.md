- A new machine agent starts from a template repository, the default template,
  when you name no other one. The New machine agent page shows its commit. The
  setting is in Settings, Machine agents, Template. An empty setting gives a
  machine with no template. Agents that exist do not change.
- A new machine agent can reach `pypi.org` and `files.pythonhosted.org`. You can
  remove these hosts on the page, or later in the permissions of the agent.
- The chat shows when the setup of a machine runs or fails, with the end of
  its output. A button runs the setup again.
- The log panel shows the agent of a template as the source `agent`.
- A copy of a machine agent starts from the template of its source. A copy
  with an SSH template is refused, because hagent no longer has its deploy key.
