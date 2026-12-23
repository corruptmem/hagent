/**
 * TASK-231.3: the creation screen of an agent.
 *
 * The screen has a link back to the agents and a Cancel button. Its form is
 * the one of the harness (see `newMachineAgent.test.tsx`).
 */
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { NEW_AGENT_TEXT } from "../help";
import { fakeApi } from "../test/fakeApi";
import { renderApp } from "../test/render";

async function form(container: HTMLElement): Promise<HTMLElement> {
  return waitFor(() => {
    const el = container.querySelector<HTMLElement>("form.new-agent");
    if (!el) throw new Error("no form");
    return el;
  });
}

describe("the creation screen (TASK-231.3)", () => {
  it("goes back to the agents with Cancel", async () => {
    fakeApi();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    expect(
      within(el).getByRole("link", { name: NEW_AGENT_TEXT.cancel }),
    ).toHaveAttribute("href", "/agents");
    expect(
      screen.getByRole("link", { name: NEW_AGENT_TEXT.back }),
    ).toHaveAttribute("href", "/agents");
  });
});
