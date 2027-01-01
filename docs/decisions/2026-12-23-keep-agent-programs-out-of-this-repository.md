# Keep agent programs out of this repository

## Context and Problem Statement

hagent runs machine agents only (ADR 2026-12-18 "Run machine agents only"). A
machine is a system container that belongs to one agent. The app talks to it
only through the channel, an HTTP API on a socket in the machine.

This repository still holds programs that run in a machine:

- The default agent (`hagent_agent`) and its channel library
  (`hagent_machine`). The machine image contains them.
- The code-agent runner (`hagent_runner`) and the client library `hagent`
  (`client/`). They let the Climate agent and the Occupancy agent move to
  machines with no change of their code. The ADR of 2026-12-18 kept them for
  this reason.

This gives three problems:

- The app and the agents have one release. A change of the default agent needs
  a new image and a script that replaces files in each machine.
- An agent has root in its machine and can change its program. The next update
  then removes that change.
- The app tests use the source of the agents. So the contract between the app
  and an agent is not only the channel.

## Decision

This repository holds only the app, the HA integration, a plain machine image
and the documented channel API. No program that runs as an agent stays in it.
The operator decided this on 2026-12-23 (TASK-261).

- **Default agent.** `hagent_agent` and `hagent_machine` move to the public
  repository `hagent-default-template`. It is a normal machine template
  (design-machine section 19) with no special rights.
- **New machines.** A new machine agent starts from the default template when
  the person names no other one. The URL is the setting
  `machine.default_template`. An empty value gives a plain machine.
- **Ownership.** A machine owns its copy of the template. The agent can change
  it. The app never updates it. An update is a git merge in the machine.
- **Runner and client library.** They leave this repository with no successor.
  The Climate agent and the Occupancy agent each keep a copy in their own
  repository, together with a copy of the default agent.
- **Web access.** The egress allowlist of a new machine holds `pypi.org:443` and
  `files.pythonhosted.org:443`, because the template installs its packages at
  the first start. A person can remove them. (TASK-321 replaces this rule: a new
  machine has the switch for the standard list, see design-machine section 10.1.)
- **Contract.** The channel API is the only contract with an agent. The app
  tests use a small stand-in agent that knows only this API.

**Accepted costs.**

- The create of a machine agent needs the git host of the template, and its
  first start needs PyPI. Without them, no agent runs. The UI shows the error
  and offers a new try.
- The first start takes longer than with an agent in the image.
- A correction of the default agent does not reach the machines that exist.
  Each agent, or its operator, takes the update.
- A host on the allowlist is also a way out for data. PyPI takes uploads on
  another host (`upload.pypi.org`), which is not on the list.
- The Climate and Occupancy agents have two copies of the runner. Each one can
  change on its own.

## Alternatives Considered

- **Keep the default agent in the image.** A new machine works with no web
  access. But the three problems above stay.
- **Publish the agent as a package on PyPI.** The update is one command. But an
  agent that changes its own program then works against its package manager.
- **Keep the runner here for the two agents.** No work in the live machines. But
  the repository then keeps code for two installs of one operator.
- **Fork the template at each release of the app.** The versions of the app and
  the agent always match. But the channel already has a version and a list of
  its routes (`GET /self`), so the two need no common release.

## More Information

- Replaces the part of ADR 2026-12-18 "Run machine agents only" that keeps the
  default agent, the runner, the client library and the repository format. The
  other parts of that ADR stay.
- 2026-12-25: [ADR "Start machine agents from published images"](2026-12-25-start-machine-agents-from-published-images.md)
  replaces the parts about the template. A new machine starts from a published
  image that holds the agent and its packages.
- Backlog: TASK-261 and its subtasks.
- Revisit if installs with no access to a git host or to PyPI become a goal.
- [Keep the default agent with the app](2026-12-29-keep-the-default-agent-with-the-app.md)
  replaces the rule about the location of the default agent.
