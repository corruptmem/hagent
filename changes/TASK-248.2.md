- Harness requests on the new HA model (TASK-248.2): a request of a machine
  agent names what to read, what to control and the services (`any` and
  an `allow` list). It has no level. An approval adds exactly the approved
  parts: control targets to `control`, read targets to `read`, services to
  `allow`, and `any` only when the operator approves it. No level rise
  exists, and an approval never takes another service away. A read domain
  next to control now has a place. A request for an exact service name
  stays in the request also when `any` is on, because an exact name
  permits a call with no target.
- At the first control target of an agent, `any` goes off unless the
  operator approves it. An old read agent has `any` on after the
  conversion of TASK-248.1, with no effect, and a control grant must not
  make it count without approval. With a control target, a data service
  on a read target (for example `weather.get_forecasts`) needs a listed
  service. The card says both.
- The request card gets the grant as `read_add`, `control_add`,
  `services_add`, `services_any` and `changes`, app text such as "Control:
  4 entities" and "Services: input_number.set_value". The level fields and
  the level-rise warning are gone.
- An old client body (with `level` and a list of services) still works.
  An old stored request, decision or undo comes back in the new shape. The
  old level never gives control or `any`.
- Undo: the undo of an old level-rise grant moves the targets back from
  `control` to `read`, and no longer fails with "change the access in
  /permissions". When the loss of the last control target would open a
  data-only service on the read path, the undo keeps the control target
  with the reason and takes the other parts back.
- The machine client library sends the new shape. The `Channel` method,
  the module helper `request_ha_scope` and the chat tool
  `request_ha_scope` take `any_service`.
- The request card names more effects: the inputs that a first HA access
  makes readable, each indirect service name (it can run with no target),
  `any` that counts only from a first control, and a new control target
  with no listed service of its domain.
- A new request and the reopen of an undone denial see an open request of
  the old form as the same request.
