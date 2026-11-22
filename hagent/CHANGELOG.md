# Changelog

## Unreleased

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
