"""The guardrails of the core at runtime and the automatic rollback (task-51.4).

- ``runtime``: the check of the model calls per invocation of each
  handler model call.
- ``rollback``: the detection of a bad pipeline change, the revert and the
  notice to the fallback.
- ``component``: the router listener, the fallback hook and the route.

This package file imports nothing, so that ``providers/meter.py`` can import
``runtime`` without an import cycle.
"""
