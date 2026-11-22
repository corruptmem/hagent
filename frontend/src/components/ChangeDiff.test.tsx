import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ChangeDiff } from "./ChangeDiff";

describe("ChangeDiff", () => {
  it("shows the new line of a one-line change as added", () => {
    // The app sends one item per diff line (review L1): a last line
    // without a line break never joins the added line.
    render(
      <ChangeDiff
        diff={{
          action: "agent.update",
          target: { kind: "agent", id: "c".repeat(32), name: "Hall" },
          changes: [
            {
              path: "instructions",
              old: "a\nb",
              new: "a\nb plus unlock",
              unified: [
                "--- old",
                "+++ new",
                "@@ -1,2 +1,2 @@",
                " a",
                "-b",
                "+b plus unlock",
              ],
            },
          ],
        }}
      />,
    );
    const lines = screen.getByLabelText("Diff of instructions");
    expect(within(lines).getByText("+b plus unlock")).toHaveClass("new");
    expect(within(lines).getByText("-b")).toHaveClass("old");
  });

  it("marks a removed line that starts with two dashes as removed", () => {
    render(
      <ChangeDiff
        diff={{
          action: "file.write",
          target: { kind: "file", id: "d".repeat(32), path: "a.md" },
          changes: [
            {
              path: "content",
              old: "-- note\n",
              new: "++ note\n",
              unified: [
                "--- old",
                "+++ new",
                "@@ -1 +1 @@",
                "--- note",
                "+++ note",
              ],
            },
          ],
        }}
      />,
    );
    const lines = screen.getByLabelText("Diff of content");
    expect(within(lines).getByText("--- note")).toHaveClass("old");
    expect(within(lines).getByText("+++ note")).toHaveClass("new");
    expect(within(lines).getByText("--- old")).not.toHaveClass("old");
  });
});
