"""The revision of the integration in the upgrade request of the link
(TASK-272)."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .conftest import FakeApp, setup_entry, wait_for


async def test_the_link_names_the_revision_of_the_integration(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: fake_app.connects == 1)
    assert fake_app.headers["X-Hagent-Integration-Revision"] == "21"
