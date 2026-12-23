/**
 * TASK-210.3: the machine harness in the UI.
 *
 * On an install that cannot run machines, the New agent button shows the
 * harness disabled with the reason of the check. On an install with Incus,
 * the harness is the default and has its own creation screen.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { HarnessList } from "../../api/types";
import { HARNESSES, fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const REASON = "The machine runtime does not answer.";

/** The descriptors of an install that cannot run machines. */
function unavailable(): HarnessList {
  return {
    ...HARNESSES,
    harnesses: HARNESSES.harnesses.map((h) => ({
      ...h,
      available: false,
      unavailable_reason: REASON,
    })),
  };
}

describe("the machine harness (TASK-210.3)", () => {
  it("shows disabled with the reason of the check", async () => {
    const list = unavailable();
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/harnesses"
        ? { status: 200, body: list }
        : undefined,
    );
    renderApp("/agents");
    expect(await screen.findByText("Create agent")).toBeDisabled();
    await userEvent.click(
      await screen.findByRole("button", { name: "Agent kinds" }),
    );
    const menu = screen.getByRole("menu", { name: "Agent kinds" });
    const off = within(menu).getByRole("menuitem", {
      name: /New machine agent/,
    });
    expect(off).toHaveAttribute("aria-disabled", "true");
    expect(off).toHaveTextContent(REASON);
  });

  it("is the default with its own creation screen when available", async () => {
    fakeApi();
    renderApp("/agents");
    const main = await screen.findByRole("link", { name: "Create agent" });
    await waitFor(() => {
      expect(main).toHaveAttribute("href", "/agents/new/machine");
    });
    await userEvent.click(main);
    expect(
      await screen.findByRole("heading", { name: "New machine agent" }),
    ).toBeInTheDocument();
    // The screen is its own chunk: wait for it.
    await waitFor(() => {
      expect(
        document.querySelector('[data-path="operator_instructions"]'),
      ).not.toBeNull();
    });
  });
});
