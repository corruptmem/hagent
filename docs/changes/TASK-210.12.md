- Standalone install: the machine drop-in file mounts the Incus
  directory `/var/lib/incus` read-only and not recursive, and the pool
  `/var/lib/incus/storage-pools/machines` read-only by itself
  (TASK-210.12). Before, it mounted the socket file. A mount of the socket
  file refused each Incus call after a restart of `incus.socket`. The
  unit pulls in `incus.service` and starts after it. The standalone README
  has a new section "Machine agents": the mounts and the root-level risk
  of the Incus admin socket (decision D1). If you installed the old
  drop-in, install the new one and run `systemctl daemon-reload`.
- Machine agents: `GET /self` lists the model keys that the agent may
  call, with the chat model of the agent first (TASK-210.12). Before, it
  listed the patterns of `allowed_models`. With the default pattern `*`,
  the default agent asked for the model `*`, and each chat failed with
  `model_not_allowed`. The new field `chat_model` gives the chat model and
  the cause when the agent cannot call it. Then `models` is empty, and
  the default agent refuses each run with "no model" and the cause. It
  does not use another model.
- Report: the invocation summary failed with an error when an agent had a
  machine invocation (TASK-210.12). The summary now counts the path
  `machine`. The activity chart, the path filter of the invocation list
  and the "Turns, 24 h" tile show machine invocations.
