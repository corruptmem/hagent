"""Hot backups of the app (TASK-135).

- ``gate``: the pause of the git write commands.
- ``snapshot``: the consistent database copies and the restore at start.
- ``control``: the control socket that ``backup_pre`` and ``backup_post``
  use, and its component.
- ``__main__``: the commands ``python -m hagent_app.backup pre|post``.
"""

from hagent_app.backup.control import BackupComponent

__all__ = ["BackupComponent"]
