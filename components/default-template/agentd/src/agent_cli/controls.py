"""The controls of the default agent in the message box: the model and the effort.

hagent draws the controls that an agent declares (message options). The value of each
control comes with each operator message, in ``data.options`` of its inbox item.

- The keys ``agentd_model`` and ``agentd_effort`` are the ones of this program. It keeps
  each other option of the declaration: the model of the agent can declare its own ones.
  An option ``model`` or ``effort`` of the model replaces the one of this program.
- The first choice is ``DEFAULT``: the model and the effort that the agent uses with no
  choice. So a change of the default needs no change of the choice.
- The other choices are the models of ``GET /self`` that the agent can call now. A spent
  budget does not hide a model. ``_offers`` gives their order.
- A choice is for one turn. The app still checks each model call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from agent_cli.channel import Channel, ChannelError, Item, one_line
from agent_cli.journal import log_cause
from agent_cli.models import (
    BUDGET_CODE,
    THINKING_TOKENS,
    NoModelError,
    model_key,
    reasoning_effort,
)
from agent_cli.options import FILE
from agent_cli.settings import Settings

if sys.platform == "linux":
    from asyncinotify import Inotify, Mask

log = logging.getLogger(__name__)

MODEL = "agentd_model"
EFFORT = "agentd_effort"
OWN = frozenset({MODEL, EFFORT})
DEFAULT = "default"
# The limits of the app for a declaration.
MAX_OPTIONS = 8
MAX_CHOICES = 64
MAX_LABEL = 40
MAX_HINT = 80
VALUE = re.compile(r"[A-Za-z0-9_./:@+-]{1,128}")
# The date of a snapshot of a model: ``gpt-4o-2024-05-13``, ``claude-x-20250514`` or
# ``deepseek-x-0731``, also before a variant (``:free``).
DATED = re.compile(r"-(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8}|[0-9]{4})(?=:|$)")
# The version in a name: ``6.2`` of ``gpt-6.2-sol``, and no size such as ``120b``.
VERSION = re.compile(r"(?<![0-9.])([0-9]{1,2})(?:[.-]([0-9]{1,2}))?(?![0-9b])")
# OpenRouter serves such a model only for batches, so no turn can use it.
BATCH = ":batch"
# The efforts, the lowest first.
EFFORTS = tuple(THINKING_TOKENS)
# The program looks for a change after each item, and after this time.
LOOK_SECONDS = 600.0
# The tries of one look: each conflict or refusal takes one.
MOST_TRIES = 5
CHOOSE = "Choose another model in the message box, and send the message again"


def _rows(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    listed = facts.get("allowed_models")
    rows = listed if isinstance(listed, list) else []
    return [r for r in rows if isinstance(r, Mapping) and r.get("key")]


def _callable(row: Mapping[str, Any]) -> bool:
    return bool(row.get("callable")) or row.get("problem_code") == BUDGET_CODE


def _name(key: str) -> str:
    """The short name of a model: the provider is in the hint."""
    return one_line(key.rsplit("/", 1)[-1] or key, MAX_LABEL)


def _default_label(name: str) -> str:
    return (
        f"Default ({one_line(name, MAX_LABEL - len('Default ()'))})"
        if name
        else "Default"
    )


def _hint(key: str, row: Mapping[str, Any] | None, *, first: str = "") -> str:
    """The provider, the price and the effort cap. The price tells the operator that
    another model costs differently."""
    parts = [first, key.rpartition("/")[0]]
    price = (row or {}).get("price")
    # Some models cost more above a size of the input, and ``price`` is the highest one.
    # Most calls have the first tier. An older app sends no tiers.
    tiers = (row or {}).get("price_tiers")
    tiers = tiers if isinstance(tiers, list) else []
    normal, above = tiers[0] if tiers else price, ""
    if len(tiers) > 1 and isinstance(tiers[1], Mapping):
        start = tiers[1].get("min_input_tokens")
        above = f", more above {start // 1000}k" if isinstance(start, int) else ""
    if isinstance(price, Mapping) and isinstance(normal, Mapping):
        price = normal
        read, write = price.get("input"), price.get("output")
        if isinstance(read, int | float) and isinstance(write, int | float):
            parts.append(f"${read:g} in, ${write:g} out per 1M tokens{above}")
    elif row is not None and "price" in row:
        parts.append("price not known")
    if cap := (row or {}).get("effort_cap"):
        parts.append(f"effort to {cap}")
    # The last parts matter more than the full name of the provider.
    while len(" · ".join(filter(None, parts))) > MAX_HINT and len(parts[1]) > 1:
        parts[1] = one_line(parts[1], len(parts[1]) - 1)
    return one_line(" · ".join(filter(None, parts)), MAX_HINT)


def _version(key: str) -> tuple[int, int]:
    found = VERSION.search(key.rsplit("/", 1)[-1])
    return (int(found[1]), int(found[2] or 0)) if found else (0, 0)


def _offers(
    present: str, by_key: Mapping[str, Mapping[str, Any]]
) -> list[tuple[str, Mapping[str, Any]]]:
    """The models beside the ``present`` one, the most useful first, because the list
    has a limit:

    1. the ones that the operator named in the setting, in its order;
    2. the ones with a release date, the newest first;
    3. the other ones, the highest version in the name first. The app has no date for
       them. A version says little across providers, but an old model comes late.

    2 and 3 leave out a retired model, a dated snapshot of a model in the list, and a
    model for batches only. An older app gives none of these facts, so 3 applies."""
    usable = {
        key: row
        for key, row in by_key.items()
        if key != present and _callable(row) and VALUE.fullmatch(key)
    }
    named = [(k, r) for k, r in usable.items() if r.get("named")]
    rest = []
    for key, row in usable.items():
        plain = DATED.sub("", key)
        dated = plain != key and (plain == present or plain in usable)
        gone = row.get("retired") or key.endswith(BATCH)
        if not (row.get("named") or dated or gone):
            rest.append((key, row))
    # A sort keeps the order of equal ones. No date sorts last.
    rest.sort(key=lambda o: _version(o[0]), reverse=True)
    rest.sort(key=lambda o: str(o[1].get("released") or ""), reverse=True)
    return named + rest


def _model_option(
    settings: Settings, facts: Mapping[str, Any]
) -> dict[str, Any] | None:
    rows = _rows(facts)
    try:
        present, works = model_key(settings, facts), True
    except NoModelError:
        present, works = settings.model, False
        if not present and rows:
            present = str(rows[0]["key"])
    by_key = {str(r["key"]): r for r in rows}
    first = "Default" if works else "Default, no call works now"
    choices = [
        {
            "value": DEFAULT,
            "label": _default_label(_name(present)),
            "hint": _hint(present, by_key.get(present), first=first),
        }
    ]
    choices += [
        {"value": key, "label": _name(key), "hint": _hint(key, row)}
        for key, row in _offers(present, by_key)
    ]
    if len(choices) == 1:
        return None
    return {
        "key": MODEL,
        "type": "choice",
        "label": "Model",
        "default": DEFAULT,
        "choices": choices[:MAX_CHOICES],
    }


def _effort_option(
    settings: Settings, facts: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The efforts up to the highest cap of the models. ``pick`` keeps the cap of the
    model of the turn."""
    caps = [r.get("effort_cap") for r in _rows(facts) if _callable(r)]
    if not caps:
        return None
    most = max(EFFORTS.index(c) if c in EFFORTS else len(EFFORTS) - 1 for c in caps)
    present = reasoning_effort(settings, facts)
    first = {"value": DEFAULT, "label": _default_label(present or "")}
    first["hint"] = "Default" if present else "The model decides"
    choices = [first]
    choices += [{"value": e, "label": e.capitalize()} for e in EFFORTS[: most + 1]]
    choices[1]["hint"] = "Fast, few thinking tokens"
    if len(choices) > 2:  # noqa: PLR2004 - more than one effort
        choices[-1]["hint"] = "Slower, more thinking tokens"
    return {
        "key": EFFORT,
        "type": "choice",
        "label": "Effort",
        "default": DEFAULT,
        "choices": choices,
    }


def declaration(
    settings: Settings, facts: Mapping[str, Any], now: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The options to declare. ``now`` are the ones that the app has."""
    others = [o for o in now if o.get("key") not in OWN]
    taken = {o.get("key") for o in others}

    def own() -> Iterator[dict[str, Any] | None]:
        if "model" not in taken:
            yield _model_option(settings, facts)
        if "effort" not in taken:
            yield _effort_option(settings, facts)

    room = MAX_OPTIONS - len(others)
    return [*[o for o in own() if o is not None][:room], *others]


def _chosen(item: Item, key: str) -> str:
    """The value that the operator chose for the control ``key``, or ``DEFAULT``."""
    options = item.data.get("options") if item.kind == "message" else None
    value = options.get(key) if isinstance(options, Mapping) else None
    return str(value) if value else DEFAULT


def chosen(item: Item) -> bool:
    """True when the operator chose a model or an effort for this message only."""
    return any(_chosen(item, key) != DEFAULT for key in OWN)


def pick(
    settings: Settings, facts: Mapping[str, Any], item: Item
) -> tuple[str, str | None]:
    """The model and the effort of the turn of ``item``. Raise ``NoModelError`` with a
    clear cause when the chosen model is not callable any more."""
    key, effort = _chosen(item, MODEL), _chosen(item, EFFORT)
    default = key == DEFAULT
    if default:
        key = model_key(settings, facts)
        if effort == DEFAULT:
            return key, reasoning_effort(settings, facts)
        present = None
    else:
        # The effort of ``chat_model`` belongs to the default model only.
        present = settings.effort if settings.effort in EFFORTS else None
    row = next((r for r in _rows(facts) if r["key"] == key), None)
    if not default:
        if row is None:
            msg = f"the model {key} is not allowed any more. {CHOOSE}"
            raise NoModelError(msg)
        if not _callable(row):
            cause = row.get("problem") or "the app gives no cause"
            msg = f"the model {key} is not callable now: {cause}. {CHOOSE}"
            raise NoModelError(msg)
    if effort != DEFAULT:
        if effort not in EFFORTS:
            msg = f"unknown effort: {effort}"
            raise NoModelError(msg)
        present = effort
    cap = (row or {}).get("effort_cap")
    if cap in EFFORTS and (
        present not in EFFORTS or EFFORTS.index(present) > EFFORTS.index(cap)
    ):
        # The app refuses a call above the cap, and one that names no effort.
        present = str(cap)
    return key, present


class Controls:
    """Keeps the declaration in the app up to date, beside the turns."""

    def __init__(
        self,
        channel: Channel,
        settings: Settings,
        *,
        refresh_settings: Callable[[], Settings] | None = None,
    ) -> None:
        self._channel = channel
        self._folder = settings.metadata
        self._settings = refresh_settings or (lambda: settings)
        self._watch_settings = refresh_settings is not None
        self._look = asyncio.Event()
        # The declarations that the app refused, as JSON. The same one never goes again.
        self._refused: deque[str] = deque(maxlen=10)

    def look(self) -> None:
        """An item ended: the models or the options can have changed."""
        self._look.set()

    async def run(self) -> None:
        """Run until the task is cancelled. A failure never stops the agent: an older
        app has smaller limits, and the message box then has no such control."""
        async with asyncio.TaskGroup() as group:
            if self._watch_settings and sys.platform == "linux":
                ready = asyncio.Event()
                group.create_task(self._watch(ready))
                await ready.wait()
            await self._upkeep()

    async def _watch(self, ready: asyncio.Event) -> None:
        """The app replaces the .data link in the mounted directory."""
        try:
            with Inotify() as watch:
                watch.add_watch(self._folder, Mask.MOVED_TO | Mask.CLOSE_WRITE)
                before = await asyncio.to_thread(self._settings)
                ready.set()
                async for event in watch:
                    if event.name is None or event.name.name in {".data", FILE}:
                        now = await asyncio.to_thread(self._settings)
                        if now != before:
                            before = now
                            self.look()
        except OSError as err:
            log.info("cannot watch the message settings: %s", log_cause(err))
        finally:
            ready.set()

    async def _upkeep(self) -> None:
        while True:
            self._look.clear()
            try:
                await asyncio.to_thread(self._declare)
            except ChannelError as err:
                log.info("no controls in the message box: %s", log_cause(err))
            except Exception as err:  # The controls are no reason to stop the agent.
                log.warning("cannot make the controls: %s", log_cause(err))
            try:
                async with asyncio.timeout(LOOK_SECONDS):
                    await self._look.wait()
            except TimeoutError:
                continue

    def _declare(self) -> None:
        facts = self._channel.facts()
        if "allowed_models" not in facts:
            # An older app.
            return
        settings = self._settings()
        for _ in range(MOST_TRIES):
            now, version = self._channel.options()
            full = declaration(settings, facts, now)
            # An older app refuses the list of models. It takes the effort alone.
            small = [o for o in full if o.get("key") != MODEL]
            wanted = next((w for w in (full, small) if not self._bad(w)), None)
            if wanted is None or wanted == now:
                return
            try:
                self._channel.set_options(wanted, version)
            except ChannelError as err:
                if err.code == "bad_request":
                    log.info("the app refused the controls: %s", log_cause(err))
                    self._refused.append(json.dumps(wanted))
                elif err.code != "conflict":
                    raise
                # After a conflict: the agent changed its options since the read.
            else:
                return

    def _bad(self, options: Sequence[Mapping[str, Any]]) -> bool:
        return json.dumps(options) in self._refused
