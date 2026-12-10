- Standalone install: the machine drop-in file mounts the Incus
  directory `/var/lib/incus` read-only, not the socket file (TASK-210.12).
  A mount of the socket file refused each Incus call after a restart of
  `incus.socket`. The unit starts after `incus.service`. The standalone
  README has a new section "Machine agents": the mounts and the root-level
  risk of the Incus admin socket (decision D1). If you installed the old
  drop-in, install the new one and run `systemctl daemon-reload`.
- Machine agents: `GET /self` lists the model keys that the agent may
  call, with the chat model of the agent first (TASK-210.12). Before, it
  listed the patterns of `allowed_models`. With the default pattern `*`,
  the default agent asked for the model `*`, and each chat failed with
  `model_not_allowed`.
