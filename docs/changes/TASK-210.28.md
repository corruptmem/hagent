- The `/permissions` panel of a machine agent edits its HA access, its peer
  agents and its network hosts. Each HA entity or domain has a Read or Control
  switch and a bin, and "Add an entity or domain" adds one. "Allow a host" and
  the bin change the egress allowlist. Each saved edit is one definition
  version, so `/versions` can revert it. The panel refuses an edit that would
  give access to more than the changed row. The allowed models show with a
  link to the settings of the machine type (TASK-210.28).
- The `/subscriptions` panel shows each trigger of a machine agent with its
  last wake and its wakes of the last 24 hours. A switch pauses a trigger: it
  gives no wake and no HA event until the operator turns it on again. New
  routes: `GET api/agents/{id}/machine/subscriptions` and
  `PUT api/agents/{id}/machine/subscriptions/{item_id}/enabled`
  (TASK-210.28).
- The `/outputs` panel shows the HA devices of a machine agent with their
  entities, then the entities with no device, each with its ID and state
  (TASK-210.28).
