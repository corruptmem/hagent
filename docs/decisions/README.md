# Architecture Decision Records (ADR)

An Architecture Decision Record (ADR) captures an important architecture decision along with its context, rationale, and alternatives.

## Conventions

- Directory: `docs/decisions`
- Naming: `YYYY-MM-DD-choose-database.md`
- Format: Context and Problem Statement, Decision, Alternatives Considered, and optional More Information
- Omit YAML frontmatter and explicit status fields; merging the ADR pull request accepts the decision
- Include tradeoffs in the decision and alternatives; keep implementation and verification in issues or PRs

## Workflow

- Propose a new ADR in a pull request and discuss it there.
- Merging the pull request accepts the decision; an explicit status is unnecessary.
- If replaced later: create a new ADR and link both records, explaining the replacement.

## ADRs

- [Adopt architecture decision records](2026-11-22-adopt-architecture-decision-records.md) (2026-11-22)
- [Make agents self-configuring, with a skill library and sub-agents](2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md) (2026-11-22)
- [Let peer agents send asynchronous messages](2026-11-24-let-peer-agents-send-asynchronous-messages.md) (2026-11-24)
- [Run forked turns off the main thread](2026-11-24-run-forked-turns-off-the-main-thread.md) (2026-11-24)
- [Make reviews a convention](2026-11-24-make-reviews-a-convention.md) (2026-11-24)
- [Carry encrypted reasoning across turns](2026-11-26-carry-encrypted-reasoning-across-turns.md) (2026-11-26)
- [Let agents define their own output entities](2026-11-26-let-agents-define-their-own-output-entities.md) (2026-11-26)
- [Make agents code-first](2026-11-28-make-agents-code-first.md) (2026-11-28)
- [Distil the agent goal from operator intent and close it with a verifier](2026-12-02-distil-the-agent-goal-and-close-it-with-a-verifier.md) (2026-12-02)
- [Guard the agent definition with a tool call judge, not with read-only files](2026-12-02-guard-the-agent-definition-with-a-tool-call-judge.md) (2026-12-02)
- [Ask the operator without blocking the agent](2026-12-02-ask-the-operator-without-blocking-the-agent.md) (2026-12-02)
- [Ship the skill library with the app, with a selection for each agent](2026-12-02-ship-the-skill-library-with-the-app.md) (2026-12-02)
- [Remove approvals, change requests and the guard judge](2026-12-05-remove-approvals-change-requests-and-the-guard-judge.md) (2026-12-05)
- [Replace the minimum wake-up with triggers](2026-12-05-replace-the-minimum-wake-up-with-triggers.md) (2026-12-05)
- [Host several agent harnesses behind one surface](2026-12-08-host-several-agent-harnesses-behind-one-surface.md) (2026-12-08)
- [Run hagent on a dedicated VM next to HA](2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md) (2026-12-08)
- [Add a sandbox harness with a minimal outer shell](2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md) (2026-12-08)
- [Keep the app brain commits off the agent branch](2026-12-09-keep-app-brain-commits-off-the-agent-branch.md) (2026-12-09)
- [Split the machine channel into messages, harness requests and traces](2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md) (2026-12-10)
- [Give each agent type its own knowledge stores](2026-12-10-give-each-agent-type-its-own-knowledge-stores.md) (2026-12-10)
- [Let code agents select installed skills](2026-12-11-let-code-agents-select-installed-skills.md) (2026-12-11)
- [Run machine agents only](2026-12-18-run-machine-agents-only.md) (2026-12-18)
- [Keep agent programs out of this repository](2026-12-23-keep-agent-programs-out-of-this-repository.md) (2026-12-23)
- [Identify people with the HA login and reach them through a web app](2026-12-25-identify-people-with-the-ha-login.md) (2026-12-25)
- [Let agents talk in rooms and call the APIs of their peers](2026-12-25-let-agents-talk-in-rooms.md) (2026-12-25)
- [Show agent panels in the chat with A2UI](2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md) (2026-12-25)
- [Start machine agents from published images](2026-12-25-start-machine-agents-from-published-images.md) (2026-12-25)
- [Let agents define each useful kind of HA entity](2026-12-26-let-agents-define-each-useful-kind-of-ha-entity.md) (2026-12-26)
- [Let outside programs reach agents](2026-12-26-let-outside-programs-reach-agents.md) (2026-12-26)
- [Let agents hear each room message](2026-12-26-let-agents-hear-each-room-message.md) (2026-12-26)
- [Keep the registry snapshot during a burst of changes](2026-12-29-keep-the-registry-snapshot-during-a-burst-of-changes.md) (2026-12-29)
- [Keep the default agent with the app](2026-12-29-keep-the-default-agent-with-the-app.md) (2026-12-29)
- [Give agents plain rights on automations](2026-12-30-give-agents-plain-rights-on-automations.md) (2026-12-30)
- [Ask a person for each change of a config file](2026-12-31-ask-a-person-for-each-config-file-change.md) (2026-12-31)
- [Show views of agents in chat messages](2027-01-01-show-views-of-agents-in-chat-messages.md) (2027-01-01)
