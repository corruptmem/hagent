"""The version 1 chat panel. Check the snapshot before storage and each
action against that snapshot. No agent or browser supplies executable code.
"""

from __future__ import annotations

import json
import re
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
    "depth": 16,
    "nodes": 12000,
    "string_bytes": 8192,
    "array": 2000,
    "components": 100,
    "template_items": 100,
    "drawn": 300,
    "checks": 5,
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
    "Use plain text. A Button needs a Text child. No Markdown.",
    "A Link needs http, https or mailto without credentials.",
    "Use literal formatString with paths only. Only catalog functions and @index.",
    "Bind inputs to its own absolute @path with an initial value.",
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
        return json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
    except ValueError, RecursionError:
        msg = "panel needs finite JSON values"
        raise PanelError(msg) from None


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


def _expressions(value: Any) -> int:
    if isinstance(value, list):
        return sum(map(_expressions, value))
    if not isinstance(value, dict):
        return 0
    _require("call" not in value, "use @call in A2UI 1.0")
    for key in ("path", "@path"):
        if key in value:
            _require(isinstance(value[key], str), "path must be text")
            _parts(value[key])
    if "@call" in value:
        _call(value)
    return int("@call" in value) + sum(map(_expressions, value.values()))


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
        url.username is None and (url.scheme == "mailto" or url.hostname) and port != 0,
        "URL needs a host and no credentials",
    )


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
        if comp["component"] in ("Slider", "ChoicePicker"):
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
        self.calls: dict[str, int] = {}
        self.seen: set[str] = set()
        self.drawn = self.text = self.work = 0
        defs: Any = surface.get("components")
        _require(isinstance(defs, list), "missing components list")
        _limit("components", len(defs))
        for comp in defs:
            self._define(comp)
        for path, comp in inputs(surface).items():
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
            isinstance(kind, str) and kind in _COMPONENTS, "unknown panel component"
        )
        if kind == "Button":
            comp.pop("@accessibility", None)
            comp.pop("accessibility", None)
        props = {k: v for k, v in comp.items() if k != "id"}
        _validate(_COMPONENTS[kind], props, ident)
        _limit("checks", len(comp.get("@checks", [])))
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

    def _measure(self, c: Object, scope: Any) -> None:
        kind = c["component"]
        if kind == "Text":
            _limit("text", self.length(c["text"], scope))
        if kind == "Link":
            _url(self.resolve(c["url"], scope))
        if kind == "LineChart":
            points = self.resolve(c["points"], scope)
            _require(isinstance(points, list), "chart points must be an array")
            _limit("points", len(points))
        if kind == "Button":
            _require(
                self.components.get(c["child"], {}).get("component") == "Text",
                "Button must have a Text child",
            )
            action = c["action"]
            if "event" in action:
                _require(action["event"]["name"].strip(), "empty action name")
            else:
                call = action["functionCall"]
                _require(
                    call["@call"] == "openUrl", "only openUrl is a button function"
                )
                _url(self.resolve(call["args"]["url"], scope))
        for k in (
            "text",
            "label",
            "detail",
            "status",
            "title",
            "unit",
            "seriesLabel",
            "targetLabel",
        ):
            self.text += self.length(c.get(k), scope)
        if kind == "Metric":
            self.text += self.length(c["value"], scope)
        if kind == "Link" and not self.length(c["label"], scope):
            self.text += self.length(c["url"], scope)
        for opt in c.get("options", []):
            self.text += self.length(opt["label"], scope) or _chars(opt["value"])
        self.text += sum(
            _chars(check.get("message", "")) for check in c.get("@checks", [])
        )
        _limit("total_text", self.text)

    def walk(
        self, ident: str, scope: Any, parents: set[str], *, template: bool = False
    ) -> None:
        _require(ident not in parents, "cycle in panel")
        _require(ident in self.components, f"missing component {ident}")
        self.seen.add(ident)
        c = self.components[ident]
        self.drawn += 1
        self.work += self.calls[ident]
        _limit("drawn", self.drawn)
        _limit("calls", self.work)
        self._measure(c, scope)
        children = c.get("children", [c["child"]] if "child" in c else [])
        if isinstance(children, list):
            for child in children:
                self.walk(child, scope, parents | {ident}, template=template)
        else:
            _require(not template, "nested template")
            items = _read(self.data, children["path"])
            _require(isinstance(items, list), "template path needs an array")
            _limit("template_items", len(items))
            for item in items or [None]:
                self.walk(
                    children["componentId"], item, parents | {ident}, template=True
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


def action_for(panel: Object, raw: Any) -> Object:
    action = _object(
        raw, {"name", "sourceComponentId", "context", "surfaceId"}, "action"
    )
    _limit("action_bytes", len(encode(action).encode()))
    _limit("nodes", _inspect(action))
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
    for key, expr in expected.items():
        if isinstance(expr, dict) and "@path" in expr and expr["@path"] in fields:
            _input(fields[expr["@path"]], context[key])
        elif not isinstance(expr, (dict, list)):
            _require(encode(context[key]) == encode(expr), "changed action constant")
    return action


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
    raw = {k: panel[k] for k in ("format", "mode", "inbox")}
    checked = snapshot(
        {**raw, "a2ui": {**msg, "createSurface": merged}}, panel["revision"]
    )
    return {
        **checked,
        "state": panel["state"],
        "data_revision": panel["data_revision"] + 1,
    }
