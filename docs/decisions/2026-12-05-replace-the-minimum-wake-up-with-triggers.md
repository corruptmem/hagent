# Replace the minimum wake-up with triggers

## Context and Problem Statement

Before this decision, an agent had four ways to start work on its own:

- a **schedule** (a timer, a cron expression or an interval);
- a **subscription** (HA state changes or another HA event type);
- the **minimum wake-up** of a pipeline agent: an interval in the core.
  If the fallback had no invocation for the interval, the app invoked it
  with the source `review` (ADR 2026-11-22, ADR 2026-11-24 "Make reviews
  a convention");
- the **wake** of a code agent: `[wake]` in `agent.toml`, or a default
  turn 24 hours after the last turn (ADR 2026-11-28).

A schedule with `review: true` was a fifth form: a schedule that also
asked for a review. Each form had its own fields, code path, UI and
tools. The minimum wake-up was the one special trigger, and the agent
could not change it, because it was in the core.

The operator decided (2026-12-05): "Rename it to just triggers where
events and time are types of trigger. Have it so that the trigger can
include instructions which is passed in with the message. Have a delivery
setting which lets you decide whether it either delivers to the code or
to the conversation. Get rid of the special case minimum wake up - that's
now just a time trigger that delivers to the conversation with particular
set of instructions."

### Terms

| Term | Meaning |
|---|---|
| Trigger | A time or an HA event that starts work for an agent. |
| Time trigger | A trigger with a cron expression, an interval or one run time. |
| Event trigger | A trigger on state changes of named entities, or on another HA event type. |
| Delivery | Where a trigger goes: `code` (the handlers of a pipeline agent, `handle()` of a code agent) or `conversation` (a turn of the agent model, without the code). |
| Instructions | Optional text of a trigger, at most 4,000 characters. It goes with the message of each fire. |
| Wake-up | A time trigger that delivers to the conversation, with instructions to check and improve the agent. |

## Decision

One concept, the **trigger**, replaces schedules, subscriptions, the
minimum wake-up and the wake of a code agent.

- A trigger has an ID, a type (`time` or `event`), the fields of its type,
  optional instructions, a delivery (default `code`), optional data, and
  an enabled flag. A time trigger with code delivery can also set the
  **review mark** (`review: true`). See "Amendment: the review mark".
- A code delivery works as schedules and subscriptions did. The
  invocation keeps the source `schedule` or `event` and the old data
  blocks, and adds a `trigger` block with the instructions.
- A conversation delivery is a turn of the agent model. The code does not
  run. A pipeline agent gets an invocation with the source `review` and
  the reason `trigger`, which skips the handlers. A code agent gets a turn
  with the wake reason `trigger`. The request text is the instructions,
  else the wake-up note of the settings or the built-in default.
- The minimum interval and the skip of a turned-off agent apply to both
  deliveries, also to a conversation delivery of an event trigger. The
  missed-run policy differs: a code delivery that is more than 10
  minutes late at the start of the app is skipped, and a conversation
  trigger runs once, whatever the delay. Fires of one trigger merge:
  a code delivery through the merge of the router (coalesced
  invocations), a conversation delivery to a code agent in its pending
  wake, and a conversation delivery to a pipeline agent in the router: a
  further fire joins the turn of the same trigger that still waits.
- The core has no wake-up field. The app has no special wake-up code
  path. A new code agent repository holds a wake trigger (24 hours,
  conversation, fixed instructions). The agent or the operator can
  change or delete it.
- The tools, the routes, the UI and `agent.toml` use the name trigger.
  An old kind or tool name fails with the code `renamed`, and the error
  names the new kind or tool. `agent.toml` reads the old names and the
  app writes the file again with `[[triggers]]`.

**Migration.** Migration `20261205122555_triggers` changes each stored
schedule and subscription into a trigger. A schedule with `review: true`
becomes a time trigger with code delivery and the review mark. Each live pipeline agent with a minimum
wake-up gets the trigger `wakeup-<agent ID>` with the same interval and
`wake_up.note` as its instructions. Backup tables keep the old rows, and
a revert file puts them back.

## Alternatives Considered

- **Keep the minimum wake-up and add instructions to it.** This keeps a
  second code path, a core field and a special UI row. The operator asked
  to remove the special case. Rejected.
- **New sources `trigger` and `conversation`.** Rules, statistics, the
  backtest and the rollback match on the sources `schedule`, `event` and
  `review`. New sources would change their counts, and each stored rule
  would need a change. Rejected: the delivery chooses the route, and the
  sources keep their meaning.
- **Keep `review: true` as a third delivery (code with a review flag).**
  The flag sent a fire through the handlers and to the fallback with the
  wake-up note when no handler answered. Conversation delivery covers the
  purpose with one rule. Rejected as a delivery. The amendment below
  keeps the flag as a field of a code delivery.

## Consequences

- An agent can see, change and delete its own wake-ups. The operator can
  set them through the `manage` tools.
- A wake-up interval counts from the start of the app and from each fire,
  not from the last fallback invocation. A busy fallback still gets its
  wake-up turns. An idle agent gets the same number of wake-up turns as
  before.
- A migrated `review: true` schedule keeps code delivery and the review
  mark. A handler that matches `data.review` still gets its fires (see
  the amendment).
- A sub-agent has no wake-up bound against its parent any more. The
  scheduling limits of the core still bound its triggers.
- A migrated wake-up trigger counts toward `scheduling.max_schedules`. An
  agent at the limit cannot create a new trigger until it deletes one.

## Amendment: the review mark (2026-12-05)

The first form of the migration made each schedule with `review: true` a
conversation trigger. A check of live data before the deploy found a
pipeline agent with such a schedule (`0 */2 * * *`) and an active forked
model-call handler that matches `{{ data.review is defined }}`. The
handler answered these fires. A conversation delivery skips the handlers,
so the handler would never run again. Code delivery alone does not help
either: without `data.review` the match fails.

Decision:

- A time trigger with `deliver = "code"` accepts `review: true`. Each
  invocation then gets `data.review` with the reason `schedule` and the
  mark of the scheduler in the caller data, as before TASK-160. The
  source stays `schedule`, and the handlers get the invocation.
- `review: true` with conversation delivery fails: a conversation
  delivery is a review already. `review: false` is the same as no field.
- The migration maps `review: true` to code delivery with the review
  mark. It does not copy `wake_up.note` into those triggers. When no
  handler answers, the fallback gets the effective wake-up note, as
  before. That note now comes from the settings or the default, because
  the definition has no `wake_up.note`.
- The `self` and `manage` tools, `agent.toml` and the old-name alias
  accept and keep the mark.

The mark is a field of the code delivery, not a third delivery. The
rejected alternative above stays rejected.

## More Information

- Design section 12 (triggers) and 14 (wake-ups and review).
- `docs/design-code-first.md` section 6 and 11.1.
- `docs/api.md`, "Event and schedule data", "Conversation triggers" and
  "Triggers".
- TASK-160.
- Replaces the minimum wake-up of
  [Make agents self-configuring](2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md)
  and the special trigger of
  [Make reviews a convention](2026-11-24-make-reviews-a-convention.md).
