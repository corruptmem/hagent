"""A second harness kind, for the tests of a rule that holds for one kind."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from hagent_app.harness.descriptor import DESCRIPTORS, Feature, HarnessDescriptor


@contextmanager
def other_kind(*features: Feature) -> Iterator[str]:
    """Register the kind ``other`` with ``features`` for the time of the
    block."""
    descriptor = HarnessDescriptor(
        kind="other", title="Other", features=frozenset(features)
    )
    DESCRIPTORS.register(descriptor)
    try:
        yield descriptor.kind
    finally:
        DESCRIPTORS.unregister(descriptor.kind)
