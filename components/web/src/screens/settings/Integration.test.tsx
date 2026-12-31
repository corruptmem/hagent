import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settingsBody } from "../../test/settings";

// The state of the integration, and a new link secret (TASK-293.15).

const SECRET = "synthetic-secret-0123456789abcdefghijklmnop";
const PATH = "/api/integration/secret";

/** The app with one link. A new secret closes it. */
function linkApi(refuse = false) {
  let connections = 1;
  return fakeApi((call) => {
    if (call.method === "GET" && call.path === "/api/settings")
      return { status: 200, body: settingsBody({}) };
    if (call.path === "/api/integration/state")
      return { status: 200, body: { connections, config_files: "off" } };
    if (call.method === "POST" && call.path === PATH) {
      if (refuse)
        return {
          status: 500,
          body: {
            error: { code: "secret_not_saved", message: "The old one stays" },
          },
        };
      connections = 0;
      return { status: 200, body: { secret: SECRET, connections } };
    }
    return undefined;
  });
}

const posts = (api: ReturnType<typeof linkApi>) =>
  api.calls.filter((c) => c.method === "POST" && c.path === PATH).length;

async function openDialog() {
  renderApp("/settings/general/system");
  const card = await screen.findByRole("region", {
    name: "Home Assistant integration",
  });
  expect(await within(card).findByText("Connected")).toBeVisible();
  await userEvent.click(
    within(card).getByRole("button", { name: "New secret…" }),
  );
  return { card, dialog: screen.getByRole("dialog", { name: "New secret" }) };
}

describe("the true report times", () => {
  it("turns them on and says why the agents do not get them", async () => {
    let on: boolean | null = null;
    const api = fakeApi((call) => {
      if (call.path === "/api/integration/state")
        return {
          status: 200,
          body: {
            connections: 1,
            config_files: "off",
            last_reported: on ? "old_integration" : "off",
          },
        };
      if (call.path !== "/api/settings") return undefined;
      if (call.method === "PATCH")
        on = (call.body as { true_last_reported: boolean | null })
          .true_last_reported;
      return {
        status: 200,
        body: settingsBody({
          settings: { true_last_reported: on },
          defaults: { true_last_reported: false },
        }),
      };
    });
    renderApp("/settings/general/system");
    const field = within(
      await screen.findByRole("form", { name: "True report times" }),
    );
    expect(field.getByRole("checkbox")).not.toBeChecked();
    expect(
      screen.queryByText(/integration in Home Assistant is too old/),
    ).toBeNull();
    await userEvent.click(field.getByRole("checkbox"));
    await userEvent.click(field.getByRole("button", { name: /^Save/ }));
    expect(
      await screen.findByText(/integration in Home Assistant is too old/),
    ).toBeVisible();
    expect(field.getByRole("checkbox")).toBeChecked();
    expect(
      api.calls.filter((c) => c.method === "PATCH").map((c) => c.body),
    ).toEqual([{ true_last_reported: true }]);
  });
});

describe("a new link secret", () => {
  it("asks first, shows the secret one time and copies it", async () => {
    // This also gives the test a clipboard.
    userEvent.setup();
    const api = linkApi();
    const { card, dialog } = await openDialog();
    expect(dialog).toHaveTextContent(/Home Assistant asks for the new secret/);
    expect(posts(api)).toBe(0);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Make a new secret" }),
    );
    const value = await screen.findByText(SECRET);
    expect(posts(api)).toBe(1);
    // Escape would lose the value.
    await userEvent.keyboard("{Escape}");
    expect(value).toBeVisible();
    const write = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockResolvedValue(undefined);
    await userEvent.click(
      screen.getByRole("button", { name: "Copy: Link secret" }),
    );
    expect(write).toHaveBeenCalledWith(SECRET);
    expect(await screen.findByText("Copied.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByText(SECRET)).toBeNull();
    expect(await within(card).findByText("Not connected")).toBeVisible();
    // The page asks again before it makes another one.
    await userEvent.click(
      within(card).getByRole("button", { name: "New secret…" }),
    );
    expect(screen.queryByText(SECRET)).toBeNull();
    expect(posts(api)).toBe(1);
  });

  it("changes nothing on Cancel", async () => {
    const api = linkApi();
    const { dialog } = await openDialog();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts(api)).toBe(0);
  });

  it("shows why the app made no secret", async () => {
    linkApi(true);
    const { dialog } = await openDialog();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Make a new secret" }),
    );
    await waitFor(() => {
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        /The old one stays/,
      );
    });
    expect(
      within(dialog).getByRole("button", { name: "Make a new secret" }),
    ).toBeEnabled();
  });
});
