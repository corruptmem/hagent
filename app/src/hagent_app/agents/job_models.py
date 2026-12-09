"""The installation default of each job model of a code agent (TASK-168).

A **job** is a part of a code turn that sends model calls of its own
(``definition.ModelJobs``). The definition can set a model for each job in
``models.jobs``. A job that the definition leaves unset uses the
installation setting ``job_models``: a model, or ``"chat"`` for the chat
model of the agent.

The setting also has the key ``sub_agent``: the default model of a
sub-agent when the agent names no model.

``JobDefaults`` gives the default of a job. A default model that the app
cannot use falls back to the chat model, so that a narrowed list of allowed
models or a missing API key does not stop each turn. The app logs one line
for each job and model.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from hagent_app.agents.definition import DefaultJob, ModelRef

_LOG = logging.getLogger(__name__)


class JobDefaults:
    """The installation default of each job, checked.

    - ``configured``: the effective setting of a job: a model, or ``None``
      for the chat model.
    - ``usable``: true when the app can call the model (provider, model):
      the app knows it, ``allowed_models`` allows it and its provider has an
      API key.

    Call it with a job name. It returns the default model, or ``None``: the
    job then uses the chat model.
    """

    def __init__(
        self,
        configured: Callable[[DefaultJob], ModelRef | None],
        usable: Callable[[str, str], bool],
    ) -> None:
        self._configured = configured
        self._usable = usable
        self._warned: set[tuple[str, str, str]] = set()

    def __call__(self, job: DefaultJob) -> ModelRef | None:
        ref = self._configured(job)
        if ref is None:
            return None
        if self._usable(ref.provider, ref.model):
            return ref
        key = (job, ref.provider, ref.model)
        if key not in self._warned:
            self._warned.add(key)
            _LOG.warning(
                "the default model %s:%s of the job %s is not usable (unknown, "
                "not allowed by allowed_models, or no API key); the job uses "
                "the chat model",
                ref.provider,
                ref.model,
                job,
            )
        return None


def no_defaults(_job: DefaultJob) -> ModelRef | None:
    """No installation default: each unset job uses the chat model."""
    return None


def no_harness_defaults(_kind: str, _job: DefaultJob) -> ModelRef | None:
    """No harness default (TASK-208.4): each unset job uses the chat model."""
    return None
