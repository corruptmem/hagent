- The files panel of a machine agent can show the files of a version
  (TASK-293.18), also when the machine is off. The routes
  `GET api/agents/{id}/machine/fs` and `.../fs/download` take `version=<id>`.
