import type {
  CodeChanges,
  CodeCommit,
  CodeEntry,
  CodeFile,
  CodeFolder,
  CodeLog,
  CodeStorage,
} from "../../src/api/code";
import { DAY, HOUR, ago, sha } from "./util";

const FILES: Record<string, string> = {
  "agent.toml": `# The agent declaration (read by the app on each commit).
name = "heating"

[[subscriptions]]
event = "state_changed"
entities = ["sensor.hall_temperature", "sensor.bedroom_temperature"]

[[schedules]]
name = "morning"
cron = "30 6 * * 1-5"

[outputs.heating_mode]
platform = "sensor"
name = "Heating mode"
`,
  "OPERATOR.md":
    "# Operator notes\n\nKeep the bedroom below 19 °C at night. Never turn off the boiler.\n",
  "README.md":
    "# Heating agent\n\nThe agent keeps each room at its target. See `src/heating/` for the room table and the schedule.\n",
  "src/agent.py": `"""The entry point of the heating agent."""

from hagent import Context, Event

from heating.control import decide
from heating.rooms import ROOMS


async def handle(ctx: Context, event: Event) -> str:
    """Set each room to its target. Return a short summary."""
    changes = []
    for room in ROOMS:
        state = await ctx.ha.state(room.climate)
        target = decide(room, state, now=ctx.now)
        if target is not None:
            await ctx.ha.call("climate", "set_temperature",
                              entity_id=room.climate, temperature=target)
            changes.append(f"{room.name}: {target} °C")
    return "; ".join(changes) or "No change."
`,
  "src/heating/__init__.py": "",
  "src/heating/rooms.py": `from dataclasses import dataclass


@dataclass
class Room:
    name: str
    climate: str
    sensor: str
    target: float = 20.0
    night: float = 17.5


ROOMS = [
    Room("living room", "climate.living_room", "sensor.living_room_temperature", 20.5),
    Room("bedroom", "climate.bedroom", "sensor.bedroom_temperature", 18.0, 16.5),
    Room("study", "climate.study", "sensor.study_temperature", 19.5),
]
`,
  "src/heating/control.py": `from datetime import datetime

from .rooms import Room
from .schedule import is_night


def decide(room: Room, state: dict, now: datetime) -> float | None:
    """The new target of a room, or None when no change is due."""
    target = room.night if is_night(now) else room.target
    current = state.get("attributes", {}).get("temperature")
    if current is not None and abs(current - target) < 0.25:
        return None
    return target
`,
  "src/heating/schedule.py": `from datetime import datetime, time

NIGHT_START = time(22, 30)
NIGHT_END = time(6, 30)


def is_night(now: datetime) -> bool:
    t = now.time()
    return t >= NIGHT_START or t < NIGHT_END
`,
  "tests/test_rooms.py": `from heating.rooms import ROOMS


def test_each_room_has_a_sensor() -> None:
    assert all(room.sensor.startswith("sensor.") for room in ROOMS)
`,
  "tests/test_schedule.py": `from datetime import datetime

from heating.schedule import is_night


def test_night_edges() -> None:
    assert is_night(datetime(2026, 11, 30, 22, 30))
    assert not is_night(datetime(2026, 11, 30, 6, 30))
`,
  "memory/notes.md":
    "# Notes\n\n- The bedroom thermostat drops `current_temperature` after a firmware update.\n- The study gets sun after 13:00; the valve can close early.\n",
  "memory/decisions.md":
    "# Decisions\n\n- 2026-11-21: night setback of 3 °C, not 5 °C (slow warm-up).\n",
};

function folderEntries(path: string): CodeEntry[] {
  const prefix = path ? `${path}/` : "";
  const dirs = new Map<string, number>();
  const files: CodeEntry[] = [];
  for (const [name, text] of Object.entries(FILES)) {
    if (!name.startsWith(prefix)) continue;
    const rest = name.slice(prefix.length);
    const [head, ...tail] = rest.split("/");
    if (!head) continue;
    if (tail.length) dirs.set(head, (dirs.get(head) ?? 0) + 1);
    else
      files.push({
        name: head,
        path: prefix + head,
        kind: "file",
        size: new TextEncoder().encode(text).length,
      });
  }
  const folders: CodeEntry[] = [...dirs.entries()].map(([name, entries]) => ({
    name,
    path: prefix + name,
    kind: "dir",
    size: 0,
    entries,
  }));
  if (!path)
    folders.push({
      name: ".hagent",
      path: ".hagent",
      kind: "dir",
      size: 0,
      entries: 64,
    });
  return [
    ...folders.sort((a, b) => a.name.localeCompare(b.name)),
    ...files.sort((a, b) => a.name.localeCompare(b.name)),
  ];
}

export function codeFolder(path: string): CodeFolder {
  const entries = folderEntries(path);
  return {
    path,
    entries,
    count: entries.length,
    offset: 0,
    limit: 200,
    truncated: false,
    next_offset: null,
    listing_truncated: false,
  };
}

export function codeFile(path: string): CodeFile | undefined {
  const content = FILES[path];
  if (content === undefined) return undefined;
  return {
    path,
    kind: "file",
    size: content.length,
    content,
    binary: false,
    too_large: false,
  };
}

const SUBJECTS = [
  "Fall back to the sensor when the thermostat has no current temperature",
  "Add a schedule block for the study in the afternoon",
  "Skip the morning boost on Saturdays",
  "Night setback of 3 °C in the bedroom",
  "Test the night edges of the schedule",
  "Record the firmware issue in memory/notes.md",
  "Read the targets from the room table",
  "Do not change a target within 0.25 °C",
  "Declare the heating mode output",
  "Subscribe to the bedroom sensor",
];

const AUTHOR = { name: "hagent agent", email: "agent@hagent.invalid" };

export const COMMITS: CodeCommit[] = Array.from({ length: 34 }, (_, n) => {
  const subject = SUBJECTS[n % SUBJECTS.length] ?? "Change";
  const diff = `diff --git a/src/heating/rooms.py b/src/heating/rooms.py
index 3b18e51..a1f9c2d 100644
--- a/src/heating/rooms.py
+++ b/src/heating/rooms.py
@@ -8,9 +8,10 @@ class Room:
     climate: str
     sensor: str
     target: float = 20.0
+    night: float = 17.5


 ROOMS = [
     Room("living room", "climate.living_room", "sensor.living_room_temperature", 20.5),
-    Room("bedroom", "climate.bedroom", "sensor.bedroom_temperature", 18.0),
+    Room("bedroom", "climate.bedroom", "sensor.bedroom_temperature", 18.0, 16.5),
     Room("study", "climate.study", "sensor.study_temperature", 19.5),
 ]
diff --git a/tests/test_rooms.py b/tests/test_rooms.py
index 0d1e2f3..5c6b7a8 100644
--- a/tests/test_rooms.py
+++ b/tests/test_rooms.py
@@ -3,3 +3,7 @@ from heating.rooms import ROOMS

 def test_each_room_has_a_sensor() -> None:
     assert all(room.sensor.startswith("sensor.") for room in ROOMS)
+
+
+def test_night_is_below_the_target() -> None:
+    assert all(room.night < room.target for room in ROOMS)
`;
  return {
    id: sha(n),
    time: ago(n * 9 * HOUR + 2 * HOUR),
    author: AUTHOR,
    subject,
    message: `${subject}\n\nWake: ${n % 3 === 0 ? "chat" : "error"} (turn ${String(164 - n)}).`,
    parents: n === 33 ? [] : [sha(n + 1)],
    files: [
      { status: "M", path: "src/heating/rooms.py" },
      { status: n % 4 === 0 ? "A" : "M", path: "tests/test_rooms.py" },
    ],
    diff,
    truncated: false,
  };
});

export function codeLog(skip: number): CodeLog {
  const limit = 20;
  const page = COMMITS.slice(skip, skip + limit).map((c) => ({
    id: c.id,
    time: c.time,
    author: c.author,
    subject: c.subject,
    message: c.message,
  }));
  return {
    commits: page,
    skip,
    limit,
    next_skip: skip + limit < COMMITS.length ? skip + limit : null,
  };
}

export const CODE_CHANGES: CodeChanges = {
  head: sha(0),
  dirty: true,
  files: [
    { status: "M", path: "src/heating/schedule.py" },
    { status: "A", path: "tests/test_weekend.py" },
  ],
  refused: [],
  diff: `diff --git a/src/heating/schedule.py b/src/heating/schedule.py
index 9a8b7c6..1d2e3f4 100644
--- a/src/heating/schedule.py
+++ b/src/heating/schedule.py
@@ -1,9 +1,14 @@
 from datetime import datetime, time

 NIGHT_START = time(22, 30)
 NIGHT_END = time(6, 30)
+WEEKEND_END = time(8, 0)


 def is_night(now: datetime) -> bool:
     t = now.time()
-    return t >= NIGHT_START or t < NIGHT_END
+    end = WEEKEND_END if now.weekday() >= 5 else NIGHT_END
+    return t >= NIGHT_START or t < end
diff --git a/tests/test_weekend.py b/tests/test_weekend.py
new file mode 100644
--- /dev/null
+++ b/tests/test_weekend.py
@@ -0,0 +1,6 @@
+from datetime import datetime
+
+from heating.schedule import is_night
+
+def test_saturday_morning_is_night() -> None:
+    assert is_night(datetime(2026, 11, 28, 7, 30))
`,
  file_count: 2,
};

export const CODE_STORAGE: CodeStorage = {
  git_bytes: 3_412_000,
  warning_bytes: 200 * 1024 * 1024,
  warning: false,
  repack: {
    time: ago(2 * DAY),
    head: sha(5),
    before_bytes: 5_120_000,
    after_bytes: 3_300_000,
    error: null,
  },
};
