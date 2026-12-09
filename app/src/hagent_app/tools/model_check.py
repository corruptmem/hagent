"""The known-model check of the pipeline writes (TASK-157).

A pipeline write (``self.change_pipeline``, ``self.create``,
``self.update``, ``self.set_pipeline_settings``) refuses a model that the
app does not know, with the error ``model_unknown``. The providers
component checks each model call too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hagent_app.providers.allowed_models import unknown_message
from hagent_app.tools.scope import ScopeDeniedError

if TYPE_CHECKING:
    from hagent_app.tools.base import ToolEnv


def check_known_model(
    env: ToolEnv,
    provider: str,
    model: str,
    *,
    decision: bool = False,
    kind: str | None = None,
) -> None:
    """Refuse a model that the app does not know (TASK-157): raise
    ``ScopeDeniedError`` with ``model_unknown``. The provider checks each
    call too; this check gives the error at the write, when the agent can
    still fix the ID. ``kind`` names the harness of the caller: a decision
    model must be one of that harness (TASK-208.4)."""
    if env.models is None:
        return
    if not env.models.model_known(provider, model, decision=decision, kind=kind):
        raise ScopeDeniedError("model_unknown", unknown_message(provider, model))
