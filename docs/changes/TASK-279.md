- A sensor output or a number input no longer shows its old value with a new
  unit. When an agent changes the unit, the app drops the value until the next
  write. A number input takes its `initial` value again, if it has one.
- A number or a thermostat temperature that a person sends while the agent
  changes the unit is refused
  with an error, and nothing is stored. This needs the new app and the new
  integration (link revision 23).
