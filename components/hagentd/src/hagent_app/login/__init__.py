"""The login of people with their HA account (design section 6.1, TASK-267.1).

- ``LoginComponent`` (``component.py``): the login routes and the check that
  each other request has a session.
- ``Sessions`` (``sessions.py``): the sessions and their open requests.
- ``HaAuth`` (``ha_auth.py``): the OAuth 2 calls to HA.

A handler gets the person of its request with ``person_of(request)``.
"""

from hagent_app.common.people import Person, person_of
from hagent_app.login.component import (
    LOGIN_PATH,
    LoginComponent,
    LoginRequiredError,
    SessionCheck,
    check_without_login,
)
from hagent_app.login.config import LoginConfig

__all__ = [
    "LOGIN_PATH",
    "LoginComponent",
    "LoginConfig",
    "LoginRequiredError",
    "Person",
    "SessionCheck",
    "check_without_login",
    "person_of",
]
