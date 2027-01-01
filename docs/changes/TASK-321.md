- A new agent can use common developer sites from the start: the package hosts of Python,
  npm, `apt`, cargo and NuGet, GitHub and more. One switch in the Permissions panel and on
  the New agent page turns them on or off. An agent can also send data to these sites.
  Existing agents do not change.
- Settings, Machine agents, Network has the list of these sites. You can change it for all
  agents at once, or go back to the built-in list.
- Before you go back to an older version, run the revert file of the migration
  `20270101184258_egress_standard`. The older version cannot read an agent with the new
  switch.
