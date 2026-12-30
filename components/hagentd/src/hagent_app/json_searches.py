"""Paid search items in provider replies, shared by the relay and JSON worker."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import chain
from typing import Any


def _search(item: Any) -> tuple[str, bool] | None:
    """The ID of an output item or a block of a web search, and whether it has a fee.
    ``None`` for another item. OpenAI also has an item for each page that the model
    opens, and it documents a fee only for the searches."""
    if not isinstance(item, Mapping):
        return None
    if item.get("type") == "web_search_call":
        action = item.get("action")
        kind = action.get("type") if isinstance(action, Mapping) else None
        return str(item.get("id")), kind not in ("open_page", "find_in_page")
    if item.get("type") == "server_tool_use" and item.get("name") == "web_search":
        return str(item.get("id")), True
    return None


class SearchCalls:
    """Count each finished search once, even if a later event repeats it."""

    def __init__(self) -> None:
        self._ids: set[str] = set()
        self._pages: set[str] = set()

    def __len__(self) -> int:
        return len(self._ids)

    def read(self, body: Mapping[str, Any]) -> None:
        """Remember the web searches of an answer, or of one stream event. The first
        event of an item can name its action, and the last one always does."""
        kind = body.get("type")
        if kind == "response.output_item.added":
            found = _search(body.get("item"))
            if found is not None and not found[1]:
                self._pages.add(found[0])
            return
        if kind == "response.web_search_call.completed":
            name = str(body.get("item_id"))
            if name not in self._pages:
                self._ids.add(name)
            return
        response = body.get("response")
        output = (response if isinstance(response, Mapping) else body).get("output")
        done = kind == "response.output_item.done"
        items = [body.get("item") if done else None, body.get("content_block")]
        for item in chain(items, output if isinstance(output, list) else ()):
            if (found := _search(item)) is not None:
                name, searched = found
                (self._ids.add if searched else self._ids.discard)(name)
