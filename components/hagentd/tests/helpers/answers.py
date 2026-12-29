"""What a machine gets from a read of ``HAGateway``."""

from collections.abc import Awaitable
from typing import Any


async def taken(read: Awaitable[Any]) -> Any:
    """The data of a read. A large read gives a function that makes its answer
    (``ha_api.Make``)."""
    found = await read
    return (await found()).data if callable(found) else found
