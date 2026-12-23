- Machine: the HA WebSocket of the machine channel takes
  `recorder/statistics_during_period`, the HA long-term statistics. The
  command has the rules of `ha.get_statistics` of the code harness: 1 to 50
  entity IDs, a start, an optional end and a period. One ID outside the
  read scope refuses the whole command, and HA gets no command. The
  code-agent runner maps `ha.get_statistics` to it, so a moved repository
  that reads statistics no longer gets `no_machine_equivalent`.
- Machine: a statistics read runs in a task of its own, so a long read no
  longer holds the other commands of its WebSocket connection. At most 2
  reads run at the same time on one connection, and one read stops after
  60 s. A message whose `type` is not a text gets `invalid_format` and the
  connection stays open.
