import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { fakeApi } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { formatDate } from "./dateTime";

// The version and the build date in the UI (TASK-285).

const BUILT_AT = "2026-12-29T14:20:00+00:00";
/** The browser shows the time in its own time zone. */
const BUILT = `built ${formatDate(BUILT_AT, "momentYear")}`;
const PERSON = { id: "p1", name: "Person A" };

/** Open a page of an app whose session answer has `build`. */
function open(build: unknown, path = "/settings/general/appearance") {
  const api = fakeApi((call) =>
    call.method === "GET" && call.path === "/api/session"
      ? { status: 200, body: { login: true, person: PERSON, build } }
      : undefined,
  );
  return { api, ...renderApp(path) };
}

const line = () => document.querySelector(".build-line");

async function shownLine() {
  await screen.findByText(/^hagent/);
  return line()?.textContent.replace(/\s+/g, " ");
}

describe("the build line", () => {
  it.each([
    [
      "all data",
      { version: "0.6.0", commit: "1a2b3c4d", built_at: BUILT_AT },
      `hagent 0.6.0 · 1a2b3c4d · ${BUILT}`,
    ],
    [
      "a commit with changes",
      { version: "0.6.0", commit: "1a2b3c4d-dirty", built_at: BUILT_AT },
      `hagent 0.6.0 · 1a2b3c4d-dirty · ${BUILT}`,
    ],
    [
      "no build data",
      { version: "0.6.0", commit: null, built_at: null },
      "hagent 0.6.0 · development build",
    ],
    [
      "no commit",
      { version: "0.6.0", commit: null, built_at: BUILT_AT },
      `hagent 0.6.0 · ${BUILT}`,
    ],
    [
      "a time that is no time",
      { version: "0.6.0", commit: "1a2b3c4d", built_at: "soon" },
      "hagent 0.6.0 · 1a2b3c4d",
    ],
    [
      "nothing",
      { version: null, commit: null, built_at: null },
      "hagent · development build",
    ],
  ])("shows %s", async (_name, build, text) => {
    open(build);
    expect(await shownLine()).toBe(text);
  });

  it("shows nothing for an app that sends no build", async () => {
    const { api } = open(undefined);
    await screen.findByRole("heading", { name: "Settings" });
    await expect
      .poll(() => api.calls.some((call) => call.path === "/api/session"))
      .toBe(true);
    expect(line()).toBeNull();
  });

  it("shows in the popover of the status pill", async () => {
    open(
      { version: "0.6.0", commit: "1a2b3c4d", built_at: BUILT_AT },
      "/health",
    );
    await userEvent.hover(
      await screen.findByRole("link", { name: /System health/ }),
    );
    const popover = await screen.findByRole("group", {
      name: "Responsiveness",
    });
    expect(await within(popover).findByText("1a2b3c4d")).toBeInTheDocument();
  });
});
