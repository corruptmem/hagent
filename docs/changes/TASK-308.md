- The playground runs the machines of the agents in the real Incus of the computer, in a
  project of its own. So a machine has systemd, the internet through the egress proxy,
  versions and real limits, as on a real installation. The computer needs Incus 6.0 or
  later with btrfs. The stand-in for Incus is gone.
- The permanent service of the playground keeps its agents, chats and Home Assistant when
  it restarts or updates. `update --fresh` starts with an empty one. The first update from
  an older version needs `--fresh`.
- The new setting `machine.nesting` lets a machine boot on a host where AppArmor stops
  systemd. It is off by default.
