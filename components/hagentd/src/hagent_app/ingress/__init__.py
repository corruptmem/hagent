"""The access rules and the files of the management UI (design section 6.1).

- ``IngressGuard`` accepts connections only from the allowed addresses.
- ``OriginGuard`` (``origin.py``) checks the ``Host`` and the ``Origin``.
- ``UiComponent`` serves the built UI.

The name comes from HA Ingress, the web proxy of HA that the app used
before TASK-255.6. The option section ``ingress`` keeps it.
"""

from hagent_app.ingress.config import IngressConfig
from hagent_app.ingress.guard import IngressGuard
from hagent_app.ingress.ui import UiComponent

__all__ = ["IngressConfig", "IngressGuard", "UiComponent"]
