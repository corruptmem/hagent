"""Tests of the parser of agent.toml (task-66.6, design-code-first 6).

The parser checks the form of the file only. ``test_code_declarations.py``
tests the core check and the sync.
"""

from __future__ import annotations

import tomllib
from typing import Any

import pytest
from hagent_app.code.agent_toml import (
    GOAL_NOTE,
    MAX_DEPTH,
    MAX_FILE_BYTES,
    MAX_LOC_CHARS,
    MAX_MESSAGE_CHARS,
    OLD_NAMES_NOTE,
    Declarations,
    Invalid,
    parse,
)
from hagent_app.repos.render import layout_files
from hagent_app.repos.trigger_rewrite import WAKE_INSTRUCTIONS, WAKE_NOTE, rewrite

FULL = """
entry = "control.main:handle"
invocation = "typed"

[[triggers]]
id = "wake"
type = "time"
cron = "0 5 * * *"
deliver = "conversation"
instructions = "Check your code against the operator instructions."

[[triggers]]
id = "rooms"
type = "event"
entities = ["sensor.room_a_temperature", "sensor.room_b_temperature"]
debounce_seconds = 30

[[triggers]]
id = "door"
type = "event"
event_type = "door_opened"
enabled = false

[[triggers]]
id = "tick"
type = "time"
every_seconds = 300
data = { purpose = "control step" }

[[triggers]]
id = "daily"
type = "time"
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
    assert decl.triggers == {
        "wake": {
            "type": "time",
            "cron": "0 5 * * *",
            "deliver": "conversation",
            "instructions": "Check your code against the operator instructions.",
        },
        "rooms": {
            "type": "event",
            "entity_ids": ["sensor.room_a_temperature", "sensor.room_b_temperature"],
            "debounce_seconds": 30.0,
            "include_own_writes": False,
            "deliver": "code",
        },
        "door": {"type": "event", "event_type": "door_opened", "deliver": "code"},
        "tick": {
            "type": "time",
            "every_seconds": 300,
            "deliver": "code",
            "data": {"purpose": "control step"},
        },
        "daily": {
            "type": "time",
            "cron": "0 4 * * *",
            "deliver": "code",
            "note": "daily report",
        },
    }
    assert decl.disabled_triggers == ("door",)
    assert decl.notes == ()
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
    assert (decl.entry, decl.invocation) == ("agent:handle", "dict")
    # No trigger: the agent has no wake-up (TASK-160 removed the default).
    assert not (decl.triggers or decl.outputs)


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
    # TASK-160: a new repository has the wake trigger, with the same text
    # as the rewrite of an old file.
    assert decl.triggers == {
        "wake": {
            "type": "time",
            "every_seconds": 86400,
            "deliver": "conversation",
            "instructions": WAKE_INSTRUCTIONS,
        }
    }
    assert decl.notes == ()


@pytest.mark.parametrize(
    ("text", "loc", "part"),
    [
        ("x = nan", "agent.toml", "NaN"),
        ("x = inf", "agent.toml", "NaN"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60\n"
         "data = { t = 1979-05-27 }", "triggers.0.data.t", "dates and times"),
        ("entry = 5", "entry", "valid string"),
        ("entry = 'not an entry'", "entry", "pattern"),
        ("invocation = 'json'", "invocation", "'dict' or 'typed'"),
        ("unknown = 1", "unknown", "Extra inputs"),
        ("x = [", "agent.toml", "line 1"),
        ("[[triggers]]\nid = 'r'\ntype = 'event'\nentities = ['sensor.room_*']",
         "triggers.0", "entity patterns are not supported"),
        ("[[triggers]]\nid = 'r'\ntype = 'event'", "triggers.0", "exactly one"),
        ("[[triggers]]\nid = 'r'\ntype = 'event'\nevent_type = 'Bad Type'",
         "triggers.0.event_type", "pattern"),
        ("[[triggers]]\nid = 'R'\ntype = 'event'\nentities = ['light.a']",
         "triggers.0.id", "pattern"),
        ("[[triggers]]\nid = 'r'\ntype = 'event'\nentities = ['light.a']\n"
         "debounce_seconds = 100000", "triggers.0.debounce_seconds", "86400"),
        ("[[triggers]]\nid = 'r'\ntype = 'event'\nentities = ['light.a']\n"
         "cron = '0 4 * * *'", "triggers.0", "no cron"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'", "triggers.0", "exactly one"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\ncron = '* * * * *'\n"
         "every_seconds = 60", "triggers.0", "exactly one"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\ncron = 'nope'",
         "triggers.0.cron", ""),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 0",
         "triggers.0.every_seconds", "greater than or equal"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60\n"
         "entities = ['light.a']", "triggers.0", "no entities"),
        ("[[triggers]]\nid = 'a'\ntype = 'later'\nevery_seconds = 60",
         "triggers.0.type", "'time' or 'event'"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60\n"
         "deliver = 'chat'", "triggers.0.deliver", "'code' or 'conversation'"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60\n"
         "instructions = '" + "y" * 5000 + "'", "triggers.0.instructions", "4000"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60\n"
         "[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60",
         "agent.toml", "unique: a"),
        ("[[triggers]]\nid = 'a'\ntype = 'time'\nevery_seconds = 60\n"
         "data = { x = '" + "y" * 5000 + "' }", "triggers.0", "4000 characters"),
        # The old names are read as triggers: their errors name the trigger.
        ("[[schedules]]\nid = 'a'", "triggers.0", "exactly one"),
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
        ("[wake]\ncron = 'x'", "triggers.0.cron", ""),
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
        "[[triggers]]\nid = 'tick'\ntype = 'time'\ncron = '0 4 * * *'\n"
        'note = "' + "[" * 100 + '\\" ["'
    )
    assert valid(text).triggers["tick"]["note"].startswith("[[")


def test_a_long_location_and_message_are_clipped() -> None:
    found = parse(f"[outputs.{'k' * 5000}]\nplatform = 'x'\nname = 'n'".encode())
    assert isinstance(found, Invalid)
    assert found.messages
    for message in found.messages:
        assert len(message.loc) <= MAX_LOC_CHARS
        assert len(message.msg) <= MAX_MESSAGE_CHARS


def test_an_event_trigger_names_each_entity_once() -> None:
    found = invalid(
        "[[triggers]]\nid = 'a'\ntype = 'event'\nentities = ['sensor.a', 'sensor.a']"
    )
    assert any("unique: sensor.a" in msg for _, msg in found), found


def test_an_event_trigger_of_state_changed_points_to_entities() -> None:
    found = invalid(
        "[[triggers]]\nid = 'a'\ntype = 'event'\nevent_type = 'state_changed'"
    )
    assert any("entities" in msg for _, msg in found), found


# ---------------------------------------------------------- old names (TASK-160)

OLD = """
[wake]
cron = "0 5 * * *"

[[subscriptions]]
id = "rooms"
kind = "state"
entities = ["sensor.room_a_temperature"]

[[subscriptions]]
id = "tick"
kind = "event"
event_type = "door_opened"

[[schedules]]
id = "tick"
every_seconds = 300
"""


def test_the_old_names_are_read_as_triggers_with_a_note() -> None:
    """``[[schedules]]``, ``[[subscriptions]]`` and ``[wake]`` keep each
    wake-up: the parser reads them as triggers with the same IDs."""
    decl = valid(OLD)
    assert decl.notes == (OLD_NAMES_NOTE,)
    assert decl.triggers["tick"] == {
        "type": "time",
        "every_seconds": 300,
        "deliver": "code",
    }
    # One ID space: the event trigger of a taken ID gets a suffix.
    assert decl.triggers["tick_event"]["event_type"] == "door_opened"
    assert decl.triggers["rooms"]["entity_ids"] == ["sensor.room_a_temperature"]
    assert decl.triggers["wake"] == {
        "type": "time",
        "cron": "0 5 * * *",
        "deliver": "conversation",
        "instructions": WAKE_INSTRUCTIONS,
    }


def test_old_names_without_wake_get_the_default_wake_of_a_day() -> None:
    decl = valid(
        "[[schedules]]\nid = 'tick'\nevery_seconds = 300\n"
        "[core]\nname = 'Coder'\n[core.wake_up]\n"
    )
    assert decl.triggers["wake"]["every_seconds"] == 86400
    assert decl.triggers["wake"]["deliver"] == "conversation"
    # A file with no old name and no trigger has no wake-up.
    assert valid('entry = "agent:handle"').triggers == {}


def test_a_later_schedules_table_brings_no_default_wake() -> None:
    """Only a file before TASK-160 gets the default wake. A file in the
    trigger form with a new ``[[schedules]]`` table gets no second wake,
    and a file whose agent deleted the wake trigger gets none back."""
    schedule = "[[schedules]]\nid = 'tick'\nevery_seconds = 300\n"
    with_wake = (
        "[[triggers]]\nid = 'wake'\ntype = 'time'\nevery_seconds = 86400\n"
        "deliver = 'conversation'\n" + schedule
    )
    decl = valid(with_wake)
    assert set(decl.triggers) == {"wake", "tick"}
    assert set(valid(schedule).triggers) == {"tick"}
    for text in (with_wake, schedule):
        after = parse(rewrite(text.encode()))
        assert isinstance(after, Declarations)
        assert after.triggers == valid(text).triggers
        assert "wake_turn" not in after.triggers
    assert "wake" not in tomllib.loads(rewrite(schedule.encode()).decode())


def test_a_time_trigger_can_carry_the_review_mark() -> None:
    """``review = true`` marks the invocation as a review for handlers that
    match ``data.review``. It needs a time trigger with code delivery, and
    ``review = false`` is the same trigger as no field."""
    decl = valid(
        "[[triggers]]\nid = 'audit'\ntype = 'time'\ncron = '0 */2 * * *'\n"
        "review = true\n"
        "[[triggers]]\nid = 'plain'\ntype = 'time'\ncron = '0 3 * * *'\n"
        "review = false\n"
    )
    assert decl.triggers["audit"] == {
        "type": "time",
        "cron": "0 */2 * * *",
        "deliver": "code",
        "review": True,
    }
    assert "review" not in decl.triggers["plain"]
    refused = invalid(
        "[[triggers]]\nid = 'a'\ntype = 'time'\ncron = '0 3 * * *'\n"
        "deliver = 'conversation'\nreview = true\n"
    )
    assert any("review applies to code delivery only" in m for _, m in refused)
    refused = invalid(
        "[[triggers]]\nid = 'a'\ntype = 'event'\n"
        "entities = ['sensor.room_a_temperature']\nreview = true\n"
    )
    assert any("an event trigger has no review" in m for _, m in refused)


def test_the_alias_and_the_rewrite_keep_the_review_mark() -> None:
    """A ``[[schedules]]`` table with ``review = true`` keeps the mark in
    the alias and in the rewritten file."""
    text = "[[schedules]]\nid = 'audit'\ncron = '0 */2 * * *'\nreview = true\n"
    before = valid(text)
    assert before.triggers["audit"]["review"] is True
    assert before.triggers["audit"]["deliver"] == "code"
    data = rewrite(text.encode())
    [table] = tomllib.loads(data.decode())["triggers"]
    assert table["review"] is True
    after = parse(data)
    assert isinstance(after, Declarations)
    assert after.triggers == before.triggers


def test_the_rewrite_keeps_a_file_with_a_date() -> None:
    """A value with no TOML form in the render (a date) never stops the
    repository sync: the file stays as it is."""
    data = (
        b"[[schedules]]\nid = 'once'\nat = 2026-01-01T00:00:00Z\n"
        b"data = { when = 2026-01-01T00:00:00Z }\n"
    )
    assert rewrite(data) == data


def test_the_wake_trigger_takes_another_id_when_wake_is_taken() -> None:
    decl = valid(
        "[[triggers]]\nid = 'wake'\ntype = 'time'\ncron = '0 3 * * *'\n"
        "[wake]\ncron = '0 5 * * *'\n"
    )
    assert decl.triggers["wake"]["cron"] == "0 3 * * *"
    assert decl.triggers["wake_turn"]["cron"] == "0 5 * * *"


def test_the_rewrite_gives_the_same_declarations_without_old_names() -> None:
    before = valid(OLD)
    text = rewrite(OLD.encode())
    assert set(tomllib.loads(text.decode())) == {"triggers"}
    after = parse(text)
    assert isinstance(after, Declarations)
    assert after.triggers == before.triggers
    assert after.notes == ()
    # A second rewrite changes nothing, and a file with no old name stays.
    assert rewrite(text) == text
    plain = b'entry = "agent:handle"\n'
    assert rewrite(plain) == plain


def test_the_rewrite_keeps_a_file_it_cannot_read() -> None:
    for data in (b"[[schedules]\n", b"\xff\xfe", b"schedules = [1]\n"):
        assert rewrite(data) == data


def test_the_stored_form_before_task_160_reads_as_triggers() -> None:
    """A declarations row that the release before TASK-160 stored."""
    old = {
        "entry": "agent:handle",
        "invocation": "dict",
        "wake": {"cron": "0 5 * * *"},
        "subscriptions": {
            "tick": {"event_type": "door_opened"},
        },
        "schedules": {
            "tick": {"type": "interval", "every_seconds": 300, "review": True},
        },
        "outputs": {},
    }
    decl = Declarations.from_data("sha", old)
    # review: true keeps code delivery and the review mark (task-59), as
    # the migration of the stored items does.
    assert decl.triggers["tick"] == {
        "type": "time",
        "every_seconds": 300,
        "deliver": "code",
        "review": True,
    }
    assert decl.triggers["tick_event"] == {
        "type": "event",
        "event_type": "door_opened",
        "deliver": "code",
    }
    assert decl.triggers["wake"]["cron"] == "0 5 * * *"
    assert decl.triggers["wake"]["deliver"] == "conversation"


def test_an_old_stored_form_with_no_items_keeps_the_default_wake() -> None:
    """The release before TASK-160 stored empty maps and ``wake`` null for a
    file with no schedule, no subscription and no ``[wake]``: that agent
    had the default wake of 24 hours."""
    old: dict[str, Any] = {
        "entry": "agent:handle",
        "invocation": "typed",
        "wake": None,
        "subscriptions": {},
        "schedules": {},
        "outputs": {},
    }
    decl = Declarations.from_data("sha", old)
    assert decl.triggers == {
        "wake": {
            "type": "time",
            "every_seconds": 86400,
            "deliver": "conversation",
            "instructions": WAKE_INSTRUCTIONS,
        }
    }


# A file of the release before TASK-160 with no old name: the old template
# had each example commented out. Its core still holds the table wake_up,
# which the old render wrote for each definition.
PRE_160_PLAIN = """\
entry = "agent:handle"
invocation = "typed"

# [wake]
# cron = "0 5 * * *"

[outputs.flow_target]
platform = "sensor"
name = "Flow target"

[core]
name = "Coder"

[core.wake_up]
"""


def test_a_file_before_task_160_with_no_old_name_keeps_the_default_wake() -> None:
    decl = valid(PRE_160_PLAIN)
    assert decl.triggers == {
        "wake": {
            "type": "time",
            "every_seconds": 86400,
            "deliver": "conversation",
            "instructions": WAKE_INSTRUCTIONS,
        }
    }
    assert WAKE_NOTE in decl.notes
    # After TASK-160 the core has no wake_up: an agent that deleted its wake
    # trigger gets no new one.
    after = PRE_160_PLAIN.replace("\n[core.wake_up]\n", "")
    assert valid(after).triggers == {}


def test_the_rewrite_writes_the_default_wake_once() -> None:
    text = rewrite(PRE_160_PLAIN.encode())
    data = tomllib.loads(text.decode())
    assert [t["id"] for t in data["triggers"]] == ["wake"]
    after = parse(text)
    assert isinstance(after, Declarations)
    assert after.triggers == valid(PRE_160_PLAIN).triggers
    # The core sync then writes the core without wake_up. When the agent
    # deletes its wake trigger later, the file stays as it is.
    gone = PRE_160_PLAIN.replace("\n[core.wake_up]\n", "").encode()
    assert rewrite(gone) == gone
    assert valid(gone.decode()).triggers == {}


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
name = "Bedroom Readings"
suggested_area = "bedroom"
model = "Room readings"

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
            "name": "Bedroom Readings",
            "suggested_area": "bedroom",
            "model": "Room readings",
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
