"""The read view of the management data for the ``manage`` tools (task-31).

``ManageComponent`` implements ``tools.manage.ManageReader`` with the
service code of the management API. It holds no definition writer.
"""

from hagent_app.manage.reader import ManageComponent

__all__ = ["ManageComponent"]
