"""Errors that the surface and the harnesses share."""


class TurnsUnavailableError(RuntimeError):
    """The turns component has not started.

    The pipeline turns raise it, and the chat of the surface reports it.
    """


class ModelCallError(Exception):
    """A model call that failed or that the guardrails refused.

    ``code`` is stable: ``model_unknown`` and ``model_not_allowed``
    (TASK-157: the app does not know the model, or the installation setting
    ``allowed_models`` does not allow it), ``tool_off``, ``limit``,
    ``budget``, ``guardrail`` (task-51.4), ``provider_error``,
    ``invalid_output``, ``invalid_schema``, ``check_too_large``, ``timeout``
    or ``unavailable``.
    """

    def __init__(self, code: str, message: str, written: tuple[str, ...] = ()) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        # The writing tool calls that succeeded before the failure.
        self.written = written
        # The turn row of the handler run, if it has one.
        self.turn_id: str | None = None
