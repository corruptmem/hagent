/** The slash commands of the chat composer (TASK-161). */
import { describe, expect, it } from "vitest";
import { MACHINE_COMMANDS } from "../../harnesses/machine/panels/registry";
import { chatSearch, exactCommand, matchCommands, slashWord } from "./views";

describe("the slash commands", () => {
  it("finds a command by its name or an old name", () => {
    expect(exactCommand("/pins", MACHINE_COMMANDS)?.view).toBe("pins");
    expect(exactCommand("/schedules", MACHINE_COMMANDS)?.name).toBe(
      "subscriptions",
    );
    expect(exactCommand("/plan", MACHINE_COMMANDS)).toBeNull();
    expect(
      matchCommands("term", MACHINE_COMMANDS).map((c) => c.name),
    ).toContain("terminal");
  });

  it("knows a text that is only a command word", () => {
    expect(slashWord("/plan ")).toBe("plan");
    expect(slashWord("/plan now")).toBeNull();
    expect(slashWord("plan")).toBeNull();
  });

  it("keeps the panel of the address", () => {
    expect(chatSearch({ view: "trace" })).toEqual({ view: "trace" });
    expect(chatSearch({ view: "No Panel" })).toEqual({});
    expect(chatSearch({ view: "outputs", output: "a" })).toEqual({
      view: "outputs",
      output: "a",
    });
  });
});
