import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { NOTES } from "../help";
import { fakeApi } from "../test/fakeApi";
import { renderApp } from "../test/render";

describe("refresh button", () => {
  it("loads the data of the current view again without a page reload", async () => {
    const api = fakeApi();
    renderApp("/agents");
    await screen.findByRole("link", { name: "Test agent" });
    const count = () =>
      api.calls.filter((c) => c.method === "GET" && c.path === "/api/agents")
        .length;
    const before = count();
    const button = await screen.findByRole("button", { name: "Refresh" });
    expect(button).toHaveAccessibleDescription(NOTES.refresh);
    await userEvent.click(button);
    await waitFor(() => {
      expect(count()).toBeGreaterThan(before);
    });
    expect(
      screen.getByRole("link", { name: "Test agent" }),
    ).toBeInTheDocument();
  });
});
