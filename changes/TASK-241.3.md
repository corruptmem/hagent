- Machine: the HA WebSocket of the machine channel takes
  `recorder/statistics_during_period`, the HA long-term statistics. The
  command has the rules of `ha.get_statistics` of the code harness: 1 to 50
  entity IDs, a start, an optional end and a period. One ID outside the
  read scope refuses the whole command, and HA gets no command. The
  code-agent runner maps `ha.get_statistics` to it, so a moved repository
  that reads statistics no longer gets `no_machine_equivalent`.
