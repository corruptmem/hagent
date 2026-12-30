/**
 * TASK-293.22: the number of unread chats in the tab title and on the icon of
 * the installed app. It comes from the queries of the list of chats.
 */
import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChatSummary } from "../api/chats";
import { chatsKey } from "../api/chats";
import { fakeApi } from "../test/fakeApi";
import { renderApp } from "../test/render";

const chat = (agent: number, unread: number): ChatSummary => ({
  agent_id: String(agent).repeat(32),
  unread,
  newest: null,
});

const room = (id: number, unread: number) => ({
  id: String(id),
  name: `Room ${String(id)}`,
  unread,
  newest: null,
  members: [],
  created_at: "2026-11-01T10:00:00+00:00",
});

function app(chats: ChatSummary[], rooms: ReturnType<typeof room>[] = []) {
  return fakeApi((call) => {
    if (call.path === "/api/chats") return { status: 200, body: { chats } };
    if (call.path === "/api/rooms")
      return { status: 200, body: { items: rooms } };
    return undefined;
  });
}

/** A screen with no list of chats. */
const open = () => renderApp("/settings/general/appearance");

/** A browser that can show a number on the icon of an installed app. */
function badges(result: () => Promise<void> = () => Promise.resolve()) {
  const set = vi.fn(result);
  const clear = vi.fn(result);
  Object.defineProperty(navigator, "setAppBadge", {
    configurable: true,
    value: set,
  });
  Object.defineProperty(navigator, "clearAppBadge", {
    configurable: true,
    value: clear,
  });
  return { set, clear };
}

afterEach(() => {
  Reflect.deleteProperty(navigator, "setAppBadge");
  Reflect.deleteProperty(navigator, "clearAppBadge");
  document.title = "hagent";
});

describe("the unread chats outside the page", () => {
  it("counts the unread chats and rooms in the title and the icon", async () => {
    const { set } = badges();
    const { calls } = app(
      [chat(1, 5), chat(2, 0), chat(3, 1)],
      [room(1, 2), room(2, 0)],
    );

    open();

    await waitFor(() => {
      expect(document.title).toBe("(3) hagent");
    });
    expect(set).toHaveBeenLastCalledWith(3);
    // The queries of the list: one request each.
    expect(calls.filter((c) => c.path === "/api/chats")).toHaveLength(1);
    expect(calls.filter((c) => c.path === "/api/rooms")).toHaveLength(1);
  });

  it("removes the count when each chat is read", async () => {
    const { set, clear } = badges();
    app([chat(1, 5)]);
    const { queryClient } = open();
    await waitFor(() => {
      expect(document.title).toBe("(1) hagent");
    });
    expect(clear).not.toHaveBeenCalled();

    queryClient.setQueryData(chatsKey, [chat(1, 0)]);

    await waitFor(() => {
      expect(document.title).toBe("hagent");
    });
    expect(clear).toHaveBeenCalled();
    expect(set).toHaveBeenCalledTimes(1);
  });

  it("shows the title in a browser with no number on the icon", async () => {
    app([chat(1, 2)]);

    open();

    await waitFor(() => {
      expect(document.title).toBe("(1) hagent");
    });
    expect("setAppBadge" in navigator).toBe(false);
  });

  it("goes on when the browser refuses the number on the icon", async () => {
    const { set } = badges(() => Promise.reject(new Error("not allowed")));
    app([chat(1, 2)]);

    open();

    await waitFor(() => {
      expect(set).toHaveBeenCalled();
    });
    expect(document.title).toBe("(1) hagent");
    expect(
      await screen.findByRole("heading", { name: "Settings" }),
    ).toBeVisible();
  });
});
