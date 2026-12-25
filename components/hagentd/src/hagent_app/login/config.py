"""The ``login`` section of the app options."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hagent_app.config import ConfigError
from hagent_app.ingress.config import IngressConfig
from hagent_app.ingress.origin import https_origins

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hagent_app.config import Config


@dataclass(frozen=True, slots=True)
class LoginConfig:
    """Options of the login.

    ``ha_url`` is the address of HA as the browser of a person reaches it, for
    example ``https://ha.example``. It can differ from ``HAGENT_HA_URL``, the
    address that the app uses. An empty value turns the login off.
    """

    ha_url: str = ""


@dataclass(frozen=True, slots=True)
class LoginOptions:
    """The checked options of a login that is on.

    ``ha_origin`` is the origin of HA for the browser. ``ui_origins`` gives
    the ``https`` origin of the UI for each ``Host`` value.
    """

    ha_origin: str
    ui_origins: Mapping[str, str]


def login_options(config: Config) -> LoginOptions | None:
    """The options of the login, or ``None`` when it is off. Raise
    ``ConfigError``.

    The session cookie works over HTTPS only. So a login with no ``https``
    origin of the UI is an error: nobody could sign in.
    """
    section = config.section("login", LoginConfig)
    raw: object = section.ha_url
    if not isinstance(raw, str):
        msg = "option 'login.ha_url' must be a text"
        raise ConfigError(msg)
    value = raw.strip()
    if not value:
        return None
    ha_origin = _origin(value)
    origins = https_origins(config.section("ingress", IngressConfig).ui_origins)
    if not origins:
        msg = (
            "option 'login.ha_url' is set, but 'ingress.ui_origins' has no "
            "https:// origin. The login needs HTTPS. Add the https:// address "
            "of the UI, or remove 'login.ha_url' to turn the login off"
        )
        raise ConfigError(msg)
    return LoginOptions(ha_origin, origins)


def _origin(value: str) -> str:
    msg = f"option 'login.ha_url' is not valid: {value!r} (use https://host[:port])"
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        raise ConfigError(msg) from None
    plain = parts.path in {"", "/"} and not parts.query and not parts.fragment
    # The value goes into a policy header, so take no other character.
    netloc = parts.netloc
    clean = netloc.isascii() and all(c.isalnum() or c in "-._:[]" for c in netloc)
    if parts.scheme not in {"http", "https"} or not netloc or not plain or not clean:
        raise ConfigError(msg)
    return f"{parts.scheme}://{netloc.lower()}"
