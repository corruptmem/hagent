"""The tests also run in a machine, in a shell of the agent. Its variables
name the live channel and the trace of the turn. No test must use them."""

from __future__ import annotations

import os

PREFIXES = ("HAGENT_", "OTEL_", "OPENAI_", "ANTHROPIC_", "HASS_", "HA_")
NAMES = {"TRACEPARENT", "CURL_HOME"}

# At the import, so it comes before the import of each test module.
for _name in list(os.environ):
    if _name.startswith(PREFIXES) or _name in NAMES:
        del os.environ[_name]
