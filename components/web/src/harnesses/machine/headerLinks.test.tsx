/** The links of the agent in the header, and the long menu of the message box
 * (TASK-297.5). */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HeaderLink } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { linkTarget } from "./headerLinkTarget";

Element.prototype.scrollIntoView = () => undefined;

const BASE = `/api/agents/${AGENT_ID}`;

function link(more: Partial<HeaderLink> = {}): HeaderLink {
  return {
    key: "site",
    label: "Weather",
    icon: "map",
    port: null,
    path: null,
    url: "https://example.com/today",
    host: "example.com",
    state: "active",
    ...more,
  };
}

const PAGE = link({
  key: "graph",
  label: "Graph",
  port: "graph",
  path: "/",
  url: "http://localhost:8600/graph/",
  host: null,
});
const GONE = link({
  key: "gone",
  label: "Old page",
  port: "old",
  path: null,
  url: null,
  host: null,
  state: "off",
});

function app(links: HeaderLink[], options: unknown[] = [], status = 202) {
  const agent = makeAgent();
  const found: Record<string, unknown> = {
    [BASE]: {
      ...agent,
      definition: { ...agent.definition, kind: "machine" },
    },
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [],
    },
    [`${BASE}/machine/options`]: { options, version: 1 },
    [`${BASE}/machine/header-links`]: { links },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
  };
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "POST")
      return status === 202
        ? {
            status,
            body: { invocation_id: "i1", item_id: "i2", options: {} },
          }
        : {
            status,
            body: {
              error: { code: "invalid_options", message: "Choose another one" },
            },
          };
    return path in found ? { status: 200, body: found[path] } : undefined;
  });
}

function windowOf(...queries: string[]) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: queries.includes(query),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
    onchange: null,
  }));
}
const WIDE = ["(min-width: 1000px)", "(min-width: 1100px)"];
const PHONE = ["(max-width: 720px)"];

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("the target of a link", () => {
  it.each([
    "javascript:alert(1)",
    "data:text/html,x",
    "http://example.com/",
    "https://user@example.com/",
    "https://user:pass@example.com/",
    "/settings",
    "",
  ])("does not open %s", (url) => {
    expect(linkTarget(link({ url }))).toBeNull();
  });

  it("does not open a port with another address", () => {
    expect(linkTarget({ ...PAGE, url: "javascript:alert(1)" })).toBeNull();
    expect(linkTarget(GONE)).toBeNull();
    expect(linkTarget({ ...PAGE, state: "off" })).toBeNull();
  });

  it("shows the host of the address itself", () => {
    // Not the field `host`, and not a part of the path.
    expect(
      linkTarget(link({ url: "https://evil.example/@example.com" }))?.host,
    ).toBe("evil.example");
    expect(linkTarget(PAGE)).toEqual({ href: PAGE.url, host: null });
  });
});

describe("the links of the agent in the header", () => {
  it("shows nothing for an agent with no link", async () => {
    app([]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByRole("textbox", { name: "Message" });
    expect(screen.queryByText("By the agent")).toBeNull();
    expect(screen.queryByRole("button", { name: /Links of/ })).toBeNull();
  });

  it("opens an outside page after a step that shows its host", async () => {
    windowOf(...WIDE);
    app([PAGE, link({ label: "<b>Hi</b>" }), GONE]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const group = await screen.findByRole("group", {
      name: "Links of this agent",
    });
    expect(group).toHaveTextContent("By the agent");
    const page = within(group).getByRole("link", { name: "Graph" });
    expect(page).toHaveAttribute("href", PAGE.url);
    expect(page).toHaveAttribute("target", "_blank");
    expect(page).toHaveAttribute("rel", "noopener noreferrer");
    // The label is text, and the outside address is no link yet.
    expect(within(group).getAllByRole("link")).toHaveLength(1);
    expect(group.querySelector("b")).toBeNull();
    await userEvent.click(
      within(group).getByRole("button", { name: "<b>Hi</b>" }),
    );
    const row = screen.getByRole("menuitem");
    expect(row).toHaveTextContent("Opens example.com");
    expect(row).toHaveAttribute("href", "https://example.com/today");
    expect(row).toHaveAttribute("target", "_blank");
    expect(row).toHaveAttribute("rel", "noopener noreferrer");
    expect(row).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menuitem")).toBeNull();
    // The page is gone: it says so and opens nothing.
    await userEvent.click(
      within(group).getByRole("button", { name: "Old page" }),
    );
    const off = screen.getByRole("menuitem");
    expect(off).toHaveAttribute("aria-disabled", "true");
    expect(off).not.toHaveAttribute("href");
    expect(off).toHaveTextContent("does not serve this page now");
  });

  it("has all links in a menu on a phone", async () => {
    windowOf(...PHONE);
    app([PAGE, link(), GONE]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const button = await screen.findByRole("button", {
      name: "Links of this agent: 3",
    });
    expect(screen.queryByRole("group", { name: /Links of/ })).toBeNull();
    await userEvent.click(button);
    const menu = screen.getByRole("menu", { name: "Links of this agent" });
    expect(menu).toHaveTextContent("The agent made these links.");
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((i) => i.textContent),
    ).toEqual([
      "GraphA page of the agent",
      "WeatherOpens example.com",
      "Old pageOff: the agent does not serve this page now",
    ]);
    await userEvent.keyboard("{ArrowDown}");
    expect(within(menu).getAllByRole("menuitem")[1]).toHaveFocus();
  });

  it("names the cause of an outside link that is off", async () => {
    windowOf(...PHONE);
    app([link({ url: "https://example.com:99999/" })]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: /Links of this agent/ }),
    );
    expect(screen.getByRole("menuitem")).toHaveTextContent(
      "Off: this address is not valid",
    );
  });

  it("uses the menu for many links in a wide window", async () => {
    windowOf(...WIDE);
    app(["a", "b", "c", "d"].map((key) => link({ key, label: key })));
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("button", { name: "Links of this agent: 4" }),
    ).toBeVisible();
  });
});

const MODELS = {
  key: "agentd_model",
  type: "choice",
  label: "Model",
  default: "default",
  choices: [
    { value: "default", label: "gpt-6-luna", hint: "Default" },
    ...Array.from({ length: 30 }, (_, n) => ({
      value: `openrouter/vendor/model-${String(n)}`,
      label: `model-${String(n)}`,
      hint: "$1 in, $2 out per 1M tokens",
    })),
  ],
};

describe("a long list of choices", () => {
  it("has a search", async () => {
    const { calls } = app([], [MODELS]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Model: gpt-6-luna" }),
    );
    const search = screen.getByRole("searchbox", { name: "Search Model" });
    expect(search).toHaveFocus();
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(31);
    await userEvent.type(search, "VENDOR 17");
    expect(
      screen.getAllByRole("menuitemradio").map((i) => i.textContent),
    ).toEqual(["model-17$1 in, $2 out per 1M tokens"]);
    await userEvent.clear(search);
    await userEvent.type(search, "zzz{Enter}");
    expect(screen.getByText("Nothing found.")).toBeVisible();
    await userEvent.clear(search);
    await userEvent.type(search, "model-29{Enter}");
    expect(screen.queryByRole("searchbox")).toBeNull();
    const button = screen.getByRole("button", { name: "Model: model-29" });
    expect(button).toHaveFocus();
    await userEvent.type(
      screen.getByRole("textbox", { name: "Message" }),
      "Go{Enter}",
    );
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/chat/messages`)?.body,
      ).toMatchObject({
        options: { agentd_model: "openrouter/vendor/model-29" },
      });
    });
  });

  it("does not open the keyboard of a phone, and stays when it opens", async () => {
    windowOf(...PHONE);
    app([], [MODELS]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Model: gpt-6-luna" }),
    );
    expect(screen.getAllByRole("menuitemradio")[0]).toHaveFocus();
    const search = screen.getByRole("searchbox");
    await userEvent.click(search);
    window.dispatchEvent(new Event("resize"));
    expect(screen.getByRole("searchbox")).toHaveFocus();
  });

  it("reads the options again when the app refuses a value", async () => {
    const { calls } = app([], [MODELS], 400);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByRole("button", { name: "Model: gpt-6-luna" });
    const reads = () =>
      calls.filter((c) => c.path === `${BASE}/machine/options`).length;
    const before = reads();
    await userEvent.type(
      screen.getByRole("textbox", { name: "Message" }),
      "Go{Enter}",
    );
    expect(await screen.findByText(/Choose another one/)).toBeVisible();
    await waitFor(() => {
      expect(reads()).toBeGreaterThan(before);
    });
  });
});
