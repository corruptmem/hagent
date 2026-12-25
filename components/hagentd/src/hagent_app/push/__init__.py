"""Web Push notices to the browsers of the people (TASK-267.4).

Terms:

- **Push service**: the server of Apple, Google, Mozilla or Microsoft that
  brings a notice to a browser. The browser names it in its subscription.
- **Device**: one browser whose person turned the notices on. It belongs to one
  login session, and the end of the session ends it.
- **VAPID**: the signature that ties a subscription to this app (RFC 8292).

- ``keys.py``: the VAPID key, its token, and the encryption of RFC 8291.
- ``transport.py``: the request to a push service, with the address checks.
- ``devices.py``: the table of the devices.
- ``service.py``: the send to the devices of people.
- ``component.py``: the component and the routes.

``pins/notify.py`` decides between Web Push and HA for each person.
"""

from hagent_app.push.component import PushComponent

__all__ = ["PushComponent"]
