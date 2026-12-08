"""Keep the HA token out of the log and out of child processes.

A standalone install gets a long-lived HA token in ``HAGENT_HA_TOKEN``.
That token has the same power as the Supervisor token of an app install.

- ``redact_logs`` wraps the formatter of each handler of the root logger.
  The wrapper replaces each secret in the formatted text, so the message,
  its arguments and a traceback are all covered. A filter on the root
  logger would not see the records of child loggers, so the wrapper works
  on the handler.
- ``scrub_environment`` removes the token variables from the process
  environment after ``load_config`` read them. A child process that the
  app starts with the inherited environment then does not get the token.

Limits: output that does not go through the logging handlers (for example
``sys.excepthook`` or ``warnings`` on stderr) is not redacted, and only
the full token is matched. No code puts the token in such output today.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, MutableMapping

REDACTED = "[redacted]"
TOKEN_VARIABLES = ("HAGENT_HA_TOKEN", "SUPERVISOR_TOKEN")
# A shorter value can occur in normal text, and it is not a token.
MIN_SECRET_LENGTH = 8


class RedactingFormatter(logging.Formatter):
    """A formatter that formats with ``inner`` and then removes secrets."""

    def __init__(self, inner: logging.Formatter, secrets: Iterable[str]) -> None:
        super().__init__()
        self.inner = inner
        self.secrets = tuple(s for s in secrets if len(s) >= MIN_SECRET_LENGTH)

    def format(self, record: logging.LogRecord) -> str:
        """The text of ``inner``, with each secret replaced."""
        text = self.inner.format(record)
        for secret in self.secrets:
            text = text.replace(secret, REDACTED)
        return text


def redact_logs(secrets: Iterable[str], logger: logging.Logger | None = None) -> None:
    """Remove ``secrets`` from the output of each handler of ``logger``.

    The default logger is the root logger. Call it after the handlers
    exist (``logging.basicConfig``).
    """
    target = logging.getLogger() if logger is None else logger
    values = [s for s in secrets if len(s) >= MIN_SECRET_LENGTH]
    if not values:
        return
    for handler in target.handlers:
        current = handler.formatter or logging.Formatter()
        if isinstance(current, RedactingFormatter):
            values = [*current.secrets, *values]
            current = current.inner
        handler.setFormatter(RedactingFormatter(current, values))


def scrub_environment(env: MutableMapping[str, str]) -> None:
    """Remove the HA token variables from ``env``."""
    for name in TOKEN_VARIABLES:
        env.pop(name, None)
