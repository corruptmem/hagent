"""The tools of the ``hagent`` program and their arguments.

The app generates this file from its tool registry. Do not edit it.
"""

# ruff: noqa: E501

import json
from typing import Any

_DATA = r"""{
 "code.test_invoke": {
  "args": [
   {
    "default": null,
    "name": "invocation_id",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "choices": [
     "event",
     "schedule",
     "call",
     "peer"
    ],
    "default": "call",
    "name": "kind",
    "required": false,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "text",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "name": "data",
    "required": false,
    "types": [
     "object"
    ]
   },
   {
    "name": "caller",
    "required": false,
    "types": [
     "object"
    ]
   }
  ],
  "description": "Run the entry function of the working tree once, in test mode, on a synthetic invocation (kind, text, data, caller) or on a recorded invocation of the agent (invocation_id). A call result is checked against the result type of the definition, or against the schema of the recorded request. It runs in a new sandbox process on a copy of the tree. Each write is a dry run, and LLM calls do not run. Returns the result, the would-be writes, the calls, the output and the time.",
  "writes": true
 },
 "ha.admin_change": {
  "args": [
   {
    "name": "command",
    "required": true,
    "types": [
     "object"
    ]
   }
  ],
  "description": "Change HA configuration: registry entries, helpers and dashboards. Admin level only. The audit log keeps the previous version.",
  "writes": true
 },
 "ha.admin_read": {
  "args": [
   {
    "name": "command",
    "required": true,
    "types": [
     "object"
    ]
   }
  ],
  "description": "Read HA configuration: registries, helpers, dashboards, automation and script configuration. Admin level only.",
  "writes": false
 },
 "ha.call_service": {
  "args": [
   {
    "name": "domain",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "service",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "target",
    "required": false,
    "types": [
     "object",
     "null"
    ]
   },
   {
    "default": null,
    "name": "data",
    "required": false,
    "types": [
     "object",
     "null"
    ]
   },
   {
    "default": false,
    "name": "return_response",
    "required": false,
    "types": [
     "boolean"
    ]
   }
  ],
  "description": "Call a Home Assistant service. Name the target entities. The call must stay inside your control scope. With read access, you can call only data-only services: weather.get_forecasts, calendar.get_events, todo.get_items, schedule.get_schedule, and the response-only services that your definition names. Set return_response to true and name target entities in your read scope.",
  "writes": true
 },
 "ha.find_entities": {
  "args": [
   {
    "default": null,
    "name": "query",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "domain",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "area_id",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": 50,
    "name": "limit",
    "required": false,
    "types": [
     "integer"
    ]
   }
  ],
  "description": "Find entities in your scope by words in the entity ID or name, by domain, or by area.",
  "writes": false
 },
 "ha.get_history": {
  "args": [
   {
    "name": "entity_ids",
    "required": true,
    "types": [
     "array"
    ]
   },
   {
    "name": "start",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "end",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "help": "Optional workspace path (for example 'data/kitchen.csv'). With it, the tool writes its full result to that file and returns only a summary. The extension selects the format: .csv or .json.",
    "name": "output_file",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   }
  ],
  "description": "Read the state history of up to 50 entities in a time range. Give output_file to write the full history to a workspace file (one row for each state) and get only a summary.",
  "writes": false
 },
 "ha.get_state": {
  "args": [
   {
    "name": "entity_id",
    "required": true,
    "types": [
     "string",
     "array"
    ]
   },
   {
    "default": true,
    "name": "attributes",
    "required": false,
    "types": [
     "boolean",
     "array"
    ]
   },
   {
    "default": true,
    "name": "times",
    "required": false,
    "types": [
     "boolean"
    ]
   }
  ],
  "description": "Read the current state, attributes and times of one entity, or of a list of up to 50 entities in one call. Give a list when you need more than one entity: the result is {\"states\": [...]} in the order of the list. An unknown entity has state null. One entity outside your scope refuses the whole call. attributes: true (all, the default), false (none) or a list of the attribute keys to keep. times: true (the default) or false (no times). A large result (for example a list with all attributes) comes back as a summary and a workspace file, not as the full data. For a bulk read, set attributes to false or to the keys that you need, and times to false when you do not need them. last_changed: the last change of the value. last_updated: the last change of the value or an attribute. last_reported: the last report, also with the same value. An old last_changed with a recent last_reported means a live sensor with a steady value. last_reported can be up to one refresh interval late (the states option report_refresh_seconds, 5 minutes by default).",
  "writes": false
 },
 "ha.get_statistics": {
  "args": [
   {
    "name": "statistic_ids",
    "required": true,
    "types": [
     "array"
    ]
   },
   {
    "name": "start",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "end",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "choices": [
     "5minute",
     "hour",
     "day",
     "week",
     "month"
    ],
    "default": "hour",
    "name": "period",
    "required": false,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "help": "Optional workspace path (for example 'data/kitchen.csv'). With it, the tool writes its full result to that file and returns only a summary. The extension selects the format: .csv or .json.",
    "name": "output_file",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   }
  ],
  "description": "Read long-term statistics (mean, min, max, sum) of up to 50 entities. Give output_file to write the full statistics to a workspace file (one row for each period) and get only a summary.",
  "writes": false
 },
 "knowledge.delete": {
  "args": [
   {
    "name": "store_id",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "path",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "base_version",
    "required": false,
    "types": [
     "integer",
     "null"
    ]
   }
  ],
  "description": "Delete a file. Documents cannot be deleted.",
  "writes": true
 },
 "knowledge.list": {
  "args": [
   {
    "default": null,
    "name": "store_id",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "help": "Optional workspace path (for example 'data/kitchen.csv'). With it, the tool writes its full result to that file and returns only a summary. The extension selects the format: .csv or .json.",
    "name": "output_file",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   }
  ],
  "description": "Without store_id: list your attached knowledge stores. With store_id: list the files and documents in that store. Give output_file to write the list to a workspace file.",
  "writes": false
 },
 "knowledge.read": {
  "args": [
   {
    "name": "store_id",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "path",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "section",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "help": "Optional workspace path (for example 'data/kitchen.csv'). With it, the tool writes its full result to that file and returns only a summary. The extension selects the format: .csv or .json.",
    "name": "output_file",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   }
  ],
  "description": "Read a file or document, or one section of it. Give output_file to copy the full content to a workspace file as it is (for example an uploaded CSV file) and get only a summary.",
  "writes": false
 },
 "knowledge.search": {
  "args": [
   {
    "name": "query",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "store_ids",
    "required": false,
    "types": [
     "array",
     "null"
    ]
   },
   {
    "default": 10,
    "name": "limit",
    "required": false,
    "types": [
     "integer"
    ]
   }
  ],
  "description": "Search all attached stores, or the stores that you name.",
  "writes": false
 },
 "knowledge.write": {
  "args": [
   {
    "name": "store_id",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "path",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "choices": [
     "create",
     "append",
     "replace"
    ],
    "name": "mode",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "content",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "old_text",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "base_version",
    "required": false,
    "types": [
     "integer",
     "null"
    ]
   }
  ],
  "description": "Create a file, append to a file, or replace one exact passage (old_text). Give base_version, the version that you read.",
  "writes": true
 },
 "llm.ask": {
  "args": [
   {
    "name": "model",
    "required": true,
    "types": [
     "object"
    ]
   },
   {
    "name": "question",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "instructions",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": 1000,
    "name": "max_output_tokens",
    "required": false,
    "types": [
     "integer"
    ]
   }
  ],
  "description": "Ask a chat model one question and get its text answer. The model can be any model that the app knows and that the installation setting allowed_models allows. It gets no tools and no history: put what it needs in 'question'. The call counts towards your budget. To choose the model, call llm.list_models and compare the tier, prices and measured cost of models for the same job.",
  "writes": true
 },
 "llm.decide": {
  "args": [
   {
    "default": null,
    "name": "model",
    "required": false,
    "types": [
     "object",
     "null"
    ]
   },
   {
    "name": "values",
    "required": true,
    "types": [
     "object"
    ]
   },
   {
    "name": "questions",
    "required": true,
    "types": [
     "array"
    ]
   }
  ],
  "description": "Judge with a decision model: a yes or no question, a choice of one option, a rating or a score. Use it for each judgement, decision, classification or estimate. Each answer has a probability. Send typed questions (yes_no, choice, score) about 'values' in one request, in the format of a decision action. The model is a decision model that the app knows; without 'model', the decision model of your pipeline settings applies. The call counts towards your budget.",
  "writes": true
 },
 "llm.list_models": {
  "args": [
   {
    "choices": [
     "openai",
     "openrouter",
     "anthropic"
    ],
    "default": null,
    "name": "provider",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "text",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "reasoning",
    "required": false,
    "types": [
     "boolean",
     "null"
    ]
   },
   {
    "default": 50,
    "name": "limit",
    "required": false,
    "types": [
     "integer"
    ]
   },
   {
    "choices": [
     "none",
     "7d",
     "30d"
    ],
    "default": "7d",
    "name": "usage",
    "required": false,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "purpose",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "choices": [
     "price",
     "tier"
    ],
    "default": null,
    "name": "sort",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   }
  ],
  "description": "List the chat models the app knows: provider, model ID, context window, prices (USD/M tokens, or null), 'price_known' (false: a call usually fails), 'has_key' (false: no API key), reasoning efforts, 'allowed' (false: not in allowed_models), operator 'tier' and 'note', and 'usage' of all agents per purpose in the window usage (7d, 30d or none): calls, errors, time to first token, decode rate, USD per call, null below 20 samples. Compare models per purpose only. Filters: provider, text (ID or name), reasoning, purpose, limit (1 to 200, default 50). Sort: price (input+output rate, cheapest first) or tier (light first). Read only, no cost.",
  "writes": false
 },
 "logs.errors": {
  "args": [],
  "description": "The error fingerprints of the agent: the failures of the last 7 days with counts, and the delivery and fix state of each fingerprint ('fix_attempts'; rows 'attention:<hash>' are attention texts). The app keeps waking the agent for a failure that comes again. 'blocked_at' only marks the HA repair issue for the operator.",
  "writes": false
 },
 "logs.invocations": {
  "args": [
   {
    "choices": [
     "ok",
     "invalid",
     "failed"
    ],
    "default": null,
    "name": "status",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "choices": [
     "event",
     "schedule",
     "call",
     "peer"
    ],
    "default": null,
    "name": "kind",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "fingerprint",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "since",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": 20,
    "name": "limit",
    "required": false,
    "types": [
     "integer"
    ]
   }
  ],
  "description": "List the invocations of the agent, newest first, with filters: status, kind, fingerprint and since (a time).",
  "writes": false
 },
 "logs.read": {
  "args": [
   {
    "name": "invocation_id",
    "required": true,
    "types": [
     "string"
    ]
   }
  ],
  "description": "Read one invocation of the agent in full: the result, the error, the output and its tool calls.",
  "writes": false
 },
 "operator.ask": {
  "args": [
   {
    "name": "question",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "options",
    "required": false,
    "types": [
     "array"
    ]
   },
   {
    "default": false,
    "name": "multi_select",
    "required": false,
    "types": [
     "boolean"
    ]
   },
   {
    "default": true,
    "name": "allow_text",
    "required": false,
    "types": [
     "boolean"
    ]
   }
  ],
  "description": "Removed. Do not call it: each call fails. To ask the operator, post the question in the chat and pin it with self.pin.",
  "writes": false
 },
 "operator.request_call": {
  "args": [
   {
    "name": "tool",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "arguments",
    "required": false,
    "types": [
     "object"
    ]
   }
  ],
  "description": "Removed. Do not call it: each call fails. Call the tool directly: the app has no approvals.",
  "writes": false
 },
 "output.set": {
  "args": [
   {
    "name": "values",
    "required": true,
    "types": [
     "object"
    ]
   },
   {
    "default": null,
    "name": "attributes",
    "required": false,
    "types": [
     "object",
     "null"
    ]
   }
  ],
  "description": "Set the values of your managed outputs: values maps each output key to its value. A binary_sensor takes true or false, an enum sensor one of its options, a sensor with a unit, state_class or numeric device_class a number, and another sensor a text of at most 255 characters. null sets the state unknown. Optional attributes maps an output key of values to an object of state attributes (names a-z, 0-9 and _; each value any JSON value, lists and objects too; at most 14336 bytes as JSON); HA shows them on the entity. They are part of the value: a write without them clears them. Send the same value and attributes again to confirm it; a confirmation does not count against the limit of changed values in 60 s (guardrails.max_output_changes, default 120). Declare outputs in [outputs] of agent.toml. Each output is required: write or confirm it within its staleness duration (stale_after_seconds of the output or of [freshness], default 300), or the next turn gets a stale-outputs error. To keep a value, send it again unchanged, with the same attributes. required = false makes an output optional. The outputs of a result set no attributes, so they clear the attributes of a key.",
  "writes": true
 },
 "peer.list": {
  "args": [],
  "description": "List your peer agents. 'send_to' lists the agents that you may message, each with a status: ok, off, not_found, or not_accepted (it does not accept your messages). 'accept_from' lists the agents whose messages you accept. The user sets both lists in your core.",
  "writes": false
 },
 "peer.send": {
  "args": [
   {
    "name": "to",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "name": "text",
    "required": true,
    "types": [
     "string"
    ]
   }
  ],
  "description": "Send a short text message to a peer agent (by ID or name, from peer.list). The message starts a new invocation of the peer with source 'peer'. It does not wait: you get the invocation_id at once, and the peer pays for its own work. The peer can answer with a message of its own, which starts a new invocation of you. A message that you get has data.peer with the sender (agent_id, agent_name) and the depth of the chain. The app refuses a message that passes the depth limit or the hourly limit for the pair; do not answer every message with a message.",
  "writes": true
 },
 "radio.get_device": {
  "args": [
   {
    "name": "address",
    "required": true,
    "types": [
     "string"
    ]
   }
  ],
  "description": "Read one radio device by its address: its times, its resolved identity, name, manufacturer_ids, its last payload, and each scanner that heard it with its name, area_id, last_seen and last RSSI. The scanner RSSI values include the raw records of the last 3 minutes, so they are current. found is false when the store has no such address.",
  "writes": false
 },
 "radio.get_history": {
  "args": [
   {
    "name": "since",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "until",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "device",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "scanner",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "choices": [
     "raw",
     "minute"
    ],
    "default": "minute",
    "name": "resolution",
    "required": false,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "bucket_minutes",
    "required": false,
    "types": [
     "integer",
     "null"
    ]
   },
   {
    "default": null,
    "name": "limit",
    "required": false,
    "types": [
     "integer",
     "null"
    ]
   }
  ],
  "description": "Read the RSSI history (dBm) of one device, one scanner, or one pair (both), from since up to until (default: now; ISO 8601 times), in time order. resolution minute (the default) gives one row for each scanner, device and bucket: time (the start), rssi_mean, rssi_min, rssi_max and count; bucket_minutes joins minutes (1 to 1440). Without bucket_minutes the tool picks the smallest bucket that gives all the rows of each scanner and device pair in the range inside limit; the result gives the bucket_minutes it used. A bucket starts at a multiple of its size, so the first bucket can start before since. The minute rows cover the long window (up to 10 days) and trail the live data by up to 60 s. resolution raw gives each advert: time, scanner, address and rssi. Only the raw window (the last hours) has them, and a raw read covers at most 60 minutes: use the minute resolution for a longer range. limit: the most rows, 500 for minute (the default) and 800 for raw (the default). until after now counts as now. gaps lists the times when the store did not run or lost records, with a reason. A cut result has truncated: true and next_since: read the rest with since set to next_since (and the same bucket_minutes). A scanner can hear more devices than limit (phones change their address often): then one bucket has more rows than limit, the result is cut with no next_since and a message, and the rest of that bucket cannot be read. Give a device as well to read one pair.",
  "writes": false
 },
 "radio.list_devices": {
  "args": [
   {
    "default": null,
    "name": "since",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "identity",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "resolved",
    "required": false,
    "types": [
     "boolean",
     "null"
    ]
   },
   {
    "default": null,
    "name": "manufacturer",
    "required": false,
    "types": [
     "integer",
     "null"
    ]
   },
   {
    "default": null,
    "name": "scanner",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "area",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": 100,
    "name": "limit",
    "required": false,
    "types": [
     "integer"
    ]
   }
  ],
  "description": "List the radio devices (addresses), the last heard first. Filters: since (heard at or after this ISO 8601 time), identity (the ID of a resolved identity, a Private BLE Device), resolved (true: only resolved devices; false: only unresolved ones), manufacturer (a Bluetooth company ID, Apple is 76), scanner (heard by this scanner source) and area (heard by a scanner in this HA area ID). scanner and area look at the last hour when since is not given. limit: at most 500, default 100. Each device has address, kind, first_seen, last_seen, identity, name, manufacturer_ids, strongest (the scanner with the highest last RSSI) and scanners (a count). The device times, the scanner and area filters and the minute rows trail the live data by up to 60 s, because the store writes them once a minute. A cut list has truncated: true.",
  "writes": false
 },
 "radio.list_present": {
  "args": [],
  "description": "List the radio devices and the resolved identities that are present now: heard in the last gone_after_seconds (300 s by default). devices: address, identity (id and name, or null) and last_seen, the last heard first. identities: id, name, devices (a count) and last_seen. This is the state that the device_new, device_gone, identity_seen and identity_gone events change. A cut list has truncated: true.",
  "writes": false
 },
 "radio.list_scanners": {
  "args": [],
  "description": "List the radio scanners (HA Bluetooth adapters and proxies). Each has its source (the scanner ID of the other radio tools), kind, name, HA device_id and area_id, connectable, and first_seen and last_seen (seconds since the epoch, UTC).",
  "writes": false
 },
 "self.list_pins": {
  "args": [],
  "description": "List your open pins: the pin_id, the message_id, the title, the pinned message and the replies of the operator.",
  "writes": false
 },
 "self.pin": {
  "args": [
   {
    "name": "title",
    "required": true,
    "types": [
     "string"
    ]
   },
   {
    "default": null,
    "name": "text",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   },
   {
    "default": null,
    "name": "message_id",
    "required": false,
    "types": [
     "string",
     "null"
    ]
   }
  ],
  "description": "Pin a chat message that needs a response from the operator: a fact or a decision that only the operator has. Give 'text' to post a new chat message and pin it in one call, or 'message_id' to pin one of your earlier chat messages (post-<id> from an earlier self.pin, or turn-<turn ID> for the final text of an earlier turn). 'title' is a short title, at most 120 characters; the operator gets a notice with it. It does not wait: you get the pin_id at once. Keep working. The reply arrives later as a chat message that names the pin. Unpin it with self.unpin if you resolve it another way. Do not pin the same matter again while its pin is open.",
  "writes": true
 },
 "self.unpin": {
  "args": [
   {
    "name": "pin_id",
    "required": true,
    "types": [
     "string"
    ]
   }
  ],
  "description": "Unpin one of your pins, when you resolved the matter without a reply of the operator. An unpinned pin stays unpinned.",
  "writes": true
 }
}"""
TOOLS: dict[str, Any] = json.loads(_DATA)
