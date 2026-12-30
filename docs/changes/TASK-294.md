- The playground shows the inside of a machine, as a real install does: the files, the
  processes, the CPU, memory and disk use with the limits that the kernel holds, and if a
  program listens on a port. The log says that a machine of the playground has no log of
  the system. System health shows no fault that comes only from the playground.
- The state panel takes the disk use from Incus when the app cannot see the btrfs quota.
  A host that holds the disk limits with other means than btrfs quotas can write the state
  `other_limit` into its status file. System health then shows no fault for the quota.
- The playground starts a dead agent again also when a program of the agent still holds
  its output. It ends the programs that the agent left, as systemd does.
