- Machine: a stop or a restart of a machine ends the open reads of the file
  browser first. A stop during a download took 31 s, because Incus killed the
  busy machine after 30 s; it now takes about 1.5 s (TASK-239).
