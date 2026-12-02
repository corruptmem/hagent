"""Tests of the parser of agent.toml (task-66.6, design-code-first 6).

The parser checks the form of the file only. ``test_code_declarations.py``
tests the core check and the sync.
"""

from __future__ import annotations

import pytest
from hagent_app.code.agent_toml import (
    GOAL_NOTE,
    MAX_DEPTH,
    MAX_FILE_BYTES,
    MAX_LOC_CHARS,
    MAX_MESSAGE_CHARS,
    Declarations,
    Invalid,
    parse,
)
from hagent_app.repos.render import layout_files

FULL = """
entry = "control.main:handle"
invocation = "typed"

[wake]
cron = "0 5 * * *"

[[subscriptions]]
id = "rooms"
kind = "state"
entities = ["sensor.room_a_temperature", "sensor.room_b_temperature"]
debounce_seconds = 30

[[subscriptions]]
id = "door"
kind = "event"
event_type = "door_opened"

[[schedules]]
id = "tick"
every_seconds = 300
data = { purpose = "control step" }

[[schedules]]
id = "daily"
cron = "0 4 * * *"
note = "daily report"

[outputs.flow_target]
platform = "sensor"
name = "Flow target"
unit = "°C"
device_class = "temperature"

[outputs.heating]
platform = "binary_sensor"
name = "Heating on"

[tools]
llm_hidden = ["ha.get_history"]

[index]
exclude = ["workspace/raw/**"]
"""


def valid(text: str) -> Declarations:
    found = parse(text.encode())
    assert isinstance(found, Declarations), found
    return found


def invalid(text: str | bytes) -> list[tuple[str, str]]:
    found = parse(text if isinstance(text, bytes) else text.encode())
    assert isinstance(found, Invalid), found
    return [(m.loc, m.msg) for m in found.messages]


def test_a_full_file_maps_to_the_specs_of_the_self_tools() -> None:
    decl = valid(FULL)
    assert decl.entry == "control.main:handle"
    assert decl.invocation == "typed"
    assert decl.wake_cron == "0 5 * * *"
    assert decl.subscriptions == {
        "rooms": {
            "event_type": "state_changed",
            "entity_ids": ["sensor.room_a_temperature", "sensor.room_b_temperature"],
            "debounce_seconds": 30.0,
            "include_own_writes": False,
        },
        "door": {"event_type": "door_opened"},
    }
    assert decl.schedules == {
        "tick": {
            "type": "interval",
            "every_seconds": 300,
            "review": False,
            "data": {"purpose": "control step"},
        },
        "daily": {
            "type": "cron",
            "cron": "0 4 * * *",
            "review": False,
            "note": "daily report",
        },
    }
    assert decl.outputs["flow_target"] == {
        "key": "flow_target",
        "name": "Flow target",
        "platform": "sensor",
        "unit": "°C",
        "device_class": "temperature",
    }
    assert decl.outputs["heating"]["platform"] == "binary_sensor"
    assert decl.llm_hidden == ("ha.get_history",)
    assert decl.index_exclude == ("workspace/raw/**",)
    # The stored form gives the same declarations back.
    assert Declarations.from_data(decl.sha256, decl.to_data()) == decl


def test_an_empty_file_has_the_defaults() -> None:
    decl = valid("")
    assert (decl.entry, decl.invocation, decl.wake_cron) == (
        "agent:handle",
        "dict",
        None,
    )
    assert not (decl.subscriptions or decl.schedules or decl.outputs)


def test_the_layout_of_a_new_repository_is_valid_and_typed() -> None:
    from hagent_app.agents.definition import AgentDefinition  # noqa: PLC0415
    from hagent_app.envs.files import EnvFiles  # noqa: PLC0415

    definition = AgentDefinition.model_validate(
        {
            "name": "Coder",
            "kind": "code",
            "instructions": "x",
            "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
        }
    )
    files = layout_files(definition, EnvFiles(b"", b""))
    decl = parse(files["agent.toml"])
    assert isinstance(decl, Declarations)
    assert decl.invocation == "typed"


@pytest.mark.parametrize(
    ("text", "loc", "part"),
    [
        ("x = nan", "agent.toml", "NaN"),
        ("x = inf", "agent.toml", "NaN"),
        ("[[schedules]]\nid = 'a'\nevery_seconds = 60\ndata = { t = 1979-05-27 }",
         "schedules.0.data.t", "dates and times"),
        ("entry = 5", "entry", "valid string"),
        ("entry = 'not an entry'", "entry", "pattern"),
        ("invocation = 'json'", "invocation", "'dict' or 'typed'"),
        ("unknown = 1", "unknown", "Extra inputs"),
        ("x = [", "agent.toml", "line 1"),
        ("[[subscriptions]]\nid = 'r'\nentities = ['sensor.room_*']",
         "subscriptions.0", "entity patterns are not supported"),
        ("[[subscriptions]]\nid = 'r'", "subscriptions.0", "needs entities"),
        ("[[subscriptions]]\nid = 'r'\nkind = 'event'", "subscriptions.0",
         "needs event_type"),
        ("[[subscriptions]]\nid = 'r'\nkind = 'event'\nevent_type = 'Bad Type'",
         "subscriptions.0.event_type", "pattern"),
        ("[[subscriptions]]\nid = 'R'\nentities = ['light.a']",
         "subscriptions.0.id", "pattern"),
        ("[[subscriptions]]\nid = 'r'\nentities = ['light.a']\n"
         "debounce_seconds = 100000", "subscriptions.0.debounce_seconds", "86400"),
        ("[[schedules]]\nid = 'a'", "schedules.0", "exactly one"),
        ("[[schedules]]\nid = 'a'\ncron = '* * * * *'\nevery_seconds = 60",
         "schedules.0", "exactly one"),
        ("[[schedules]]\nid = 'a'\ncron = 'nope'", "schedules.0.cron", ""),
        ("[[schedules]]\nid = 'a'\nevery_seconds = 0", "schedules.0.every_seconds",
         "greater than or equal"),
        ("[[schedules]]\nid = 'a'\nevery_seconds = 60\n[[schedules]]\nid = 'a'\n"
         "every_seconds = 60", "agent.toml", "unique: a"),
        ("[[schedules]]\nid = 'a'\nevery_seconds = 60\ndata = { x = '"
         + "y" * 5000 + "' }", "schedules.0", "4000 characters"),
        ("[outputs.x]\nplatform = 'light'\nname = 'n'", "outputs.x.platform",
         "'sensor' or 'binary_sensor'"),
        ("[outputs.Bad]\nplatform = 'sensor'\nname = 'n'", "outputs.Bad", "pattern"),
        ("[outputs.x]\nkey = 'y'\nplatform = 'sensor'\nname = 'n'", "outputs.x.key",
         "table name"),
        ("[outputs.x]\nplatform = 'binary_sensor'\nname = 'n'\nunit = 'W'",
         "outputs.x", "no unit"),
        ("[tools]\nllm_hidden = ['nope']", "tools.llm_hidden.0", "pattern"),
        ("[index]\nexclude = ['../x']", "index.exclude.0", ".. part"),
        ("[index]\nexclude = ['/etc']", "index.exclude.0", ".. part"),
        ("[wake]\ncron = 'x'", "wake.cron", ""),
        # TASK-83: declared inputs.
        ("[inputs.x]\nplatform = 'radio'\nname = 'n'", "inputs.x", "tag 'radio'"),
        ("[inputs.Bad]\nplatform = 'button'\nname = 'n'", "inputs.Bad", "pattern"),
        ("[inputs.x]\nkey = 'y'\nplatform = 'button'\nname = 'n'", "inputs.x.key",
         "table name"),
        ("[inputs.x]\nplatform = 'select'\nname = 'n'", "inputs.x.options",
         "required"),
        ("[inputs.x]\nplatform = 'select'\nname = 'n'\noptions = ['a', 'a']",
         "inputs.x", "unique"),
        ("[inputs.x]\nplatform = 'select'\nname = 'n'\noptions = ['a']\n"
         "initial = 'b'", "inputs.x", "one of the options"),
        ("[inputs.x]\nplatform = 'number'\nname = 'n'\nmin = 5\nmax = 1",
         "inputs.x", "less than max"),
        ("[inputs.x]\nplatform = 'number'\nname = 'n'\nmin = 0\nmax = 1e300",
         "inputs.x", "finite number"),
        ("[inputs.x]\nplatform = 'number'\nname = 'n'\nmin = 0\nmax = 1\n"
         "step = 0", "inputs.x.step", "greater than 0"),
        ("[inputs.x]\nplatform = 'text'\nname = 'n'\nmax = 256", "inputs.x.max",
         "255"),
        ("[inputs.x]\nplatform = 'text'\nname = 'n'\npattern = '.*'",
         "inputs.x.pattern", "not permitted"),
        ("[inputs.x]\nplatform = 'button'\nname = 'n'\ninitial = true",
         "inputs.x.initial", "not permitted"),
        ("[inputs.x]\nplatform = 'switch'\nname = 'n'\ninitial = 'on'",
         "inputs.x.initial", "boolean"),
    ],
)  # fmt: skip
def test_a_bad_file_names_the_location_and_the_reason(
    text: str, loc: str, part: str
) -> None:
    found = invalid(text)
    assert any(m_loc == loc and part in msg for m_loc, msg in found), found


def test_a_large_or_binary_file_is_refused_without_a_parse() -> None:
    assert invalid(b"#" * (MAX_FILE_BYTES + 1)) == [
        ("agent.toml", f"the file is larger than {MAX_FILE_BYTES} bytes")
    ]
    assert invalid(b"\xff\xfe") == [("agent.toml", "the file is not UTF-8")]


def test_a_message_never_holds_the_input_value() -> None:
    secret = "marker-5f1c9a"
    for text in (
        f"entry = '{secret}'",
        f"[[subscriptions]]\nid = '{secret}'\nentities = ['light.a']",
        f"[outputs.x]\nplatform = '{secret}'\nname = 'n'",
        f"x = '{secret}' = 1",
    ):
        found = parse(text.encode())
        assert isinstance(found, Invalid)
        assert all(secret not in m.loc + m.msg for m in found.messages), found


DEEP = f"the file nests arrays or tables deeper than {MAX_DEPTH} levels"


@pytest.mark.parametrize(
    "text",
    [
        "x = " + "[" * 1000 + "]" * 1000,
        "x = " + "{a = " * 1000 + "1" + "}" * 1000,
        "[[schedules]]\nid = 'tick'\ncron = '0 4 * * *'\ndata = "
        + "{a = " * 1000
        + "1"
        + "}" * 1000,
        "[[schedules]]\nid = 'tick'\ncron = '0 4 * * *'\ndata."
        + ".".join(["a"] * 1000)
        + " = 1",
        "[" + ".".join(["a"] * 1000) + "]\nx = 1",
    ],
    ids=["array", "inline_table", "schedule_data", "dotted_key", "table_header"],
)
def test_a_deep_file_is_refused_with_a_message(text: str) -> None:
    assert invalid(text) == [("agent.toml", DEEP)]


def test_brackets_in_strings_and_comments_do_not_count() -> None:
    text = (
        "# " + "[" * 100 + "\n"
        "[[schedules]]\nid = 'tick'\ncron = '0 4 * * *'\n"
        'note = "' + "[" * 100 + '\\" ["'
    )
    assert valid(text).schedules["tick"]["note"].startswith("[[")


def test_a_long_location_and_message_are_clipped() -> None:
    found = parse(f"[outputs.{'k' * 5000}]\nplatform = 'x'\nname = 'n'".encode())
    assert isinstance(found, Invalid)
    assert found.messages
    for message in found.messages:
        assert len(message.loc) <= MAX_LOC_CHARS
        assert len(message.msg) <= MAX_MESSAGE_CHARS


def test_a_subscription_names_each_entity_once() -> None:
    found = invalid("[[subscriptions]]\nid = 'a'\nentities = ['sensor.a', 'sensor.a']")
    assert any("unique: sensor.a" in msg for _, msg in found), found


def test_an_event_subscription_of_state_changed_points_to_kind_state() -> None:
    found = invalid(
        "[[subscriptions]]\nid = 'a'\nkind = 'event'\nevent_type = 'state_changed'"
    )
    assert any('kind = "state"' in msg for _, msg in found), found


# ------------------------------------------------------------ goal (TASK-100)


def test_an_old_goal_table_is_ignored_with_a_note() -> None:
    """AC5: TASK-100 removed the [goal] table. An old file stays valid: the
    table is ignored, and the declarations carry a note for the agent."""
    decl = valid('[goal]\ntext = "Tune the heating model"\ndone = true\n')
    assert decl.notes == (GOAL_NOTE,)
    assert "goal" not in decl.to_data()
    assert valid("").notes == ()


def test_an_old_stored_form_with_a_goal_still_loads() -> None:
    old = Declarations.from_data(
        "sha", {"entry": "agent:handle", "goal": {"text": "Tune it", "done": True}}
    )
    assert old.entry == "agent:handle"
    assert "goal" not in old.to_data()


@pytest.mark.parametrize(
    "text",
    ['[goal]\ntext = ""\n', "[goal]\ndone = true\n", '[goal]\ntext = "a"\nx = 1\n'],
)
def test_any_old_goal_table_is_ignored(text: str) -> None:
    """A [goal] table that TASK-80.1 refused is now ignored too."""
    decl = parse(text.encode())
    assert isinstance(decl, Declarations)
    assert decl.notes == (GOAL_NOTE,)


def test_declared_inputs_map_to_their_specs() -> None:
    """TASK-83: each kind of input in its checked form. The stored form
    reads back the same, and an older stored form has no inputs."""
    decl = parse(
        b"""
[inputs.too_cold]
platform = "button"
name = "Too cold"
icon = "mdi:snowflake"

[inputs.mode]
platform = "select"
name = "Mode"
options = ["eco", "comfort"]
initial = "eco"

[inputs.target]
platform = "number"
name = "Target"
min = 15
max = 25
step = 0.5
unit = "C"
mode = "slider"

[inputs.note]
platform = "text"
name = "Note"
max = 40

[inputs.boost]
platform = "switch"
name = "Boost"
device_class = "switch"
initial = false
"""
    )
    assert isinstance(decl, Declarations), decl
    assert decl.inputs == {
        "too_cold": {
            "key": "too_cold",
            "name": "Too cold",
            "platform": "button",
            "icon": "mdi:snowflake",
        },
        "mode": {
            "key": "mode",
            "name": "Mode",
            "platform": "select",
            "options": ["eco", "comfort"],
            "initial": "eco",
        },
        "target": {
            "key": "target",
            "name": "Target",
            "platform": "number",
            "min": 15.0,
            "max": 25.0,
            "step": 0.5,
            "unit": "C",
            "mode": "slider",
        },
        "note": {
            "key": "note",
            "name": "Note",
            "platform": "text",
            "min": 0,
            "max": 40,
        },
        "boost": {
            "key": "boost",
            "name": "Boost",
            "platform": "switch",
            "device_class": "switch",
            "initial": False,
        },
    }
    again = Declarations.from_data(decl.sha256, decl.to_data())
    assert again == decl
    old = {k: v for k, v in decl.to_data().items() if k != "inputs"}
    assert Declarations.from_data("x", old).inputs == {}


DEVICES = """
[devices.bedroom]
name = "Bedroom Climate Fusion"
suggested_area = "bedroom"
model = "Climate Fusion"

[devices.hall]
name = "Hall"

[outputs.bedroom_temp]
platform = "sensor"
name = "Temperature"
device = "bedroom"

[outputs.flow]
platform = "sensor"
name = "Flow"
"""


def test_declared_devices_map_to_their_specs() -> None:
    """TASK-137: a [devices.<key>] table declares a managed device, and an
    output names it with ``device``."""
    decl = parse(DEVICES.encode())
    assert isinstance(decl, Declarations), decl
    assert decl.devices == {
        "bedroom": {
            "key": "bedroom",
            "name": "Bedroom Climate Fusion",
            "suggested_area": "bedroom",
            "model": "Climate Fusion",
        },
        "hall": {"key": "hall", "name": "Hall"},
    }
    assert decl.outputs["bedroom_temp"]["device"] == "bedroom"
    assert "device" not in decl.outputs["flow"]
    # The stored form keeps the devices; an older stored form has none.
    again = Declarations.from_data(decl.sha256, decl.to_data())
    assert again.devices == decl.devices
    old = {k: v for k, v in decl.to_data().items() if k != "devices"}
    assert Declarations.from_data(decl.sha256, old).devices == {}


@pytest.mark.parametrize(
    ("text", "loc"),
    [
        ("[outputs.a]\nplatform='sensor'\nname='A'\ndevice='nope'", "outputs.a.device"),
        ("[devices.Bad]\nname='A'", "devices.Bad"),
        ("[devices.a]\nkey='a'\nname='A'", "devices.a.key"),
        ("[devices.a]\nname=''", "devices.a.name"),
        ("[devices.a]\nname='A'\narea='x'", "devices.a.area"),
    ],
)
def test_a_bad_device_table_names_its_location(text: str, loc: str) -> None:
    found = parse(text.encode())
    assert isinstance(found, Invalid)
    assert loc in [m.loc for m in found.messages], found.messages


def test_the_device_tables_have_a_runaway_bound() -> None:
    text = "".join(f"[devices.d{n}]\nname='D'\n" for n in range(51))
    found = parse(text.encode())
    assert isinstance(found, Invalid)
    assert [m.loc for m in found.messages] == ["devices"]
