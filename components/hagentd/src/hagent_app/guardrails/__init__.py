"""The guardrails of the core at runtime (task-51.4).

- ``runtime``: the check of the model calls per invocation of each
  handler model call.

The automatic rollback of the pipeline belongs to the pipeline harness
(``pipeline/rollback.py`` and ``pipeline/guardrails.py``, TASK-208.5).

This package file imports nothing, so that ``providers/meter.py`` can import
``runtime`` without an import cycle.
"""
