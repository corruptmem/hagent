"""The harness interface of the surface (ADR 2026-12-08, TASK-208.1).

``descriptor`` holds the static data of each harness and the descriptor
registry. ``kinds`` registers the built-in harnesses. ``interface`` holds
the runtime protocol between the surface and a harness, and ``runtimes``
the runtime registry of the router.
"""

from hagent_app.harness import kinds as _kinds  # noqa: F401 - registers built-ins
