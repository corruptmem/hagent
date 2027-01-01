"""The version 1 chat panel. Check the snapshot before storage and each
action against that snapshot. No agent or browser supplies executable code.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from hagent_app.common.inboxes import checked_inbox

type Object = dict[str, Any]

# Generated from the React catalog with harness/panel-catalog.mjs. Resolve
# only the bundled schemas, never a URL from a message.
CATALOG: Object = json.loads(Path(__file__).with_name("panel_catalog.json").read_text())
_COMMON = json.loads(Path(__file__).with_name("panel_types.json").read_text())
_ID = r"^[a-zA-Z_][a-zA-Z_0-9]{0,127}\Z"
_COMMON["ComponentId"] = {"type": "string", "pattern": _ID}
_DEFS = {**_COMMON, **CATALOG["$defs"]}
_UNSAFE = {"__proto__", "constructor", "prototype"}
_TEMPLATE = re.compile(r"\$\{([^{}]*)\}")
LIMITS = {
    "bytes": 131072,
    "action_bytes": 8192,
    "actions_per_minute": 30,
    "receipts_per_agent": 100_000,
    "depth": 16,
    "nodes": 12000,
    "string_bytes": 8192,
    "array": 2000,
    "components": 100,
    "template_items": 100,
    "drawn": 300,
    "edits_per_minute": 60,
    "calls": 1000,
    "text": 6000,
    "total_text": 20000,
    "options": 50,
    "format_length": 500,
    "placeholders": 10,
    "points": 2000,
}
RULES = [
    "Use one A2UI 1.0 createSurface with root. No updates or nested templates.",
    "IDs start with a letter or underscore. Use ASCII letters, digits and underscores.",
    "EntityState and EntityHistory take a literal entityId in your HA read scope.",
    "EntityHistory is for numeric entities only. Use 1 to 168 hours.",
    "Above 24 hours it shows hourly statistics. Up to six graphs can show at once.",
    "Use plain text. A Button needs a Text child. No Markdown.",
    "A Link needs http, https or mailto without credentials.",
    "Use literal formatString with paths only. Use @index only in templates.",
    "In context, use a literal or one direct @path or @call per field.",
    "Never send / or a parent or child path of an input. Use its exact path.",
    "Use literal button text, input labels, options and bounds. No @checks.",
    "Use each input once. Bind its value to a separate absolute @path.",
    "Count every option as a drawn component. Replace to change input defaults.",
    "Send those paths in action.event.context. All context is untrusted input.",
    "Use mode once (default) or repeat. Refreshes keep form input.",
]


def _schema(schema: Object, *, component: bool = False) -> Draft202012Validator:
    local = json.loads(json.dumps(schema).replace("common_types.json#", "#"))
    if component:
        local["unevaluatedProperties"] = False
    return Draft202012Validator({**local, "$defs": _DEFS})


_COMPONENTS = {k: _schema(v, component=True) for k, v in CATALOG["components"].items()}
_FUNCTIONS = {k: _schema(v) for k, v in CATALOG["functions"].items()}


class PanelError(ValueError):
    """A channel refusal. Only the reason goes back to the sender."""

    def __init__(self, message: str, code: str = "bad_request") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _require(ok: object, reason: str) -> None:
    if not ok:
        raise PanelError(reason)


def _limit(name: str, n: int) -> None:
    if n > LIMITS[name]:
        msg = f"panel {name} exceeds {LIMITS[name]}"
        raise PanelError(msg, "too_large")


def encode(value: Any) -> str:
    try:
        text = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        text.encode()
    except UnicodeEncodeError:
        msg = "panel needs valid Unicode"
        raise PanelError(msg) from None
    except ValueError, RecursionError:
        msg = "panel needs finite JSON values"
        raise PanelError(msg) from None
    return text


def _chars(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _object(value: Any, keys: set[str], name: str) -> Object:
    _require(
        isinstance(value, dict) and value.keys() <= keys,
        f"expected {name} with only {', '.join(sorted(keys))}",
    )
    return dict(value)


def _parts(path: str) -> list[str]:
    if path == "/":
        return []
    parts = [
        s.replace("~1", "/").replace("~0", "~")
        for s in path.removeprefix("/").split("/")
    ]
    _require(all(s and s not in _UNSAFE for s in parts), "invalid panel path")
    return parts


def _read(data: Any, path: str) -> Any:
    for part in _parts(path):
        if (
            isinstance(data, list)
            and re.fullmatch(r"0|[1-9][0-9]{0,4}", part)
            and int(part) < len(data)
        ):
            data = data[int(part)]
        elif isinstance(data, dict) and part in data:
            data = data[part]
        else:
            return None
    return data


def _template(value: Any) -> str:
    _require(isinstance(value, str), "formatString requires a literal template")
    _limit("format_length", _chars(value))
    paths = _TEMPLATE.findall(value)
    _limit("placeholders", len(paths))
    _require(
        "$" + "{" not in _TEMPLATE.sub("", value), "unclosed or nested placeholder"
    )
    for path in paths:
        _require("(" not in path and ")" not in path, "no nested calls in formatString")
        _parts(path.strip())
    return str(value)


def _validate(schema: Draft202012Validator, obj: Object, name: str) -> None:
    error = next(schema.iter_errors(obj), None)
    if error:
        msg = f"{name} {error.json_path}: {error.message[:200]}"
        raise PanelError(msg)


def _call(obj: Object) -> None:
    fn = obj["@call"]
    _require(
        isinstance(fn, str) and (fn == "@index" or fn in _FUNCTIONS),
        "unknown panel function",
    )
    _require(
        obj.get("catalogId", CATALOG["catalogId"]) == CATALOG["catalogId"],
        "unknown function catalog",
    )
    if fn != "@index":
        _validate(_FUNCTIONS[fn], obj, fn)
    if fn == "formatString":
        _template(obj["args"]["value"])


def _inspect(value: Any, depth: int = 0) -> int:
    _limit("depth", depth)
    if type(value) in (float, int):
        _require(abs(value) <= 2**53 - 1, "number outside the safe browser range")
    if isinstance(value, str):
        _limit("string_bytes", len(value.encode()))
    if isinstance(value, list):
        _limit("array", len(value))
        return 1 + sum(_inspect(v, depth + 1) for v in value)
    if isinstance(value, dict):
        for key in value:
            _limit("string_bytes", len(key.encode()))
            _require(key not in _UNSAFE, "prototype key in panel")
        return 1 + sum(_inspect(v, depth + 1) for v in value.values())
    return 1


def _objects(value: Any) -> Iterator[Object]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _objects(child)


def _expressions(value: Object) -> list[str]:
    calls = []
    for obj in _objects(value):
        _require("call" not in obj, "use @call in A2UI 1.0")
        for key in ("path", "@path"):
            if key in obj:
                _require(isinstance(obj[key], str), "path must be text")
                _parts(obj[key])
        if "@call" in obj:
            _call(obj)
            calls.append(obj["@call"])
    return calls


def _url(value: Any) -> None:
    _require(
        isinstance(value, str)
        and re.match(r"^(https?://|mailto:)", value, re.I)
        and not re.search(r"[\x00-\x20\x7f\s\\]", value),
        "invalid panel URL",
    )
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        msg = "invalid panel host or port"
        raise PanelError(msg) from None
    _require(
        url.username is None
        and (url.scheme == "mailto" or (url.hostname and "%" not in url.hostname))
        and port != 0,
        "URL needs a host and no credentials",
    )


# Classify every new component before accepting its bindings.
_INPUTS = {"Slider", "ChoicePicker"}
_DISPLAY = {
    "Column",
    "Row",
    "Card",
    "List",
    "Text",
    "Link",
    "Metric",
    "Divider",
    "LineChart",
    "BarChart",
    "AreaChart",
    "EntityState",
    "EntityHistory",
    "Button",
}
_STEP_TOLERANCE = 1e-7


def _input(comp: Object, value: Any) -> None:
    if comp["component"] == "ChoicePicker":
        options = comp["options"]
        _limit("options", len(options))
        allowed = {o["value"] for o in options}
        _require(allowed and len(allowed) == len(options), "expected unique choices")
        many = comp.get("variant") == "multipleSelection"
        _require(
            isinstance(value, list)
            and (many or len(value) <= 1)
            and all(isinstance(v, str) and v in allowed for v in value)
            and len(value) == len(set(value)),
            "invalid selection for " + comp["id"],
        )
    else:
        low, high = comp.get("min", 0), comp["max"]
        _require(
            type(value) in (int, float) and low < high and low <= value <= high,
            "slider outside range for " + comp["id"],
        )
        if steps := comp.get("steps"):
            n = (value - low) / (high - low) * steps
            _require(abs(n - round(n)) < _STEP_TOLERANCE, "invalid slider step")


def inputs(surface: Object) -> dict[str, Object]:
    found: dict[str, Object] = {}
    for comp in surface["components"]:
        if comp["component"] in _INPUTS:
            value = comp["value"]
            path = value.get("@path") if isinstance(value, dict) else None
            _require(
                isinstance(path, str)
                and path.startswith("/")
                and path != "/"
                and path not in found,
                "each input needs its own absolute @path",
            )
            found[str(path)] = comp
    return found


class _Graph:
    """Count every use, including each expansion of shared children."""

    def __init__(self, surface: Object) -> None:
        self.data = surface.get("dataModel", {})
        _require(isinstance(self.data, dict), "dataModel must be an object")
        self.components: dict[str, Object] = {}
        self.calls: dict[str, list[str]] = {}
        self.seen: set[str] = set()
        self.drawn = self.text = self.work = 0
        defs: Any = surface.get("components")
        _require(isinstance(defs, list), "missing components list")
        _limit("components", len(defs))
        for comp in defs:
            self._define(comp)
        self.inputs = inputs(surface)
        for path, comp in self.inputs.items():
            _input(comp, _read(self.data, path))

    def _define(self, comp: Any) -> None:
        _require(isinstance(comp, dict), "expected component object")
        ident, kind = comp.get("id"), comp.get("component")
        _require(
            isinstance(ident, str)
            and re.fullmatch(_ID, ident)
            and ident not in self.components,
            "invalid or duplicate component id",
        )
        _require(
            isinstance(kind, str)
            and kind in _COMPONENTS
            and kind in _INPUTS | _DISPLAY,
            "unknown panel component",
        )
        if kind == "Button":
            comp.pop("@accessibility", None)
            comp.pop("accessibility", None)
        props = {k: v for k, v in comp.items() if k != "id"}
        _require("@checks" not in props, "@checks are not supported")
        _validate(_COMPONENTS[kind], props, ident)

        if kind == "Button":
            event = comp["action"].get("event", {})
            for key, expr in event.get("context", {}).items():
                _require(
                    all(
                        obj is expr or ("@path" not in obj and "@call" not in obj)
                        for obj in _objects(expr)
                    ),
                    f"context {key} contains a nested @path or @call",
                )
        self.calls[ident] = _expressions(comp)
        self.components[ident] = comp

    def resolve(self, expr: Any, scope: Any) -> Any:
        if isinstance(expr, dict) and "@path" in expr:
            path = expr["@path"]
            return (
                scope
                if path == "."
                else _read(self.data if path.startswith("/") else scope, path)
            )
        return expr

    def length(self, expr: Any, scope: Any) -> int:  # noqa: PLR0911 - one bound per formatter
        value = self.resolve(expr, scope)
        if value is None:
            return 0
        if isinstance(value, str):
            return _chars(value)
        if not isinstance(value, dict) or "@call" not in value or value is not expr:
            return _chars(encode(value))
        fn, args = value["@call"], value.get("args", {})
        if fn == "formatString":
            tpl = args["value"]
            return _chars(_TEMPLATE.sub("", tpl)) + sum(
                self.length({"@path": p.strip()}, scope) for p in _TEMPLATE.findall(tpl)
            )
        if fn == "pluralize":
            return max(
                self.length(args.get(k), scope)
                for k in ("zero", "one", "two", "few", "many", "other")
            )
        if fn == "formatDate":
            return max(32, 3 * self.length(args.get("format"), scope))
        if fn in ("formatNumber", "formatCurrency"):
            return 64 + self.length(args.get("currency"), scope)
        return 10

    def _context_path(self, key: str, path: str, base: str) -> None:
        # A containing object or a list element changes with the input.
        # Only the exact input binding has a corresponding control check.
        absolute = (
            path
            if path.startswith("/")
            else (base if path == "." else f"{base}/{path}")
        )
        _require(absolute not in ("", "/"), f"context {key} cannot send the root /")
        for bound, comp in self.inputs.items():
            _require(
                not (
                    absolute.startswith(bound + "/") or bound.startswith(absolute + "/")
                ),
                f"context {key} must use the exact path {bound} of input {comp['id']}",
            )

    def _measure(self, c: Object, scope: Any, base: str) -> None:
        kind = c["component"]
        if kind == "Text":
            _limit("text", self.length(c["text"], scope))
        if kind == "Link":
            _url(self.resolve(c["url"], scope))
        if kind in {"LineChart", "BarChart", "AreaChart"}:
            points = self.resolve(c["points"], scope)
            _require(isinstance(points, list), "chart points must be an array")
            _limit("points", len(points))
        if kind == "Button":
            _require(
                self.components.get(c["child"], {}).get("component") == "Text",
                "Button must have a Text child",
            )
            _require(
                isinstance(self.components[c["child"]]["text"], str),
                "button text must be literal",
            )
            action = c["action"]
            if "event" in action:
                event = action["event"]
                _require(event["name"].strip(), "empty action name")
                for key, expr in event.get("context", {}).items():
                    if isinstance(expr, dict) and "@path" in expr:
                        self._context_path(key, expr["@path"], base)
                        _require(
                            self.resolve(expr, scope) is not None,
                            f"missing context path for {key}: {expr['@path']}",
                        )
            else:
                call = action["functionCall"]
                _require(
                    call["@call"] == "openUrl", "only openUrl is a button function"
                )
                _url(self.resolve(call["args"]["url"], scope))
        # Count literal and bound strings by default. Only structural,
        # numeric, input and separately measured properties are exempt.
        for key, value in c.items():
            if key not in {
                "component",
                "id",
                "children",
                "child",
                "action",
                "options",
                "url",
                "variant",
                "weight",
                "axis",
                "direction",
                "align",
                "justify",
                "tone",
                "displayStyle",
                "min",
                "max",
                "steps",
                "target",
                "points",
            } and not (key == "value" and kind in _INPUTS):
                self.text += self.length(value, scope)
        if kind == "Link" and not self.length(c["label"], scope):
            self.text += self.length(c["url"], scope)
        for opt in c.get("options", []):
            self.text += self.length(opt["label"], scope) or _chars(opt["value"])
        _limit("total_text", self.text)

    def walk(
        self, ident: str, scope: Any, parents: set[str], *, base: str = ""
    ) -> None:
        _require(ident not in parents, "cycle in panel")
        _require(ident in self.components, f"missing component {ident}")
        c = self.components[ident]
        if c["component"] in _INPUTS:
            _require(
                ident not in self.seen and not base,
                "use each input once outside templates",
            )
        self.seen.add(ident)
        self.drawn += 1 + len(c.get("options", []))
        calls = self.calls[ident]
        _require(base or "@index" not in calls, f"{ident}: @index requires a template")
        self.work += len(calls)
        _limit("drawn", self.drawn)
        _limit("calls", self.work)
        self._measure(c, scope, base)
        children = c.get("children", [c["child"]] if "child" in c else [])
        if isinstance(children, list):
            for child in children:
                self.walk(child, scope, parents | {ident}, base=base)
        else:
            _require(not base, "nested template")
            items = _read(self.data, children["path"])
            _require(isinstance(items, list), "template path needs an array")
            _limit("template_items", len(items))
            prefix = children["path"].removeprefix("/")
            for index, item in enumerate(items or [None]):
                self.walk(
                    children["componentId"],
                    item,
                    parents | {ident},
                    base=f"/{prefix}/{index}",
                )


def snapshot(raw: Any, revision: int = 1) -> Object:
    panel = _object(raw, {"format", "mode", "inbox", "a2ui"}, "panel")
    _require(
        type(panel.get("format")) is int and panel["format"] == 1,
        "expected panel format 1",
    )
    _require(
        panel.get("mode", "once") in ("once", "repeat"), "expected mode once or repeat"
    )
    try:
        inbox = checked_inbox(panel.get("inbox"))
    except ValueError as err:
        raise PanelError(str(err)) from None
    msg = _object(panel.get("a2ui"), {"version", "createSurface"}, "one A2UI message")
    _limit("bytes", len(encode(msg).encode()))
    _limit("nodes", _inspect(msg))
    _require(msg.get("version") == "1.0", "expected A2UI 1.0")
    surface = _object(
        msg.get("createSurface"),
        {"catalogId", "surfaceId", "components", "dataModel"},
        "createSurface",
    )
    _require(surface.get("catalogId") == CATALOG["catalogId"], "unknown catalogId")
    _require(
        isinstance(surface.get("surfaceId"), str) and surface["surfaceId"].strip(),
        "missing surfaceId",
    )
    graph = _Graph(surface)
    graph.walk("root", graph.data, set())
    _require(graph.seen == graph.components.keys(), "unreachable panel component")
    return {
        **panel,
        "inbox": inbox,
        "mode": panel.get("mode", "once"),
        "revision": revision,
        "state": "open",
        "data_revision": 1,
    }


def _normal(value: Any) -> Any:
    """JavaScript sends 21.0 as 21. Keep booleans distinct from numbers."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_normal(v) for v in value]
    if isinstance(value, dict):
        return {key: _normal(value[key]) for key in sorted(value)}
    return value


def fingerprint(body: Object) -> str:
    _limit("action_bytes", len(encode(body["action"]).encode()))
    _limit("nodes", _inspect(body["action"]))
    return hashlib.sha256(encode(_normal(body)).encode()).hexdigest()


def action_for(panel: Object, raw: Any, seen: int) -> tuple[Object, Object, list[str]]:
    action = _object(
        raw, {"name", "sourceComponentId", "context", "surfaceId"}, "action"
    )
    _require(
        type(seen) is int and 1 <= seen <= panel["data_revision"],
        "invalid data_revision",
    )
    surface = panel["a2ui"]["createSurface"]
    _require(action.get("surfaceId") == surface["surfaceId"], "wrong surfaceId")
    button = next(
        (
            c
            for c in surface["components"]
            if c["id"] == action.get("sourceComponentId") and c["component"] == "Button"
        ),
        None,
    )
    event: Any = button["action"].get("event") if button else None
    _require(event and action.get("name") == event["name"], "unknown button or action")
    context = action.get("context", {})
    expected = event.get("context", {})
    _require(
        isinstance(context, dict) and context.keys() == expected.keys(),
        "unexpected action context",
    )
    fields = inputs(surface)
    accepted: Object = {}
    unchecked = []
    for key, expr in expected.items():
        value = context[key]
        wanted = expr
        if isinstance(expr, dict) and "@path" in expr:
            path = expr["@path"]
            if path in fields:
                comp = fields[path]
                _input(comp, value)
                _require(
                    comp["id"] not in accepted or accepted[comp["id"]] == value,
                    "inconsistent input",
                )
                accepted[comp["id"]] = value
                continue
            if not path.startswith("/") or seen != panel["data_revision"]:
                unchecked.append(key)
                continue
            wanted = _read(surface.get("dataModel", {}), path)
        elif isinstance(expr, dict) and "@call" in expr:
            unchecked.append(key)
            continue
        _require(
            encode(_normal(value)) == encode(_normal(wanted)),
            f"changed action value for {key}",
        )
    return action, accepted, unchecked


def edit(panel: Object, method: str, body: Object) -> Object:
    """Refresh only the named top-level data fields. Recheck the full result."""
    if method == "DELETE":
        _object(body, {"revision"}, "close")
        return {**panel, "state": "closed"}
    if method == "PUT":
        _object(body, {"revision", "text", "panel"}, "replacement")
        _require("text" in body, "replacement needs summary text")
        return snapshot(body.get("panel"), panel["revision"] + 1)
    _object(body, {"revision", "text", "dataModel"}, "refresh")
    data: Any = body.get("dataModel")
    _require(isinstance(data, dict), "expected dataModel object")
    msg = panel["a2ui"]
    surface = msg["createSurface"]
    merged = {**surface, "dataModel": {**surface.get("dataModel", {}), **data}}
    for path in inputs(surface):
        _require(
            _read(surface["dataModel"], path) == _read(merged["dataModel"], path),
            "replace the panel to change an input default",
        )
    raw = {k: panel[k] for k in ("format", "mode", "inbox")}
    checked = snapshot(
        {**raw, "a2ui": {**msg, "createSurface": merged}}, panel["revision"]
    )
    return {
        **panel,
        "a2ui": checked["a2ui"],
        "data_revision": panel["data_revision"] + 1,
    }
