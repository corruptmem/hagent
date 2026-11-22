# Changelog

## 0.3.1

- Fix: HA OS could not load the app AppArmor profile. HA OS ships AppArmor
  parser 3.1.7, which has no abi 4.0. The profile now uses abi 3.0 and has
  no "userns" rule. The code sandbox needs a kernel that does not restrict
  unprivileged user namespaces. HA OS does not restrict them.

## 0.3.0

- One chat for each agent. The chat screen shows the whole history of the
  agent: chat messages in full, and turns from other sources as collapsed
  entries. Chat messages run one at a time. The setting
  `router.chat_max_lanes` is removed.
- Analysis workspace: each agent has a private folder with a quota. The
  data tools (`ha.get_history`, `ha.get_statistics`, `memory.*`,
  `knowledge.read`, `knowledge.list`) can write their full result to a
  file in it. New `memory.export_invocations` tool and `workspace` tool
  group. The agent view has a Workspace tab.
- Large tool results: the runtime writes the full result to the workspace
  and gives the model a summary from the summary model. Each agent can turn
  this off. A tool call can ask for the full result or for a file only.
- Code sandbox: the new `sandbox` tool group runs bash and Python code
  (pandas, numpy, scipy) on the agent workspace, with no network and a
  separate user for each workspace. The app ships an AppArmor profile for
  it. The Settings page shows whether the sandbox works and sets its
  default limits.

## 0.2.0

- One append-only history for each agent, in epochs. A change of the base
  prompt starts a new epoch with a summary of the old one. A change of the
  instructions also starts a review.
- New tools: `memory.read_turn`, and a search index that covers tool calls,
  summaries and update entries.
- Optional review model. Overridable review prompt and summary instructions.
- Prompt cache lifetime for each agent, and cache-write prices for each
  lifetime.
- Chat with an agent in the management UI. Approvals for chat turns appear in
  the chat. Manual review and compaction.
- Built-in admin agent with the new `manage` tool group and a read-only
  reference store.
- Management UI: a new look that follows the HA theme, inspect tabs on the
  agent view, token detail for each invocation, help text for every setting,
  and marks and reset actions for settings that differ from their defaults.
- Settings history with restore.

## 0.1.0

- First package of the hagent app for a local app install (amd64).
