- The versions panel of a machine agent has "Save a version" with an optional
  label (TASK-293.9). The new route is `POST api/agents/{id}/machine/versions`.
  The app keeps the 10 newest versions of the operator (setting
  `versions_operator` of the machine harness). The disk cap never removes them.
- An old version of a machine goes only after its replacement is complete
  (TASK-293.9). A save that fails removes no version. The order of the versions does
  not depend on the clock. The app keeps a version while a revert or an export uses
  it, and refuses its deletion (`in_use`).
