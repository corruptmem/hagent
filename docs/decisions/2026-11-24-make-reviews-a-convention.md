# Make reviews a convention

## Context and Problem Statement

Before this decision, the source `review` covered four triggers: the
minimum wake-up, the review after a change of instructions, the manual
review from the chat screen, and the fire of a schedule with
`review: true`. The router sent the source `review` past every handler to
the fallback on the main thread. So a forked model-call handler
(ADR 2026-11-24 "Run forked turns off the main thread") could not answer a
review. Each review blocked the queue of the agent and grew its history.

The user decided (2026-11-24) that the pipeline has only one special
handler, the fallback. The fallback uses the core model and prompt, and it
answers when no other handler matches. Reviews are a convention. The
minimum wake-up is the last special case: it invokes the fallback
periodically when nothing else invokes it.

### Terms

| Term | Meaning |
|---|---|
| Fallback | The model, instructions and skills of the core. It answers each invocation that no handler answers. |
| Minimum wake-up | An interval in the core. If the fallback had no invocation for this interval, the app invokes it once. |
| Review | An invocation whose caller data has `review.reason`. Only the app writes this key. |
| Handler chain | The active handlers of the pipeline, in order. The first handler that answers ends the chain. |

## Decision

Only two things are special:

- **The fallback** is the one special handler.
- **The minimum wake-up** is the one special trigger. It keeps the source
  `review` and skips the handler chain. A handler that answered a wake-up
  would defeat its purpose: the wake-up exists to reach the fallback when
  handlers answer everything else.

Every other review is an ordinary invocation that goes through the handler
chain:

| Trigger | Source | `data.review.reason` |
|---|---|---|
| Minimum wake-up | `review` (skips the handlers) | `wake_up` |
| Change of instructions | `system` | `instructions_changed` |
| Manual review on the chat screen | `system` | `manual` |
| Schedule with `review: true` | `schedule` | `schedule` |

The source names who made the invocation. `data.review.reason` names the
review. The new source `system` is an invocation that the app makes on its
own, or for a request of the management UI that is not a chat message. The
link refuses it. A handler matches reviews with `data.review`, for example
`{{ data.review.reason == 'manual' }}`.

The app owns the convention:

- `data.review` counts only for the sources `review`, `system` and
  `schedule`. The link cannot send these sources. The scheduler puts the
  data of a schedule item under `data.data`, so an agent cannot write
  `data.review` of a schedule invocation. A `data.review` key from
  `hagent.invoke` is plain caller data.
- When no handler answers a review, the fallback gets the effective
  wake-up note as the request text. Its provider calls have the purpose
  `review`.
- When a handler answers the review after a change of instructions, the
  pending review of the epoch ends, as after a review turn. Else each later
  turn would queue it again.
- A review never merges with another invocation. This also covers two
  waiting fires of one schedule with `review: true`, which otherwise have
  the same merge key.

`review: true` on a schedule stays a valid field. It is now plain schedule
data: it adds `data.review` and nothing more. The source stays `schedule`.

**No migration.** The stored schedule items do not change, so no migration
is necessary. Migration number 1370 stays unused. Old invocation rows keep
the source `review` for every review. The router still sends an old queued
row with that source to the fallback. The statistics, the backtest and the
automatic rollback still leave out the source `review`, so old rows count
as before. The migrated review schedules of migration 1300 keep
`review: true`, and the one-off handover at start still finds them by that
flag. The handed-over protected schedules have no flag, and their handlers
match `data.schedule.id`, so they work as before.

## Alternatives Considered

- **A new source `wake_up` for the wake-up, and `review` for the other
  reviews.** The name is clearer. But old rows with the source `review`
  never passed the handlers, and a new meaning would make the statistics,
  the backtest and the rollback count them. It also needs a change of the
  start query that finds the last wake-up, or every wake-up fires at once
  after the upgrade. Rejected: more risk for a name.
- **Keep the source `review` for schedules with `review: true`.** A
  handler that matches every schedule (`{{ source == 'schedule' }}`) would
  then not see these fires. But the flag would still choose the route of
  an invocation, which the user decision removes. Rejected.
- **Remove `review: true` and migrate stored items.** Existing agents call
  `self.create` with the flag, and those calls would fail with
  `invalid_spec`. A migration that strips the flag also runs before the
  one-off handover, which finds pending handovers by the flag. Rejected.
- **The source `chat` for the manual review.** Chat skips the handlers and
  needs a conversation ID. Rejected.

## Consequences

- A forked model-call handler can answer a review off the main thread.
- A handler that matches every schedule invocation now also answers the
  fires of a schedule with `review: true`. Such a review then never reaches
  the fallback. A handler that must not answer reviews adds
  `and data.review is not defined` to its match. Check the pipelines of
  live agents for broad schedule matches before an upgrade.
- The reviews other than the wake-up now count in the rule coverage and
  the backtest cases. The automatic rollback counts a review only when a
  handler answered it. A review turn of the fallback is the most expensive
  turn of an agent and comes at irregular times. In a set of about 30
  invocations, one such turn would change the mean cost enough for a false
  rollback.

## More Information

- Design section 9.4 (the router), 9.6 (coalesced invocations), 13.1
  (change of instructions) and 14 (minimum wake-up and review).
- `docs/api.md`, "Event and schedule data" and "Minimum wake-up".
- Task-59.
