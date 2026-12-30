import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { LoginSession } from "../../api/session";
import { fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settingsBody } from "../../test/settings";

const ok = (body: unknown) => ({ status: 200, body });

const PERSON = { id: "a", name: "Person A" };
const HERE: LoginSession = {
  id: "s1",
  person: PERSON,
  device: "Firefox on Linux",
  created_at: "2026-12-01T10:00:00+00:00",
  used_at: "2026-12-30T10:00:00+00:00",
  current: true,
};
const PHONE: LoginSession = {
  ...HERE,
  id: "s2",
  person: { id: "b", name: "Person B" },
  device: "Chrome on Android",
  current: false,
};
const OLD: LoginSession = { ...HERE, id: "s3", device: null, current: false };

function accountApi(login: boolean) {
  let sessions = [HERE, PHONE, OLD];
  return fakeApi((call) => {
    const path = `${call.method} ${call.path}`;
    if (path === "GET /api/settings") return ok(settingsBody({}));
    if (path === "GET /api/session")
      return ok({ login, person: login ? PERSON : null });
    if (path === "GET /api/sessions") return ok({ sessions });
    if (path === "DELETE /api/sessions/s2") {
      sessions = sessions.filter((s) => s.id !== "s2");
      return ok({});
    }
    return undefined;
  });
}

describe("Settings > Account (TASK-293.14)", () => {
  it("shows each session and ends one of another device", async () => {
    const api = accountApi(true);
    renderApp("/settings/general/account");
    const list = await screen.findByRole("list", { name: "Sessions" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Firefox on LinuxThis browserPerson A");
    // "Sign out" ends the session of this browser.
    expect(within(rows[0] as HTMLElement).queryByRole("button")).toBeNull();
    expect(rows[2]).toHaveTextContent("Unknown device");

    await userEvent.click(
      within(list).getByRole("button", {
        name: "End session: Chrome on Android, Person B",
      }),
    );
    await waitFor(() => {
      expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    });
    expect(
      screen.getByText("You ended the session of Person B: Chrome on Android."),
    ).toHaveFocus();
    expect(
      api.calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ).toEqual(["/api/sessions/s2"]);
  });

  it("shows no sessions with the login off", async () => {
    const api = accountApi(false);
    renderApp("/settings/general/account");
    await screen.findByText("The login is off.");
    expect(screen.queryByRole("list", { name: "Sessions" })).toBeNull();
    expect(api.calls.some((c) => c.path === "/api/sessions")).toBe(false);
  });
});
