- UI: the Definition tab is a read-only view of the agent definition
  (TASK-105). The agent changes its own definition. The operator changes
  only the on/off state and the operator instructions of a code agent. A
  save of the operator instructions sends the current definition with only
  that field changed. After a version conflict, the text stays and the view
  loads the newer version. The definition form, "Reset to default" and the
  Versions "Restore" action are gone. "New agent" asks only for the name,
  the kind, and the operator instructions of a code agent or the
  instructions of a pipeline agent. The other fields take their defaults.
  The API routes do not change.
- UI: raw JSON shows only behind a "Show raw" toggle, which starts closed
  (TASK-105). By default, specs, payloads, results and definitions show as
  named values and lists. This applies to the trace, rules, approvals,
  permissions, changes, schedules, versions, requests and test screens.
- UI: each screen introduction is one short sentence, with no "More"
  (TASK-105). The help text of a form field or a settings section shows in
  a "?" toggletip, not under the control. The line under a control shows
  only its default. Long notes on the code, workspace, store, settings,
  pipeline and requests screens are one short sentence.
