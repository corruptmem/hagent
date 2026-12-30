- The versions panel of a machine agent has "Save a version" with an optional
  label (TASK-293.9). The new route is `POST api/agents/{id}/machine/versions`.
  The app keeps the 10 newest versions of the operator (setting
  `versions_operator` of the machine harness). The disk cap never removes them.
