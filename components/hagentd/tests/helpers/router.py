"""A router for the tests that bind their own harness.

The app binds the machine harness (``machine/component.py``). A test of the
router binds a fake one (``helpers/turns_harness.py``).
"""

from __future__ import annotations

from hagent_app.router import RouterComponent


def make_router() -> RouterComponent:
    """A router with no harness bound."""
    return RouterComponent()
