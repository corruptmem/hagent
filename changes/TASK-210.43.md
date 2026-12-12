- Machine harness: root in a machine can no longer make a btrfs subvolume or
  snapshot. The data of a new subvolume did not count against the disk limit
  of the machine, so a machine could fill the shared pool. A seccomp filter
  now refuses the ioctls that make a subvolume. A machine of an earlier
  version gets the filter at its next start.
