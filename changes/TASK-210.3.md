- Machine harness, first part (TASK-210.3): the new agent kind `machine`
  is the default of the New agent button on a standalone install with
  Incus. The app checks its prerequisites at start (Incus socket and
  access, a btrfs pool, the image, the machine directory) and shows the
  harness as unavailable with a reason code otherwise. The outer shell
  makes, starts, stops and removes one unprivileged Incus container for
  each machine agent: no network interface, a pinned isolated user ID
  range, memory, CPU, process and disk limits from outside, a disk
  reserve for a full machine, and a read-only `/opt/hagent`. Each machine
  has its own channel socket; the channel knows the agent from the
  socket and serves `GET /self`. Each Incus write passes an allowlist of
  config keys and devices. At start the app brings each machine in line
  with its agent (start, stop or remove). Only host root and the machine
  can reach its channel socket. `deploy/machine/README.md` gives the
  install, with an hourly host check of the btrfs quota groups.
