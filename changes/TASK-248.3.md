- The /permissions panel of a machine agent edits the HA access again, in
  the new form (TASK-248.3). The Read or Control switch of a row moves it
  between `tools.ha.read` and `tools.ha.control`, with no level step. So
  Control of one more entity adds only that entity. A new Services part
  edits "Any service" and the list of allowed services, with suggestions
  from Home Assistant. Any service never covers scripts, automations and
  scenes: add each of those by name.
- The card of a harness request shows what the approval changes, for
  example "Control: 4 entities" and "Services: input_number.set_value",
  and no level. "Any service" is a separate part of a partial approval.
- In /permissions, a change that gives the agent its first Control target
  asks first. With "Any service" on, the dialog says that the agent can
  then call each direct service on the new target, and offers "Keep Any
  service" and "Turn Any service off". With it off, the dialog says that
  read data services such as `weather.get_forecasts` then need a listed
  name. The Services part says when "Any service" has no effect yet.
- The request card marks an indirect service name: it can run with no
  target.
