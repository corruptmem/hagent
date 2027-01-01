"""The route list of ``GET /self`` (design-machine section 5.4).

The list comes from the router of the channel, so it names only the routes
that this app serves. ``TEXTS`` holds one line for each route. A test fails
when a route has no text or a text has no route.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from aiohttp import hdrs, web

_VARIABLE = re.compile(r"\{(\w+)\}")
# The same route with another spelling.
_ALIASES = frozenset({"/ha/api"})

TEXTS: Mapping[str, str] = {
    "GET /self": "These facts and this list.",
    "GET /self/scope": "The entities and services of your HA scope.",
    "GET /self/limits": "The limits of your machine, their use and the memory kills.",
    "GET /self/repos": "The git repositories that you registered, with the mirror.",
    "GET /self/repos/<name>": "One registered git repository.",
    "PUT /self/repos/<name>": (
        "Register a git repository. With an empty body {}, the app is its git origin at"
        " /git/<name>.git. With {path}, the folder that holds .git, the app copies"
        " main. Only the operator sets the remote."
    ),
    "GET /git/<name>.git/info/refs": (
        "The git origin of a repository, for git: git remote add origin <address>."
    ),
    "POST /git/<name>.git/git-upload-pack": "git fetch from the origin.",
    "POST /git/<name>.git/git-receive-pack": "git push to the origin.",
    "DELETE /self/repos/<name>": "Remove a registration and its mirror.",
    "POST /self/repos/<name>/sync": "Ask the app to read main now, after a commit.",
    "GET /shutdown": (
        "The planned stop of all agents, if one is planned, and what you said about it."
    ),
    "POST /shutdown/ready": (
        "You are ready for the planned stop: {shutdown_id, note}. Optional, and your"
        " last step."
    ),
    "GET /llm/openai/v1/models": (
        "The models that you can call. decisions: the model can also answer"
        " POST /llm/openai/v1/decisions."
    ),
    "POST /llm/openai/v1/chat/completions": "OpenAI chat completions.",
    "POST /llm/openai/v1/responses": "OpenAI responses.",
    "POST /llm/openai/v1/decisions": (
        "OpenAI decisions: typed questions about some values, answered with"
        " probabilities. {model, input, questions}."
    ),
    "POST /llm/anthropic/v1/messages": "Anthropic messages.",
    "GET /ha/api/": "HA REST API: the API status.",
    "GET /ha/api/websocket": "HA WebSocket API, a subset.",
    "GET /ha/api/config": "HA REST API: the configuration.",
    "GET /ha/api/states": (
        "HA REST API: the states of your scope. last_reported moves on a report of "
        "the same value only while the operator setting true_last_reported is on."
    ),
    "GET /ha/api/states/<entity_id>": "HA REST API: one state.",
    "GET /ha/api/services": "HA REST API: the services.",
    "POST /ha/api/services/<domain>/<service>": "HA REST API: call a service.",
    "GET /ha/api/history/period": "HA REST API: the state history.",
    "GET /ha/api/history/period/<time>": "The state history from a start time.",
    "GET /ha/api/logbook": "HA REST API: the logbook.",
    "GET /ha/api/logbook/<time>": "The logbook from a start time.",
    "GET /directory/entities": (
        "The names of the entities of HA, also outside your scope. Query: q (words),"
        " domain, area, device, limit, offset. No states."
    ),
    "GET /directory/entities/<entity_id>": "The names of one entity.",
    "GET /directory/devices": (
        "The devices of HA. Query: q (words), area, integration, limit, offset."
    ),
    "GET /directory/devices/<device_id>": "One device with its entities.",
    "GET /directory/integrations": (
        "The integrations of HA with their state. Query: q (words), limit, offset."
    ),
    "PUT /notes/<target>": (
        "Write the note of an entity or a device: {text, seen}. seen is the"
        " note_version that you read in the directory."
    ),
    "DELETE /notes/<target>": "Delete a note. Query: seen, its note_version.",
    "GET /outputs": "Your managed outputs (HA entities) and devices.",
    "PUT /outputs/<key>": (
        "Make or change an output: {name, platform, unit, device_class,"
        " state_class, options, icon, device, suggested_display_precision,"
        " suggested_unit, entity_category, enabled_default, visible_default,"
        " attribution}. key and platform stay. platform: sensor, binary_sensor, fan,"
        " todo, event, image or device_tracker. The last five have fields of their"
        " own: see hagent-cli output set --help."
    ),
    "DELETE /outputs/<key>": "Delete an output and its HA entity.",
    "POST /outputs/<key>/value": (
        "Publish a value: {value, attributes, last_reset}, or {available: false}."
        " An event and an image also take {available: true}."
        " Each write of an event output fires the event. An image has its own route."
        " At most"
        " guardrails.max_output_changes changes in 60 s (default 120)."
    ),
    "POST /outputs/values": (
        "Publish many values in one write: {values, attributes}. A bad value"
        " stores nothing."
    ),
    "PUT /outputs/devices/<key>": (
        "Make or change a device: {name, suggested_area, model, manufacturer,"
        " model_id, sw_version, hw_version, serial_number, configuration_url}."
    ),
    "DELETE /outputs/devices/<key>": (
        "Delete a device that no output and no input names."
    ),
    "PUT /outputs/<key>/image": (
        "Set the image of an image output. The body is the bytes: PNG, JPEG, WebP or"
        " GIF, at most 4 MiB, and 32 MiB for all your images."
    ),
    "GET /inputs": "Your managed inputs: HA entities that a person changes.",
    "PUT /inputs/<key>": (
        "Make or change an input: {name, platform, inbox, device, icon,"
        " device_class, options, min, max, step, unit, mode, pattern, initial,"
        " entity_category, enabled_default, visible_default, attribution,"
        " assumed_state}. platform:"
        " button, select, number, text, switch, date, time, datetime, climate,"
        " fan, light or todo. The last four have more fields: see"
        " hagent-cli input set --help."
        " Each change in HA is an item of the inbox. The same body changes nothing."
    ),
    "DELETE /inputs/<key>": "Delete an input and its HA entity.",
    "POST /inputs/<key>/value": (
        "Set the value yourself: {value}. No inbox item. A climate, a fan or"
        " a light takes an object with the fields to change. A to-do list takes the"
        " full list and needs expected_value_at, the value_at of your last read."
    ),
    "POST /inputs/<key>/items": (
        "Add an item to your to-do list: {summary, status, due, description}."
    ),
    "PATCH /inputs/<key>/items/<uid>": (
        "Change an item of your to-do list: the fields that change. null clears"
        " due and description."
    ),
    "DELETE /inputs/<key>/items/<uid>": "Delete an item of your to-do list.",
    "GET /ports": "Your declared ports.",
    "PUT /ports/<name>": (
        "Declare a port: {port, mode, title, path, methods, peers}. Mode: ui,"
        " api, a2a, webhook or mcp. methods: webhook only. peers: api only;"
        " true permits calls of linked agents."
    ),
    "DELETE /ports/<name>": "Remove a declared port.",
    "GET /header/links": "The links that you put into the header of your page.",
    "PUT /header/links/<key>": (
        "Set a link in the header of your page: {label, icon, port, path} for a ui"
        " port of yours, or {label, icon, url} for an https address. At most 6."
    ),
    "DELETE /header/links/<key>": "Remove a link from the header of your page.",
    "GET /agents": "The agents that you may call (peers.send_to).",
    "GET /agents/<id>": "One agent that you may call.",
    "GET /a2a/<agent>/<tail>": (
        "A2A 1.0 HTTP+JSON: the agent card (.well-known/agent-card.json) and"
        " tasks/<id>."
    ),
    "POST /a2a/<agent>/<tail>": (
        "A2A 1.0 HTTP+JSON: message:send, message:stream, tasks/<id>:cancel."
    ),
    "GET /apis": "The api ports of other agents that you may call.",
    **{
        f"{method} /apis/<agent>/<port>/<tail>": (
            "Call the api port of an agent. <tail> is the path on the port. An"
            " answer of the agent has the header Hagent-Peer; a refusal of hagent"
            " has not."
        )
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE")
    },
    "GET /rooms": "Your rooms, the last changed first.",
    "POST /rooms": "Make a room: {name, agents}. You are its first member.",
    "GET /rooms/<id>": "One of your rooms with its members.",
    "POST /rooms/<id>/members": (
        "Add an agent: {agent_id}. It needs links in both directions with each"
        " agent of the room."
    ),
    "POST /rooms/<id>/leave": "Leave a room.",
    "GET /rooms/<id>/messages": (
        "The messages of a room. ?limit, and ?before or ?after with a number."
    ),
    "POST /rooms/<id>/messages": (
        "Post a message: {text, mention: [agent IDs]}. A mentioned agent gets an"
        " inbox item at once. A member with can_hear and hears all also hears it"
        " without a mention."
    ),
    "PUT /rooms/<id>/messages/<n>/reactions": (
        "React to a message: {emoji}. Exactly one emoji. It wakes nobody."
    ),
    "DELETE /rooms/<id>/messages/<n>/reactions": (
        "Remove your reaction. Query: emoji."
    ),
    "PUT /rooms/hearing": (
        "Say that your program knows the inbox items room_news: {hears}. Then you"
        " get the new messages of your rooms also without a mention."
    ),
    "POST /otel/v1/traces": "OTLP/HTTP traces. Inspect shows them.",
    "POST /otel/v1/metrics": "Accepts OTLP metrics and drops them.",
    "POST /otel/v1/logs": "Accepts OTLP logs and drops them.",
    "GET /people": "The people that a message can name in to: {id, name}.",
    "GET /messages": "The chat. Query: after, limit.",
    "POST /messages": (
        "Post a message: {text, title, pin, notify, to, choices, expires_at,"
        ' inbox, panel, view, in_reply_to, draft, interim, kind: "step", key}.'
        " A second post with the same key gives the first message."
        " interim: true for a remark before more work, which is never unread."
        " The answer of a question comes in its inbox. to: the IDs of the people"
        " who get the notice; all people can read the message. view: {tool or uri,"
        " input, height}: a page of your mcp port in the message (MCP Apps)."
    ),
    "GET /messages/<id>": "One message.",
    "PATCH /messages/<id>": (
        "Grow a draft: {append} or {text}, {final: true}, {interim: true}."
        " {final: true, in_reply_to: null}: a message before the answer."
        " {in_reply_to: ID of the item} alone: a final message becomes the answer."
        " {live: {rev, from, text}}: the text from the character ``from`` on, several"
        " times each second. rev: ``live`` of the last answer. End with {text,"
        " final: true}."
    ),
    "POST /messages/<id>/pin": "Pin a message.",
    "DELETE /messages/<id>/question": "Withdraw an open question.",
    "GET /messages/panel-catalog": "The A2UI catalog and limits for a panel.",
    "PUT /messages/<id>/panel": "Replace a panel: {revision, text, panel}.",
    "PATCH /messages/<id>/panel": "Refresh data fields: {revision, dataModel, text?}.",
    "DELETE /messages/<id>/panel": "Close a panel. Query: revision.",
    "GET /messages/options": "The options of the message box that you declared.",
    "PUT /messages/options": (
        "Declare options of the message box: {options}. A choice: {value,"
        " label, hint}; the hint is optional. Query: if_version, the version that"
        " you read; conflict when it changed."
    ),
    "GET /radio/scanners": "The Bluetooth scanners of HA, with device and area.",
    "GET /radio/devices": (
        "The radio devices, the last heard first. Query: since, identity,"
        " resolved, manufacturer, scanner, area, limit."
    ),
    "GET /radio/devices/<address>": (
        "One radio device with the scanners that heard it; found is false"
        " for an unknown address."
    ),
    "GET /radio/history": (
        "The RSSI history of a device and/or a scanner. Query: since, until,"
        " device, scanner, resolution (minute or raw), bucket_minutes, limit."
    ),
    "GET /radio/present": "The radio devices and identities that are present now.",
    "GET /pins": "The pinned messages.",
    "DELETE /pins/<id>": "Unpin a message.",
    "POST /files": "Upload a file. Query: name. The body is the file.",
    "GET /files/<id>": "A file that you uploaded.",
    "GET /inboxes": (
        "Your inboxes, with the items that wait and that are held. It takes no item."
    ),
    "GET /inbox": "Take items of one inbox. Query: inbox, wait, limit, lease, kind.",
    "POST /inbox/items": (
        "Add an item to an inbox of yours: {name, text, data, inbox, key, merge}."
        " A second add with the same key makes no second item."
    ),
    "POST /inbox/ack": "End items: {ids}. Read refused in the answer.",
    "GET /inbox/<id>": "One inbox item.",
    "POST /inbox/<id>/lease": "Hold an item longer: {seconds}.",
    "POST /inbox/<id>/result": "The result of an invocation: {result}.",
    "GET /inbox/<item>/files/<id>": "A file that the operator attached.",
    "POST /requests": (
        "Ask the operator for a permission: {kind, reason, inbox}, and the"
        " field of the kind. ha_scope: ha, more HA scope. egress: a list of"
        " hosts, for example api.example.com:443. radio: no field, the radio"
        " data. automations: {view, run, propose}. config_files: no field, the config"
        " files of HA. The decision comes in that inbox."
    ),
    "GET /requests": "Your requests.",
    "GET /requests/<id>": "One request.",
    "DELETE /requests/<id>": "Withdraw an open request.",
    "GET /automations": "The automations of HA that you may view or run.",
    "POST /automations": (
        "A new automation: {config, reason, inbox}. The operator approves it,"
        " unless you have the right to change automations."
    ),
    "GET /automations/<entity_id>": (
        "The content of an automation (config), its digest and its last runs."
    ),
    "PUT /automations/<entity_id>": (
        "Change an automation: {config, base, reason, inbox}. config is the"
        " whole new content. base is the digest that you read."
    ),
    "POST /automations/<entity_id>/run": (
        "Start an automation, or switch it on or off: {action, skip_condition}."
        " action: trigger, turn_on, turn_off."
    ),
    "GET /config-files": "The config files of HA that you may read.",
    "GET /config-files/<path>": "The content of a config file, and its digest.",
    "POST /config-files/changes": (
        "Propose a change of config files: {files, reason, inbox}. A file:"
        " {path, base, content}. base is the digest that you read, null for a new"
        " file. content is the whole new content, null deletes the file. HA checks"
        " it, then a person approves it."
    ),
    "GET /versions": "The saved versions of this machine.",
    "POST /versions": "Save a version: {label}.",
    "GET /backup": "The paths that the backup of this machine skips.",
    "PUT /backup": "Set the paths that the backup skips: {exclude}.",
    "GET /radio/stream": (
        "SSE of new radio records, id = seq. Query: address, identity, scanner,"
        " area, min_interval; resume with Last-Event-ID, after or since."
    ),
    "GET /radio/events": (
        "SSE of radio events, present first. Query: kind, identity, address,"
        " first, reason. No resume."
    ),
}


def served(app: web.Application) -> list[str]:
    """Each route of the channel as ``"METHOD /path"``. A catch-all route
    only refuses, so it stays out."""
    found: list[str] = []
    for route in app.router.routes():
        if route.resource is None or route.method in {hdrs.METH_HEAD, hdrs.METH_ANY}:
            continue
        # The canonical path of a variable is ``{id}``, without its pattern.
        path = _VARIABLE.sub(r"<\1>", route.resource.canonical)
        if path not in _ALIASES:
            found.append(f"{route.method} {path}")
    return found


def route_list(app: web.Application) -> list[dict[str, Any]]:
    """The ``routes`` of ``GET /self``: one entry for each path."""
    paths: dict[str, dict[str, str]] = {}
    for name in served(app):
        method, _, path = name.partition(" ")
        paths.setdefault(path, {})[method] = TEXTS.get(name, "")
    return [
        {
            "path": path,
            "methods": list(texts),
            "doc": " ".join(f"{m}: {t}" for m, t in texts.items())
            if len(texts) > 1
            else next(iter(texts.values())),
        }
        for path, texts in paths.items()
    ]
