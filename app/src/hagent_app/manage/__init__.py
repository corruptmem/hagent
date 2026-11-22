"""The management data for the ``manage`` tools (task-31).

``ManageComponent`` implements ``tools.manage.ManageReader`` with the
service code of the management API. It holds no definition writer.

``ManageWriterComponent`` implements ``tools.manage_change.ManageWriter``:
the write path of the change tools (task-31.2). It holds the definition
writer of the agents component.
"""

from hagent_app.manage.reader import ManageComponent
from hagent_app.manage.writer import ManageWriterComponent

__all__ = ["ManageComponent", "ManageWriterComponent"]
