"""The files that go to the model with an invocation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Attachments (design section 9.3, AI Task ``SUPPORT_ATTACHMENTS``). The
# model receives images and PDF files as binary parts, and text files as
# text. Other types are refused before the invocation starts.
ATTACHMENT_BINARY_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"}
)
ATTACHMENT_TEXT_TYPES = frozenset(
    {"text/plain", "text/markdown", "text/csv", "application/json"}
)
ATTACHMENT_TYPES = ATTACHMENT_BINARY_TYPES | ATTACHMENT_TEXT_TYPES
# The sum of the attachment sizes of one invocation.
ATTACHMENT_MAX_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Attachment:
    """One file that goes to the model with the invocation."""

    name: str
    mime_type: str
    data: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if self.mime_type not in ATTACHMENT_TYPES:
            msg = f"attachment type {self.mime_type!r} is not supported"
            raise ValueError(msg)

    @property
    def summary(self) -> dict[str, Any]:
        """The name, type and size, for the caller data and history."""
        return {"name": self.name, "mime_type": self.mime_type, "size": len(self.data)}


def check_attachments(attachments: tuple[Attachment, ...]) -> None:
    """Raise ``ValueError`` if the attachments are larger than the limit."""
    total = sum(len(a.data) for a in attachments)
    if total > ATTACHMENT_MAX_BYTES:
        msg = (
            f"the attachments have {total} bytes; the limit is "
            f"{ATTACHMENT_MAX_BYTES} bytes"
        )
        raise ValueError(msg)
