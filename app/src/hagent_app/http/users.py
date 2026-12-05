"""The HA user of a management request (design section 6.1).

The Supervisor sends each Ingress request from ``SUPERVISOR_ADDRESS`` with
the HA user ID in the header ``USER_HEADER``. The app trusts the header
only on a request from that address.
"""

from __future__ import annotations

USER_HEADER = "X-Remote-User-Id"
SUPERVISOR_ADDRESS = "172.30.32.2"
