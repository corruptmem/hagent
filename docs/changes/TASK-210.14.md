- The `/files` panel of a machine agent shows the files on the disk of its
  machine. The operator can open directories, read text files and download
  files. Only the operator can read them, and the app writes no name and no
  content to a log. The app follows links inside the machine only, and opens
  no device and no named pipe. A machine that is off stays off: the panel
  tells its state (TASK-210.14).
- The versions of a machine are no longer in the `/files` panel. They stay on
  the Code page of the agent (TASK-210.14).
