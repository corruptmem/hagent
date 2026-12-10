"""The error of a refused knowledge call."""

from __future__ import annotations

from typing import Any

from hagent_app.tools.stores import StoreError


class KnowledgeError(StoreError):
    """A refused knowledge call. ``status`` is the HTTP status for the API."""

    def __init__(
        self, status: int, code: str, message: str, details: Any = None
    ) -> None:
        super().__init__(code, message)
        self.status = status
        self.details = details
