import { describe, expect, it } from "vitest";
import type { FieldChange } from "../api/types";
import { compareDefinitions } from "./definitionChanges";

const NAMES = {
  agent: (id: string) => (id === "a".repeat(32) ? "Heating" : id),
  target: (_kind: string, id: string) => (id === "dev1" ? "Boiler" : id),
};

const compare = (...changes: [string, unknown, unknown][]) =>
  compareDefinitions(
    changes.map(([path, old, next]): FieldChange => ({ path, old, new: next })),
    NAMES,
  );

describe("the permissions of a change of a definition", () => {
  it("names each target, service and host that comes back or goes away", () => {
    const found = compare(
      ["tools.ha.control.domains", [], ["lock"]],
      ["tools.ha.read.entities", ["sensor.a", "sensor.b"], ["sensor.b"]],
      ["tools.ha.control.devices", [], ["dev1"]],
      ["tools.ha.services.allow", ["script.x"], ["script.y"]],
      ["tools.ha.services.any", false, true],
      ["machine.egress", [], ["example.com:443"]],
      ["peers.send_to", ["a".repeat(32)], []],
    );

    expect(found.back).toEqual([
      "Control domain lock",
      "Control device Boiler",
      "Call service script.y",
      "Call each direct service",
      "Connect to example.com:443",
    ]);
    expect(found.gone).toEqual([
      "Read entity sensor.a",
      "Call service script.x",
      "Send messages to Heating",
    ]);
    expect(found.changed).toEqual([]);
    expect(found.other).toEqual([]);
  });

  it("names each switch that comes back", () => {
    const found = compare(
      ["tools.ha.admin", false, true],
      ["tools.ha.read.all", false, true],
      ["tools.ha.control.all", true, false],
      // The app leaves out an automation right that the agent does not have.
      ["tools.ha.automations.change", null, true],
      ["tools.radio", false, true],
      ["tools.notes", true, false],
      ["machine.notify_critical", false, true],
      ["machine.provider_tools", null, ["web_search"]],
    );

    expect(found.back).toEqual([
      "Home Assistant admin",
      "Read all of Home Assistant",
      "Change automations with no question",
      "Read the radio store",
      "Send critical notices",
      "Use the provider tool web_search",
    ]);
    expect(found.gone).toEqual([
      "Control all of Home Assistant",
      "Change notes",
    ]);
  });

  it("counts an exception the other way round", () => {
    const found = compare(
      ["tools.ha.control.except.entities", ["lock.front"], null],
      ["tools.ha.read.except.domains", null, ["camera"]],
    );

    expect(found.back).toEqual([
      "Control entity lock.front again (the exception goes)",
    ]);
    expect(found.gone).toEqual(["Read of domain camera (new exception)"]);
  });

  it("says which way a limit moves", () => {
    const found = compare(
      ["budget.daily_usd", 1, 5],
      ["guardrails.max_ha_changes", 10, null],
      ["guardrails.max_model_calls", null, 3],
      ["guardrails.output_keys", ["a_*"], []],
      ["guardrails.output_platforms", [], ["sensor"]],
      ["machine.limits.memory_mib", 512, null],
    );

    expect(found.back).toEqual([
      "Daily budget: 1 → 5",
      "Maximum HA changes per minute: 10 → No limit",
      "Each output key",
    ]);
    expect(found.gone).toEqual([
      "Maximum handler model calls per call: No limit → 3",
      "Each output platform",
    ]);
    // The app does not say which value the machine settings have.
    expect(found.changed).toEqual(["Memory (MiB): 512 → Machine settings"]);
  });

  it("names the remote of a repository and a removed effort cap", () => {
    const url = "https://github.com/o/r";
    const found = compare(
      ["machine.repos.site.remote.url", null, url],
      ["machine.repos.site.remote.push", null, true],
      ["machine.repos.site.remote.allow_public", null, true],
      ["machine.effort_caps", { "openai/gpt-6": "low" }, null],
    );

    expect(found.back).toEqual([
      `Repository site: push to ${url}`,
      "Repository site: push to the remote",
      "Repository site: push to a public repository",
      "No effort limit for openai/gpt-6 (was low)",
    ]);
  });

  it("puts each other field apart", () => {
    const found = compare(
      ["name", "Old", "New"],
      ["operator_instructions", null, "Be careful."],
      ["skills", [], [{ name: "notes", version: 2 }]],
      ["concurrency.max_unanswered", 1, 2],
    );

    expect([found.back, found.gone, found.changed]).toEqual([[], [], []]);
    expect(found.other).toEqual([
      "Name",
      "Operator instructions",
      "Skills in every turn",
      "Maximum items with no answer",
    ]);
    expect(found.fields.map((f) => f.permission)).toEqual([
      false,
      false,
      false,
      false,
    ]);
    expect(found.fields[2]?.added).toEqual(["notes v2"]);
  });

  it("treats a field that it does not know as a permission", () => {
    const found = compare(["tools.new_thing", false, true]);

    expect(found.back).toEqual(["tools.new_thing"]);
    expect(found.fields[0]?.permission).toBe(true);
  });

  it("shows the hidden characters of a name", () => {
    const found = compare(["machine.egress", [], ["a‮b:443"]]);

    expect(found.back).toEqual(["Connect to a⟨U+202E⟩b:443"]);
  });
});
