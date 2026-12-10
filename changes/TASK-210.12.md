- Standalone install: the machine drop-in file mounts the Incus
  directory `/var/lib/incus` read-only, not the socket file (TASK-210.12).
  A mount of the socket file refused each Incus call after a restart of
  `incus.socket`. The unit starts after `incus.service`. The standalone
  README has a new section "Machine agents": the mounts and the root-level
  risk of the Incus admin socket (decision D1). If you installed the old
  drop-in, install the new one and run `systemctl daemon-reload`.
