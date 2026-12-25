/** TASK-267.4: the notices on this device, and the message that a tap opens. */
import { webcrypto } from "node:crypto";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  MachineChatPage,
  MachineMessageEntry,
  MessagePerson,
  NoticeReceiver,
} from "./api/machineChat";
import type { PushDevice } from "./api/push";
import { signOut, type SessionState } from "./api/session";
import { noticeText } from "./harnesses/machine/noticeText";
import { navigation } from "./login";
import { openNotices } from "./push";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "./test/fakeApi";
import { renderApp } from "./test/render";
import { settingsBody } from "./test/settings";

const KEY = "BAEC";
const KEY_BYTES = new Uint8Array([4, 1, 2]).buffer;
const ENDPOINT = "https://push.test/1";

async function sha256(text: string) {
  const hash = await webcrypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(text),
  );
  return Buffer.from(hash).toString("hex");
}

/** A browser with Web Push. `calls` has the calls in their order. */
function fakeBrowser(
  options: {
    subscribed?: ArrayBuffer;
    permission?: NotificationPermission;
    refuses?: boolean;
  } = {},
) {
  const calls: string[] = [];
  const make = (key: ArrayBuffer) => ({
    endpoint: ENDPOINT,
    options: { applicationServerKey: key },
    toJSON: () => ({ endpoint: ENDPOINT, keys: { p256dh: "p", auth: "a" } }),
    unsubscribe: () => {
      calls.push("unsubscribe");
      now = null;
      return Promise.resolve(true);
    },
  });
  let now = options.subscribed ? make(options.subscribed) : null;
  const registration = {
    pushManager: {
      getSubscription: () => Promise.resolve(now),
      subscribe: vi.fn<PushManager["subscribe"]>(() => {
        calls.push("subscribe");
        if (options.refuses)
          return Promise.reject(new DOMException("no", "NotAllowedError"));
        now = make(KEY_BYTES);
        return Promise.resolve(now as unknown as PushSubscription);
      }),
    },
  };
  vi.stubGlobal("PushManager", vi.fn());
  vi.stubGlobal("Notification", {
    permission: options.permission ?? "default",
  });
  Object.defineProperty(window.navigator, "serviceWorker", {
    configurable: true,
    value: {
      getRegistration: () => Promise.resolve(registration),
      ready: Promise.resolve(registration),
    },
  });
  return { calls, registration };
}

beforeEach(() => {
  // jsdom has no `crypto.subtle`. A browser has it on each HTTPS page.
  vi.stubGlobal("crypto", webcrypto);
});

afterEach(() => {
  Reflect.deleteProperty(window.navigator, "serviceWorker");
  vi.restoreAllMocks();
});

function device(change: Partial<PushDevice> = {}): PushDevice {
  return {
    id: "d1",
    name: "Chrome on Android",
    created_at: "2026-12-25T10:00:00+00:00",
    this_browser: true,
    endpoint_sha256: null,
    ...change,
  };
}

/** The API with the devices of the person. */
async function pushApi(devices: PushDevice[], result = "sent") {
  const hash = await sha256(ENDPOINT);
  const state = { devices };
  const answer = () => ({
    status: 200,
    body: { available: true, public_key: KEY, devices: state.devices },
  });
  const { calls } = fakeApi((call: Call) => {
    if (call.path === "/api/settings")
      return { status: 200, body: settingsBody({}) };
    if (call.path === "/api/push/device") {
      state.devices = [...state.devices, device({ endpoint_sha256: hash })];
      return answer();
    }
    if (call.path.endsWith("/test")) return { status: 200, body: { result } };
    if (call.method === "DELETE") {
      state.devices = state.devices.filter((d) => !call.path.endsWith(d.id));
      return answer();
    }
    return call.path === "/api/push" ? answer() : undefined;
  });
  return { calls, hash };
}

async function card() {
  renderApp("/settings/general/notifications");
  return within(await screen.findByRole("region", { name: "This device" }));
}

describe("the notices on this device", () => {
  it("asks only after a tap, then tests and turns off", async () => {
    const browser = fakeBrowser();
    const { calls } = await pushApi([]);
    const view = await card();
    const turnOn = await view.findByRole("button", { name: "Turn on" });
    expect(browser.calls).toEqual([]);
    await userEvent.click(turnOn);
    await view.findByText("Notices are on");
    expect(browser.registration.pushManager.subscribe).toHaveBeenCalledWith({
      userVisibleOnly: true,
      applicationServerKey: KEY,
    });
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      endpoint: ENDPOINT,
      keys: { p256dh: "p", auth: "a" },
    });
    await userEvent.click(view.getByRole("button", { name: "Send a test" }));
    await view.findByText("The test notice is on its way.");
    await userEvent.click(view.getByRole("button", { name: "Turn off" }));
    await view.findByText("Notices are off");
    expect(browser.calls).toEqual(["subscribe", "unsubscribe"]);
  });

  it("shows the other devices and turns one off", async () => {
    fakeBrowser({ subscribed: KEY_BYTES });
    const { hash } = await pushApi([]);
    const { calls } = await pushApi([
      device({ endpoint_sha256: hash }),
      device({ id: "d2", name: "Firefox on Linux", this_browser: false }),
    ]);
    const view = await card();
    await view.findByText("Notices are on");
    expect(view.queryByText("Chrome on Android")).toBeNull();
    await userEvent.click(
      view.getByRole("button", { name: "Turn off Firefox on Linux" }),
    );
    await waitFor(() => {
      expect(view.queryByText("Firefox on Linux")).toBeNull();
    });
    expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
    expect(view.getByText("Notices are on")).toBeVisible();
  });

  it("removes the subscription of an old key before the tap", async () => {
    // After a restore, the app has a new key.
    const browser = fakeBrowser({ subscribed: new Uint8Array([9]).buffer });
    await pushApi([]);
    const view = await card();
    const turnOn = await view.findByRole("button", { name: "Turn on" });
    expect(browser.calls).toEqual(["unsubscribe"]);
    await userEvent.click(turnOn);
    await view.findByText("Notices are on");
  });

  it("is off when the app does not have the subscription", async () => {
    // A new login: the end of the old session ended the device.
    fakeBrowser({ subscribed: KEY_BYTES });
    await pushApi([]);
    await (await card()).findByRole("button", { name: "Turn on" });
  });

  it("says when the person refuses the permission", async () => {
    fakeBrowser({ refuses: true });
    const { calls } = await pushApi([]);
    const view = await card();
    await userEvent.click(await view.findByRole("button", { name: "Turn on" }));
    await view.findByText(/^The browser blocks the notices/);
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("says why a device cannot get notices", async () => {
    fakeBrowser({ permission: "denied" });
    await pushApi([]);
    await (await card()).findByText(/^The browser blocks the notices/);
  });

  it("tells an iPhone to install the app first", async () => {
    vi.spyOn(window.navigator, "userAgent", "get").mockReturnValue(
      "Mozilla/5.0 (iPhone; CPU iPhone OS 19_1 like Mac OS X)",
    );
    await pushApi([]);
    await (await card()).findByText(/^Add hagent to the Home Screen first/);
  });

  it("says that a browser has no Web Push", async () => {
    await pushApi([]);
    await (await card()).findByText("This browser cannot show notices.");
  });

  it("needs the login", async () => {
    fakeApi((call) =>
      call.path === "/api/settings"
        ? { status: 200, body: settingsBody({}) }
        : undefined,
    );
    await (await card()).findByText(/need the login with Home Assistant/);
  });

  it("ends the subscription at the sign-out", async () => {
    const browser = fakeBrowser({ subscribed: KEY_BYTES });
    vi.spyOn(navigation, "open").mockImplementation(() => undefined);
    fakeApi(() => ({ status: 200, body: {} }));
    await signOut();
    expect(browser.calls).toEqual(["unsubscribe"]);
  });
});

const TURN = {
  trace_id: null,
  item_id: "inbox-1",
  cause: "schedule",
  cause_text: "Schedule",
  started_at: null,
  ended_at: null,
  cost_usd: null,
  model_calls: null,
};
const ID = "c".repeat(32);

function message(change: Partial<MachineMessageEntry>): MachineMessageEntry {
  return {
    type: "message",
    cursor: "c1",
    id: `post-${ID}`,
    role: "agent",
    kind: "text",
    text: "Water under the sink.",
    title: "Leak",
    state: "final",
    created_at: "2026-12-25T10:03:00+00:00",
    turn: TURN,
    ...change,
  };
}

const ANN: NoticeReceiver = {
  kind: "person",
  id: "a",
  name: "Ann",
  via: ["push"],
  ok: true,
};

function chatApi(
  pages: (call: number) => MachineMessageEntry[],
  session: SessionState = { login: false, person: null },
) {
  const agent = makeAgent();
  let reads = 0;
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path.endsWith("/machine/chat")) {
      const body: MachineChatPage = {
        agent_id: AGENT_ID,
        next_cursor: null,
        entries: pages(reads++),
      };
      return { status: 200, body };
    }
    if (path === "/api/session") return { status: 200, body: session };
    return undefined;
  });
}

describe("a tap on a notice", () => {
  it("shows the message, and takes it out of the address", async () => {
    const shown = vi.fn();
    Element.prototype.scrollIntoView = shown;
    // The first read is older than the notice.
    chatApi((read) =>
      read === 0 ? [message({ id: `post-${"b".repeat(32)}` })] : [message({})],
    );
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Water under the sink.");
    const open = () =>
      router.navigate({
        to: "/agents/$agentId/chat",
        params: { agentId: AGENT_ID },
        search: { message: `post-${ID}` },
      });
    await open();
    await waitFor(() => {
      expect(document.activeElement).toHaveAttribute(
        "data-message",
        `post-${ID}`,
      );
    });
    expect(shown).toHaveBeenCalledTimes(1);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    // A second tap on a notice of the same message works too.
    await open();
    await waitFor(() => {
      expect(shown).toHaveBeenCalledTimes(2);
    });
  });

  it("shows the message when the tap starts the app", async () => {
    // On a phone, no page is open: the app starts with this address.
    Element.prototype.scrollIntoView = vi.fn();
    chatApi(() => [message({})]);
    const answer = window.fetch.bind(window);
    vi.stubGlobal(
      "fetch",
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = input instanceof Request ? input.url : String(input);
        if (url.includes("/machine/chat"))
          await new Promise((resolve) => setTimeout(resolve, 150));
        return answer(input, init);
      },
    );
    let older = false;
    const watch = new MutationObserver(() => {
      older ||= document.body.textContent.includes(
        "older than the loaded chat",
      );
    });
    watch.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    const { router } = renderApp(`/agents/${AGENT_ID}/chat?message=post-${ID}`);
    await waitFor(() => {
      expect(document.activeElement).toHaveAttribute(
        "data-message",
        `post-${ID}`,
      );
    });
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    watch.disconnect();
    expect(older).toBe(false);
  });

  it("opens from the address, and says when the message is not there", async () => {
    Element.prototype.scrollIntoView = vi.fn();
    chatApi(() => [message({})]);
    const gone = `post-${"d".repeat(32)}`;
    renderApp(`/agents/${AGENT_ID}/chat?message=${gone}`);
    await screen.findByText("The message is older than the loaded chat.");
  });

  it("answers the worker and takes only IDs", () => {
    let listen: (event: unknown) => void = () => undefined;
    const nav = {
      serviceWorker: {
        addEventListener: (_name: string, fn: typeof listen) => {
          listen = fn;
        },
      },
    } as unknown as Navigator;
    const open = vi.fn();
    openNotices(open, nav);
    const port = { postMessage: vi.fn() };
    listen({ data: { type: "other" }, ports: [port] });
    expect(port.postMessage).not.toHaveBeenCalled();
    const type = "hagent-open";
    listen({ data: { type, agent: AGENT_ID, message: ID }, ports: [port] });
    listen({ data: { type, agent: "../x", message: 7 }, ports: [port] });
    expect(port.postMessage).toHaveBeenCalledTimes(2);
    expect(open.mock.calls).toEqual([
      [AGENT_ID, ID],
      [null, null],
    ]);
  });
});

describe("the line about the notice", () => {
  it("names who got it and who did not", () => {
    const carl = { ...ANN, name: "Carl", ok: false };
    expect(noticeText("sent", [ANN, carl])).toEqual({
      text: "Notice sent to Ann. No notice reached Carl",
      problem: true,
    });
    expect(noticeText("downgraded", [ANN])).toEqual({
      text: "Normal notice sent to Ann",
      problem: false,
    });
    expect(noticeText("sent", [])?.problem).toBe(true);
    expect(noticeText("sent", null)?.text).toBe("Sending the notice…");
    expect(noticeText("limited", null)?.problem).toBe(true);
    expect(noticeText("no_target", null)?.text).toMatch(/^No notice/);
    // No record: the chat does not say that it went out.
    expect(noticeText("sent", "unknown")).toBeNull();
    expect(noticeText("none", null)).toBeNull();
    expect(noticeText(undefined, undefined)).toBeNull();
  });

  it("shows in the chat", async () => {
    chatApi(() => [message({ notice: "sent", notice_to: [ANN] })]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Notice sent to Ann")).toBeVisible();
  });

  it("names the people who have notices off", () => {
    const ann = { id: "a", name: "Ann" };
    expect(noticeText("no_target", null, [ann])).toEqual({
      text: "No notice: Ann has notices off",
      problem: true,
    });
    const two = [ann, { id: "b", name: "Bob" }];
    expect(noticeText("no_target", null, two)?.text).toBe(
      "No notice: Ann, Bob have notices off",
    );
  });
});

describe("for whom a message is", () => {
  const session = (id: string | null) => ({
    login: id !== null,
    person: id === null ? null : { id, name: "Ann" },
  });

  async function lineOf(reader: string | null, to: MessagePerson[] | null) {
    chatApi(
      () => [message({ title: "Leak", text: "Water.", to })],
      session(reader),
    );
    const { container } = renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Water.");
    return () => container.querySelector(".machine-for");
  }

  it("marks a message for the reader", async () => {
    const line = await lineOf("a", [
      { id: "b", name: "Bob" },
      { id: "a", name: "Ann" },
    ]);
    await waitFor(() => {
      expect(line()).toHaveTextContent("For you and Bob");
    });
    expect(line()).toHaveClass("mine");
  });

  it("names another person", async () => {
    // Two people can have the same name: only the ID counts.
    const line = await lineOf("a", [{ id: "b", name: "Ann" }]);
    await waitFor(() => {
      expect(line()).toHaveTextContent("For Ann");
    });
    expect(line()).not.toHaveClass("mine");
  });

  it("shows an old name with the login off", async () => {
    const line = await lineOf(null, [{ id: "b", name: "Bob" }]);
    expect(line()).toHaveTextContent("For Bob");
  });

  it("has no line for a message to everyone", async () => {
    expect((await lineOf("a", null))()).toBeNull();
  });
});
