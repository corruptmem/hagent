/**
 * TASK-210.3: the machine harness in the UI.
 *
 * The fixture is an HA app install: the machine harness is unavailable,
 * so the New agent button falls back to code and the menu shows the
 * machine harness disabled with the reason of the check. On an install
 * with Incus, the machine harness is the default and has its own
 * creation screen.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { HarnessList } from "../../api/types";
import { HARNESSES, fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

function available(): HarnessList {
  return {
    default_kind: "machine",
    harnesses: HARNESSES.harnesses.map((h) =>
      h.kind === "machine"
        ? { ...h, available: true, unavailable_reason: null }
        : h,
    ),
  };
}

describe("the machine harness (TASK-210.3)", () => {
  it("shows disabled with the reason of the check", async () => {
    fakeApi();
    renderApp("/agents");
    const main = await screen.findByRole("link", { name: "New agent" });
    await waitFor(() => {
      expect(main).toHaveAttribute("href", "/agents/new/code");
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Other agent kinds" }),
    );
    const menu = screen.getByRole("menu", { name: "Other agent kinds" });
    const off = within(menu).getByRole("menuitem", {
      name: /New Machine agent/,
    });
    expect(off).toHaveAttribute("aria-disabled", "true");
    expect(off).toHaveTextContent(/app_install/);
  });

  it("is the default with its own creation screen when available", async () => {
    const list = available();
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/harnesses"
        ? { status: 200, body: list }
        : undefined,
    );
    renderApp("/agents");
    const main = await screen.findByRole("link", { name: "New agent" });
    await waitFor(() => {
      expect(main).toHaveAttribute("href", "/agents/new/machine");
    });
    await userEvent.click(main);
    expect(
      await screen.findByRole("heading", { name: "New Machine agent" }),
    ).toBeInTheDocument();
    // The screen is its own chunk: wait for it.
    await waitFor(() => {
      expect(
        document.querySelector('[data-path="operator_instructions"]'),
      ).not.toBeNull();
    });
  });
});
