import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import { PHONE_QUERY } from "../../components/ui";
import type {
  Item,
  ItemContent,
  ItemVersion,
  Store,
  StoreFolder,
  StoreFolderEntry,
  StoreFolderSort,
} from "../../api/types";
import { AGENT_ID, STORE_ID, fakeApi, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { FakeWebSocket } from "../../test/setup";

/** The value, or a test failure when it is missing. */
function must<T>(value: T | null | undefined): T {
  if (value == null) throw new Error("missing value");
  return value;
}

const SHARED_ID = "d".repeat(32);
const BASE = `/api/knowledge/stores/${SHARED_ID}`;
const NOW = "2026-11-14T12:00:00+00:00";

function makeStore(change: Partial<Store> = {}): Store {
  return {
    id: SHARED_ID,
    name: "heating",
    description: "Facts about the heating.",
    private: false,
    owner_agent_id: null,
    agent_kind: "code",
    copy_of: null,
    size_limit: 1_000_000,
    size: 5120,
    files: 2,
    documents: 1,
    created_at: NOW,
    updated_at: NOW,
    attached: [
      {
        agent_id: AGENT_ID,
        agent_name: "Test agent",
        access: "read_write",
        inject_main: false,
      },
    ],
    ...change,
  };
}

const PRIVATE: Store = makeStore({
  id: STORE_ID,
  name: "test_agent_private",
  private: true,
  owner_agent_id: AGENT_ID,
  description: "",
  attached: [
    {
      agent_id: AGENT_ID,
      agent_name: "Test agent",
      access: "read_write",
      inject_main: true,
    },
  ],
});

const ITEMS: Item[] = [
  {
    path: "MAIN.md",
    kind: "file",
    version: 4,
    size: 20,
    updated_at: NOW,
    updated_by_agent_id: AGENT_ID,
  },
  {
    path: "boiler.pdf",
    kind: "document",
    version: 1,
    size: 4000,
    updated_at: NOW,
    updated_by_agent_id: null,
    media_type: "application/pdf",
    pages: 3,
  },
  {
    path: "notes/living room.md",
    kind: "file",
    version: 2,
    size: 10,
    updated_at: NOW,
    updated_by_agent_id: null,
  },
];

const HISTORY: ItemVersion[] = [
  {
    version: 4,
    kind: "file",
    change: "replace",
    deleted: false,
    author: "agent",
    author_agent_id: AGENT_ID,
    size: 20,
    created_at: NOW,
  },
  {
    version: 3,
    kind: "file",
    change: "put",
    deleted: false,
    author: "user",
    author_agent_id: null,
    size: 12,
    created_at: NOW,
  },
];

function content(item: Item, text: string, extra = {}): ItemContent {
  return { ...item, content: text, ...extra };
}

const ok = (body: unknown, status = 200) => ({ status, body });
const notFound = { status: 404, body: { error: { code: "not_found" } } };

/**
 * The folder route of the fake store (docs/api.md, "List one folder of a
 * store"). It groups, sorts and pages on the "server", as the app does.
 */
function listFolder(items: Item[], url: URL): StoreFolder {
  const rest = url.pathname.slice(`${BASE}/folders`.length);
  const path = rest
    .split("/")
    .slice(1)
    .map((p) => decodeURIComponent(p))
    .join("/");
  const q = url.searchParams;
  const sort = (q.get("sort") ?? "name") as StoreFolderSort;
  const order = (q.get("order") ?? "asc") as "asc" | "desc";
  const offset = Number(q.get("offset") ?? 0);
  const limit = Number(q.get("limit") ?? 200);
  const prefix = path ? `${path.toLowerCase()}/` : "";
  const dirs = new Map<string, StoreFolderEntry>();
  const files: StoreFolderEntry[] = [];
  let below = 0;
  for (const item of items) {
    if (!item.path.toLowerCase().startsWith(prefix)) continue;
    below += 1;
    const tail = item.path.slice(prefix.length);
    const cut = tail.indexOf("/");
    if (cut < 0) {
      files.push({ ...item, name: tail });
      continue;
    }
    const name = tail.slice(0, cut);
    const dir = dirs.get(name.toLowerCase()) ?? {
      name,
      path: item.path.slice(0, prefix.length + cut),
      kind: "dir" as const,
      size: 0,
      version: null,
      updated_at: item.updated_at,
      updated_by_agent_id: null,
      entries: 0,
      total_bytes: 0,
    };
    dir.entries = (dir.entries ?? 0) + 1;
    dir.total_bytes = (dir.total_bytes ?? 0) + item.size;
    dirs.set(name.toLowerCase(), dir);
  }
  const value = (e: StoreFolderEntry): string | number =>
    sort === "size"
      ? (e.total_bytes ?? e.size)
      : sort === "version"
        ? (e.version ?? 0)
        : sort === "kind"
          ? e.kind
          : sort === "updated"
            ? e.updated_at
            : sort === "updated_by"
              ? (e.updated_by_agent_id ?? "")
              : e.name.toLowerCase();
  const compare = (a: StoreFolderEntry, b: StoreFolderEntry) => {
    const x = value(a);
    const y = value(b);
    const cmp =
      x < y
        ? -1
        : x > y
          ? 1
          : a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    return order === "desc" ? -cmp : cmp;
  };
  const all = [...[...dirs.values()].sort(compare), ...files.sort(compare)];
  const page = all.slice(offset, offset + limit);
  const end = offset + page.length;
  return {
    path,
    entries: page,
    count: all.length,
    folders: dirs.size,
    items: below,
    offset,
    limit,
    sort,
    order,
    truncated: end < all.length,
    next_offset: end < all.length ? end : null,
  };
}

/** A fake knowledge API. `extra` answers first. */
function knowledgeApi(
  extra: (call: Call) => unknown = () => undefined,
  items: () => Item[] = () => ITEMS,
) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special as { status: number; body: unknown };
    const { method, path } = call;
    if (method === "GET" && path === "/api/knowledge/stores")
      return ok({ stores: [makeStore(), PRIVATE] });
    if (method === "GET" && path === BASE) return ok(makeStore());
    if (method === "GET" && path === `${BASE}/items`)
      return ok({ items: items() });
    if (method === "GET" && path.startsWith(`${BASE}/folders`))
      return ok(listFolder(items(), new URL(path, "http://x")));
    if (method === "GET" && path === `${BASE}/items/MAIN.md`)
      return ok(content(must(ITEMS[0]), "# Main\nThe boiler."));
    if (method === "GET" && path === `${BASE}/items/boiler.pdf`)
      return ok(content(must(ITEMS[1]), "Page text"));
    if (method === "GET" && path.startsWith(`${BASE}/history/`))
      return ok({ versions: HISTORY });
    return undefined;
  });
}

async function openStore() {
  renderApp(`/knowledge/${SHARED_ID}`);
  await screen.findByRole("heading", { name: "heating" });
}

describe("knowledge list", () => {
  it("shows each store with the agents that attach it", async () => {
    knowledgeApi();
    renderApp("/knowledge");
    const link = await screen.findByRole("link", { name: "heating" });
    expect(link).toHaveAttribute("href", `/knowledge/${SHARED_ID}`);
    const rows = screen.getAllByRole("row");
    const shared = must(rows.find((r) => r.textContent.includes("heating")));
    expect(
      within(shared).getByRole("link", { name: "Test agent" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}`);
    expect(shared).toHaveTextContent("read_write");
    expect(shared).toHaveTextContent("Code");
    const priv = must(
      rows.find((r) => r.textContent.includes("test_agent_private")),
    );
    expect(priv).toHaveTextContent("private");
    expect(priv).toHaveTextContent("main file");
  });

  it("shows each store as a card at phone width", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === PHONE_QUERY,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    knowledgeApi();
    renderApp("/knowledge");
    const list = await screen.findByRole("list", { name: "Stores" });
    expect(screen.queryByRole("table")).toBeNull();
    const card = within(list).getByRole("article", { name: "heating" });
    expect(within(card).getByRole("link", { name: "heating" })).toHaveAttribute(
      "href",
      `/knowledge/${SHARED_ID}`,
    );
    expect(
      within(card).getByRole("link", { name: "Test agent" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}`);
    expect(card).toHaveTextContent("Attached to");
  });

  it("loads the stores again after a knowledge or agents event", async () => {
    const api = knowledgeApi();
    renderApp("/knowledge");
    await screen.findByRole("link", { name: "heating" });
    const count = () =>
      api.calls.filter((c) => c.path === "/api/knowledge/stores").length;
    const before = count();
    const socket = must(FakeWebSocket.instances[0]);
    socket.emit({ topic: "events", action: "ready", id: "" });
    socket.emit({ topic: "knowledge", action: "updated", id: SHARED_ID });
    await waitFor(() => {
      expect(count()).toBe(before + 1);
    });
    socket.emit({ topic: "agents", action: "updated", id: AGENT_ID });
    await waitFor(() => {
      expect(count()).toBe(before + 2);
    });
  });

  it("creates a store and opens it", async () => {
    const api = knowledgeApi((call) =>
      call.method === "POST" && call.path === "/api/knowledge/stores"
        ? ok(makeStore(), 201)
        : undefined,
    );
    const { router } = renderApp("/knowledge");
    await userEvent.click(
      await screen.findByRole("button", { name: "New store" }),
    );
    await userEvent.type(screen.getByLabelText("Name"), "heating");
    await userEvent.type(screen.getByLabelText("Description"), "Facts");
    const type = screen.getByLabelText<HTMLSelectElement>("Agent type");
    // A machine agent has no stores, and the pipeline harness is gone
    // (TASK-255.3).
    expect(Array.from(type.options).map((o) => o.value)).toEqual(["code"]);
    await userEvent.selectOptions(type, "code");
    await userEvent.type(screen.getByLabelText("Size limit (bytes)"), "2000");
    await userEvent.click(screen.getByRole("button", { name: "Create store" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/knowledge/${SHARED_ID}`);
    });
    expect(api.calls).toContainEqual({
      method: "POST",
      path: "/api/knowledge/stores",
      body: {
        name: "heating",
        agent_kind: "code",
        description: "Facts",
        size_limit: 2000,
      },
    });
  });
});

describe("store view", () => {
  it("edits the name, description and size limit", async () => {
    const api = knowledgeApi((call) =>
      call.method === "PATCH"
        ? ok(makeStore({ name: "boiler", updated_at: "x" }))
        : undefined,
    );
    await openStore();
    const form = screen.getByRole("form", { name: "Store settings" });
    const name = within(form).getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "boiler");
    const limit = within(form).getByLabelText("Size limit (bytes)");
    await userEvent.clear(limit);
    await userEvent.type(limit, "5000");
    await userEvent.click(
      within(form).getByRole("button", { name: "Save store" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: BASE,
        body: { name: "boiler", size_limit: 5000 },
      });
    });
  });

  it("moves a free store to another agent type after the cost is confirmed", async () => {
    const api = knowledgeApi((call) => {
      if (call.path !== BASE) return undefined;
      // A store of the removed pipeline harness (TASK-255.3) moves to the
      // code agents.
      if (call.method === "GET")
        return ok(makeStore({ attached: [], agent_kind: "pipeline" }));
      const body = call.body as { confirm_estimate?: unknown };
      return body.confirm_estimate === undefined
        ? {
            status: 409,
            body: {
              error: {
                code: "reindex_confirm_required",
                message: "confirm the cost",
                details: {
                  embedding: { provider: "openai", model: "m" },
                  texts: 12,
                  tokens: 900,
                  cost_usd: 0.5,
                  payers: [
                    { agent_id: null, texts: 12, tokens: 900, cost_usd: 0.5 },
                  ],
                  budget_usd: 5,
                  budget_left_usd: 5,
                },
              },
            },
          }
        : ok(makeStore({ attached: [], agent_kind: "code" }));
    });
    const patches = () =>
      api.calls.filter((c) => c.method === "PATCH").map((c) => c.body);
    await openStore();
    const form = screen.getByRole("form", { name: "Store settings" });
    await userEvent.selectOptions(
      within(form).getByLabelText("Agent type"),
      "code",
    );
    await userEvent.type(within(form).getByLabelText("Name"), "2");
    await userEvent.click(
      within(form).getByRole("button", { name: "Save store" }),
    );
    const dialog = await screen.findByRole("dialog", { name: "New vectors" });
    expect(dialog).toHaveTextContent("$0.50");
    expect(within(dialog).queryByRole("note")).toBeNull();
    // Nothing is saved before the confirmation, not even the name.
    expect(patches()).toEqual([{ name: "heating2", agent_kind: "code" }]);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Make the vectors" }),
    );
    await waitFor(() => {
      expect(patches().slice(1)).toEqual([
        {
          name: "heating2",
          agent_kind: "code",
          confirm_estimate: { texts: 12, cost_usd: 0.5 },
        },
      ]);
    });
  });

  it("shows a name conflict of a move and saves nothing else", async () => {
    const api = knowledgeApi((call) => {
      if (call.path !== BASE) return undefined;
      if (call.method === "GET") return ok(makeStore({ attached: [] }));
      return {
        status: 409,
        body: {
          error: {
            code: "name_conflict",
            message: "a store with this name exists",
          },
        },
      };
    });
    await openStore();
    const form = screen.getByRole("form", { name: "Store settings" });
    await userEvent.selectOptions(
      within(form).getByLabelText("Agent type"),
      "code",
    );
    await userEvent.type(within(form).getByLabelText("Name"), "2");
    await userEvent.click(
      within(form).getByRole("button", { name: "Save store" }),
    );
    expect(
      await within(form).findByText(/a store with this name exists/),
    ).toHaveAttribute("role", "alert");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.calls.filter((c) => c.method === "PATCH")).toHaveLength(1);
    // The choices of the operator stay in the form.
    expect(within(form).getByLabelText("Agent type")).toHaveValue("code");
    expect(within(form).getByLabelText("Name")).toHaveValue("heating2");
  });

  it("keeps the type of a store that agents attach", async () => {
    knowledgeApi();
    await openStore();
    expect(screen.getByLabelText("Agent type")).toBeDisabled();
  });

  it("links a copied store to its original", async () => {
    knowledgeApi((call) =>
      call.method === "GET" && call.path === BASE
        ? ok(makeStore({ copy_of: STORE_ID, agent_kind: "code" }))
        : undefined,
    );
    await openStore();
    const note = (
      await screen.findByText(/An update copied this store/)
    ).closest("p");
    const link = await within(must(note)).findByRole("link", {
      name: "test_agent_private",
    });
    expect(link).toHaveAttribute("href", `/knowledge/${STORE_ID}`);
    expect(note).toHaveTextContent("(Code)");
  });

  it("explains why a store in use cannot be deleted", async () => {
    knowledgeApi((call) =>
      call.method === "DELETE" && call.path === BASE
        ? {
            status: 409,
            body: {
              error: {
                code: "store_in_use",
                message: "in use",
                details: { agent_ids: [AGENT_ID] },
              },
            },
          }
        : undefined,
    );
    await openStore();
    await userEvent.click(screen.getByRole("button", { name: "Delete store" }));
    const dialog = screen.getByRole("dialog", { name: "Delete store" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete" }),
    );
    expect(
      await within(dialog).findByText(/Detach it from each agent first/),
    ).toBeInTheDocument();
  });

  it("shows the agents that attach the store", async () => {
    knowledgeApi();
    await openStore();
    expect(screen.getByRole("link", { name: "Test agent" })).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}`,
    );
  });

  it("uploads, replaces and deletes a document", async () => {
    const api = knowledgeApi((call) => {
      if (call.method === "POST" && call.path.startsWith(`${BASE}/documents`))
        return ok(
          {
            store_id: SHARED_ID,
            path: "boiler.pdf",
            version: 1,
            size: 4000,
            media_type: "application/pdf",
            pages: 3,
            sections: 3,
            passages: 5,
          },
          201,
        );
      if (call.method === "PUT" && call.path.startsWith(`${BASE}/documents/`))
        return ok({ store_id: SHARED_ID, path: "boiler.pdf", version: 2 });
      if (call.method === "DELETE") return ok({ version: 2 });
      return undefined;
    });
    await openStore();
    const file = new File(["%PDF"], "boiler.pdf", { type: "application/pdf" });
    await userEvent.upload(screen.getByLabelText("Upload document"), file);
    await waitFor(() => {
      expect(api.calls.find((c) => c.method === "POST")?.path).toBe(
        `${BASE}/documents?name=boiler.pdf`,
      );
    });
    const post = must(api.calls.find((c) => c.method === "POST"));
    expect(post.raw).toBe(file);
    expect(post.headers?.["Content-Type"]).toBe("application/pdf");

    // The upload opens the document. Documents are read-only.
    const panel = await screen.findByRole("region", {
      name: "Item boiler.pdf",
    });
    expect(await within(panel).findByText("Page text")).toBeInTheDocument();
    expect(within(panel).queryByLabelText("File content")).toBeNull();

    const next = new File(["%PDF2"], "boiler-2019.pdf");
    await userEvent.upload(
      within(panel).getByLabelText("Replace document"),
      next,
    );
    await waitFor(() => {
      expect(api.calls.find((c) => c.method === "PUT")?.path).toBe(
        `${BASE}/documents/boiler.pdf`,
      );
    });

    await userEvent.click(
      within(panel).getByRole("button", { name: "Delete" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete item" });
    expect(dialog).toHaveTextContent("cannot be restored");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete item" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "DELETE",
        path: `${BASE}/items/boiler.pdf?base_version=1`,
        body: undefined,
      });
    });
  });

  it("edits a file with its version and handles a conflict", async () => {
    let conflict = false;
    const api = knowledgeApi((call) => {
      if (call.method === "PUT" && call.path.startsWith(`${BASE}/files/`)) {
        if (conflict)
          return {
            status: 409,
            body: {
              error: {
                code: "version_conflict",
                message: "changed",
                details: { version: 5 },
              },
            },
          };
        return ok({ store_id: SHARED_ID, path: "MAIN.md", version: 5 });
      }
      return undefined;
    });
    await openStore();
    await userEvent.click(
      await screen.findByRole("button", { name: "Preview MAIN.md" }),
    );
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    // The preview renders the Markdown; Edit opens the editor.
    expect(
      await within(panel).findByRole("heading", { name: "Main" }),
    ).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Edit" }));
    const editor = await within(panel).findByLabelText("File content");
    expect(editor).toHaveValue("# Main\nThe boiler.");
    await userEvent.type(editor, " New.");
    await userEvent.click(
      within(panel).getByRole("button", { name: "Save file" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: `${BASE}/files/MAIN.md`,
        body: { content: "# Main\nThe boiler. New.", base_version: 4 },
      });
    });

    // The save closes the editor.
    await waitFor(() => {
      expect(within(panel).queryByLabelText("File content")).toBeNull();
    });
    conflict = true;
    await userEvent.click(within(panel).getByRole("button", { name: "Edit" }));
    await userEvent.type(
      await within(panel).findByLabelText("File content"),
      "!",
    );
    await userEvent.click(
      within(panel).getByRole("button", { name: "Save file" }),
    );
    const reload = await within(panel).findByRole("button", {
      name: "Load the current version",
    });
    expect(within(panel).getByRole("alert")).toHaveTextContent(
      "Your change is not saved",
    );
    // The editor keeps the draft until the person loads the current version.
    expect(within(panel).getByLabelText("File content")).toHaveValue(
      "# Main\nThe boiler.!",
    );
    const reads = () =>
      api.calls.filter((c) => c.path === `${BASE}/items/MAIN.md`).length;
    const before = reads();
    await userEvent.click(reload);
    await waitFor(() => {
      expect(reads()).toBeGreaterThan(before);
    });
    await waitFor(() => {
      expect(within(panel).queryByLabelText("File content")).toBeNull();
    });
  });

  it("encodes each part of a path", async () => {
    const api = knowledgeApi((call) =>
      call.path === `${BASE}/items/notes/living%20room.md`
        ? ok(content(must(ITEMS[2]), "Sofa"))
        : undefined,
    );
    await openStore();
    await userEvent.click(
      await screen.findByRole("button", { name: "Open notes" }),
    );
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Preview notes/living room.md",
      }),
    );
    const panel = await screen.findByRole("region", {
      name: "Item notes/living room.md",
    });
    expect(await within(panel).findByText("Sofa")).toBeInTheDocument();
    await userEvent.click(within(panel).getByText("History"));
    await waitFor(() => {
      expect(api.calls.map((c) => c.path)).toContain(
        `${BASE}/history/notes/living%20room.md`,
      );
    });
    expect(
      api.calls.some((c) => c.path.startsWith(`${BASE}/folders/notes?`)),
    ).toBe(true);
  });

  it("does not edit a file that arrives in parts", async () => {
    knowledgeApi((call) =>
      call.path === `${BASE}/items/MAIN.md`
        ? ok(
            content(must(ITEMS[0]), "part one text", {
              part: 1,
              parts: 3,
              outline: [],
              next_section: "part 2",
            }),
          )
        : undefined,
    );
    await openStore();
    await userEvent.click(
      await screen.findByRole("button", { name: "Preview MAIN.md" }),
    );
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    expect(await within(panel).findByText("part one text")).toBeInTheDocument();
    expect(within(panel).queryByLabelText("File content")).toBeNull();
    expect(within(panel).queryByRole("button", { name: "Edit" })).toBeNull();
    expect(
      within(panel).queryByRole("button", { name: "Save file" }),
    ).toBeNull();
    expect(panel).toHaveTextContent("The preview shows part 1 of 3");
    // The note explains why and offers the whole-file action.
    expect(panel).toHaveTextContent("A part is read-only");
    expect(
      within(panel).getByRole("button", { name: "Load whole file to edit" }),
    ).toBeEnabled();
  });

  describe("whole-file edit of a file in parts", () => {
    // Three parts of 4, 4 and 2 characters: "aaaabbbbcc", 10 bytes.
    const TEXTS = ["aaaa", "bbbb", "cc"];
    const BIG = { ...must(ITEMS[0]), size: 10 };

    function partsApi(
      versionOf: (part: number) => number,
      extra: (call: Call) => unknown = () => undefined,
    ) {
      return knowledgeApi((call) => {
        const special = extra(call);
        if (special) return special;
        const url = new URL(call.path, "http://x");
        if (call.method !== "GET" || url.pathname !== `${BASE}/items/MAIN.md`)
          return undefined;
        const part = Number(
          (url.searchParams.get("section") ?? "part 1").slice(5),
        );
        return ok(
          content({ ...BIG, version: versionOf(part) }, must(TEXTS[part - 1]), {
            part,
            parts: 3,
            outline: [],
          }),
        );
      });
    }

    const partReads = (calls: Call[]) =>
      calls.filter((c) =>
        c.path.startsWith(`${BASE}/items/MAIN.md?section=part`),
      );

    it("loads every part, edits the whole text and saves it with base_version", async () => {
      const api = partsApi(
        () => 4,
        (call) =>
          call.method === "PUT"
            ? ok({ store_id: SHARED_ID, path: "MAIN.md", version: 5, size: 11 })
            : undefined,
      );
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      const editor = await within(panel).findByLabelText("File content");
      expect(editor).toHaveValue("aaaabbbbcc");
      expect(panel).toHaveTextContent("joined from 3 parts");
      // Each part comes from the server, also the part on the screen.
      for (const n of [1, 2, 3])
        expect(api.calls.map((c) => c.path)).toContain(
          `${BASE}/items/MAIN.md?section=part%20${String(n)}`,
        );
      await userEvent.type(editor, "!");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Save file" }),
      );
      await waitFor(() => {
        expect(api.calls).toContainEqual({
          method: "PUT",
          path: `${BASE}/files/MAIN.md`,
          body: { content: "aaaabbbbcc!", base_version: 4 },
        });
      });
      // No note about a newer version: the version did not change.
      expect(panel).not.toHaveTextContent("Another change saved version");
    });

    it("aborts the load when the version changes between parts", async () => {
      let changed = true;
      const api = partsApi((part) => (changed && part >= 2 ? 5 : 4));
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      const alert = await within(panel).findByRole("alert");
      expect(alert).toHaveTextContent(
        "The file changed while the editor loaded its parts: part 1 had version 4, part 2 had version 5. The editor did not open. Try again.",
      );
      expect(within(panel).queryByLabelText("File content")).toBeNull();
      expect(api.calls.some((c) => c.method === "PUT")).toBe(false);
      // The action stays, so the user can try again.
      changed = false;
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      expect(await within(panel).findByLabelText("File content")).toHaveValue(
        "aaaabbbbcc",
      );
      expect(within(panel).queryByRole("alert")).toBeNull();
    });

    it("compares the newer-version note with the loaded version", async () => {
      // The preview shows part 1 of version 4. Then the file changes to
      // version 5 before the load: every part has version 5.
      let version = 4;
      const api = partsApi(
        () => version,
        (call) =>
          call.method === "PUT"
            ? ok({ store_id: SHARED_ID, path: "MAIN.md", version: 6, size: 11 })
            : undefined,
      );
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      version = 5;
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      const editor = await within(panel).findByLabelText("File content");
      await waitFor(() => {
        expect(panel).toHaveTextContent("version 5");
      });
      expect(panel).not.toHaveTextContent("Another change saved version");
      await userEvent.type(editor, "!");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Save file" }),
      );
      await waitFor(() => {
        expect(api.calls).toContainEqual({
          method: "PUT",
          path: `${BASE}/files/MAIN.md`,
          body: { content: "aaaabbbbcc!", base_version: 5 },
        });
      });
    });

    it("aborts the load when the parts do not join to the size", async () => {
      knowledgeApi((call) => {
        const url = new URL(call.path, "http://x");
        if (url.pathname !== `${BASE}/items/MAIN.md`) return undefined;
        const part = Number(
          (url.searchParams.get("section") ?? "part 1").slice(5),
        );
        return ok(
          content({ ...BIG, size: 99 }, must(TEXTS[part - 1]), {
            part,
            parts: 3,
            outline: [],
          }),
        );
      });
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      expect(await within(panel).findByRole("alert")).toHaveTextContent(
        "The parts do not join to the whole file",
      );
      expect(within(panel).queryByLabelText("File content")).toBeNull();
    });

    it("keeps a file above the limit read-only with a clear note", async () => {
      const api = knowledgeApi((call) =>
        call.path === `${BASE}/items/MAIN.md`
          ? ok(
              content(BIG, "part one text", {
                part: 1,
                parts: 11,
                outline: [],
              }),
            )
          : undefined,
      );
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("part one text");
      expect(panel).toHaveTextContent(
        "This file has 11 parts. The editor opens a file of at most 10 parts (200,000 characters)",
      );
      expect(
        within(panel).queryByRole("button", {
          name: "Load whole file to edit",
        }),
      ).toBeNull();
      expect(within(panel).queryByRole("button", { name: "Edit" })).toBeNull();
      expect(partReads(api.calls)).toEqual([]);
    });

    it("blocks a save of a draft above the limit", async () => {
      partsApi(() => 4);
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      const editor = await within(panel).findByLabelText("File content");
      await userEvent.click(editor);
      await userEvent.paste("x".repeat(200_000));
      expect(panel).toHaveTextContent(
        "The text has 200,010 characters. A save permits at most 200,000 characters.",
      );
      expect(
        within(panel).getByRole("button", { name: "Save file" }),
      ).toBeDisabled();
    });

    it("stops with a clear message when a later part is gone", async () => {
      let gone = true;
      const api = partsApi(
        () => 4,
        (call) =>
          gone && call.path === `${BASE}/items/MAIN.md?section=part%202`
            ? notFound
            : undefined,
      );
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      expect(await within(panel).findByRole("alert")).toHaveTextContent(
        "The file changed while the editor loaded its parts: part 2 is not there now.",
      );
      expect(within(panel).queryByLabelText("File content")).toBeNull();
      // The reload action reads the item again and clears the error.
      gone = false;
      const reads = () =>
        api.calls.filter((c) => c.path === `${BASE}/items/MAIN.md`).length;
      const before = reads();
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load the current version" }),
      );
      await waitFor(() => {
        expect(reads()).toBeGreaterThan(before);
      });
      expect(within(panel).queryByRole("alert")).toBeNull();
    });

    it("blocks a save above the byte limit of the app", async () => {
      partsApi(() => 4);
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      await userEvent.click(
        within(panel).getByRole("button", { name: "Load whole file to edit" }),
      );
      const editor = await within(panel).findByLabelText("File content");
      // 170,000 characters, below the character limit. JSON sends each
      // control character as \u0001: 6 bytes each.
      fireEvent.change(editor, { target: { value: "\u0001".repeat(170_000) } });
      expect(panel).toHaveTextContent("A save of this text sends 1,020,0");
      expect(panel).toHaveTextContent(
        "The app accepts at most 1,000,000 bytes in one save.",
      );
      expect(
        within(panel).getByRole("button", { name: "Save file" }),
      ).toBeDisabled();
    });

    it("offers no whole-file action in a read-only store", async () => {
      partsApi(
        () => 4,
        (call) =>
          call.path === BASE
            ? ok({ ...makeStore(), builtin: true })
            : undefined,
      );
      renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
      const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
      await within(panel).findByText("aaaa");
      expect(
        within(panel).queryByRole("button", {
          name: "Load whole file to edit",
        }),
      ).toBeNull();
      expect(panel).not.toHaveTextContent("A part is read-only");
    });
  });

  it("does not save a change of line ends alone", async () => {
    const api = knowledgeApi((call) =>
      call.path === `${BASE}/items/MAIN.md`
        ? ok(content(must(ITEMS[0]), "one\r\ntwo\rthree"))
        : call.method === "PUT"
          ? ok({ store_id: SHARED_ID, path: "MAIN.md", version: 5 })
          : undefined,
    );
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await userEvent.click(
      await within(panel).findByRole("button", { name: "Edit" }),
    );
    const editor = await within(panel).findByLabelText("File content");
    expect(panel).toHaveTextContent("A save writes LF line ends");
    const save = within(panel).getByRole("button", { name: "Save file" });
    // The textarea gives LF line ends: the same text with LF is no change.
    fireEvent.change(editor, { target: { value: "one\ntwo\nthree" } });
    expect(save).toBeDisabled();
    fireEvent.change(editor, { target: { value: "one\ntwo\nthree!" } });
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: `${BASE}/files/MAIN.md`,
        body: { content: "one\ntwo\nthree!", base_version: 4 },
      });
    });
  });

  it("shows an earlier version and restores it", async () => {
    const api = knowledgeApi((call) => {
      if (call.path === `${BASE}/history/MAIN.md?version=3`)
        return ok({ ...HISTORY[1], content: "Old text" });
      if (call.method === "POST" && call.path === `${BASE}/restore`)
        return ok({ store_id: SHARED_ID, path: "MAIN.md", version: 5 });
      return undefined;
    });
    await openStore();
    await userEvent.click(
      await screen.findByRole("button", { name: "Preview MAIN.md" }),
    );
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await userEvent.click(await within(panel).findByText("History"));
    // The current version cannot be restored; the earlier one can.
    await within(panel).findByRole("button", { name: "View 3" });
    expect(
      within(panel).queryByRole("button", { name: "Restore 4" }),
    ).toBeNull();
    await userEvent.click(
      within(panel).getByRole("button", { name: "View 3" }),
    );
    expect(await within(panel).findByText("Old text")).toBeInTheDocument();
    await userEvent.click(
      within(panel).getByRole("button", { name: "Restore 3" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: `${BASE}/restore`,
        body: { path: "MAIN.md", version: 3, base_version: 4 },
      });
    });
  });

  it("restores a deleted file opened by its path", async () => {
    const api = knowledgeApi((call) => {
      if (call.path === `${BASE}/items/rooms.md`) return notFound;
      if (call.path === `${BASE}/history/rooms.md`)
        return ok({
          versions: [
            { ...HISTORY[0], version: 2, change: "delete", deleted: true },
            { ...HISTORY[1], version: 1, change: "create" },
          ],
        });
      if (call.method === "POST" && call.path === `${BASE}/restore`)
        return ok({ store_id: SHARED_ID, path: "rooms.md", version: 3 });
      return undefined;
    });
    const { router } = renderApp(`/knowledge/${SHARED_ID}`);
    await screen.findByRole("heading", { name: "heating" });
    await userEvent.type(screen.getByLabelText("Path to open"), "old/rooms.md");
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(router.state.location.search).toEqual({
      path: "old",
      file: "old/rooms.md",
    });
    await userEvent.click(
      within(screen.getByRole("navigation", { name: "Breadcrumbs" })).getByRole(
        "button",
        { name: "heating" },
      ),
    );
    // A deep link opens the same path.
    await router.navigate({
      to: "/knowledge/$storeId",
      params: { storeId: SHARED_ID },
      search: { file: "rooms.md" },
    });
    const panel = await screen.findByRole("region", { name: "Item rooms.md" });
    expect(
      await within(panel).findByText(/This path has no item now/),
    ).toBeInTheDocument();
    expect(
      within(panel).queryByRole("button", { name: "Restore 2" }),
    ).toBeNull();
    await userEvent.click(
      await within(panel).findByRole("button", { name: "Restore 1" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: `${BASE}/restore`,
        body: { path: "rooms.md", version: 1 },
      });
    });
  });

  it("creates a file", async () => {
    const api = knowledgeApi((call) =>
      call.method === "PUT"
        ? ok({ store_id: SHARED_ID, path: "notes/rooms.md", version: 1 })
        : undefined,
    );
    const { router } = renderApp(`/knowledge/${SHARED_ID}?path=notes`);
    await screen.findByRole("heading", { name: "heating" });
    await userEvent.click(screen.getByRole("button", { name: "New file" }));
    const form = screen.getByRole("form", { name: "New file" });
    // The path starts with the open folder.
    const pathField = within(form).getByLabelText("Path");
    expect(pathField).toHaveValue("notes/");
    expect(pathField).toHaveAccessibleDescription(/open folder notes\//);
    await userEvent.type(pathField, "rooms.md");
    await userEvent.type(
      within(form).getByLabelText("Content (Markdown)"),
      "Rooms",
    );
    await userEvent.click(
      within(form).getByRole("button", { name: "Create file" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: `${BASE}/files/notes/rooms.md`,
        body: { content: "Rooms" },
      });
    });
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        path: "notes",
        file: "notes/rooms.md",
      });
    });
  });
});

// ------------------------------------------------- the store explorer

/** Many items: 3000 log files in one folder and 400 folders of notes. */
function manyItems(): Item[] {
  const items: Item[] = [];
  for (let i = 0; i < 3000; i += 1)
    items.push({
      path: `log/${String(i).padStart(5, "0")}.md`,
      kind: "file",
      version: 1 + (i % 7),
      size: 100 + i,
      updated_at: NOW,
      updated_by_agent_id: i % 2 ? AGENT_ID : null,
    });
  for (let i = 0; i < 400; i += 1)
    items.push({
      path: `rooms/room ${String(i).padStart(3, "0")}/notes.md`,
      kind: "file",
      version: 1,
      size: 10,
      updated_at: NOW,
      updated_by_agent_id: null,
    });
  return [...ITEMS, ...items];
}

const folderTable = () =>
  screen.findByRole("table", { name: "Folder contents" });

describe("store explorer", () => {
  it("shows folders from item paths with the tree and the breadcrumbs", async () => {
    const api = knowledgeApi();
    const { router } = renderApp(`/knowledge/${SHARED_ID}`);
    const table = await folderTable();
    const rows = within(table).getAllByRole("row");
    // Header, then the folder first, then the items.
    expect(rows[1]).toHaveTextContent("notes/");
    expect(rows[1]).toHaveTextContent("folder");
    expect(rows[1]).toHaveTextContent("1 item");
    expect(rows[2]).toHaveTextContent("boiler.pdf");
    expect(rows[2]).toHaveTextContent("document (3 pages)");
    expect(rows[2]).toHaveTextContent("a user");
    expect(rows[3]).toHaveTextContent("MAIN.md");
    expect(rows[3]).toHaveTextContent("Test agent");
    // The store view does not load every item.
    expect(api.calls.some((c) => c.path === `${BASE}/items`)).toBe(false);

    const tree = screen.getByRole("navigation", { name: "Folders" });
    await userEvent.click(
      await within(tree).findByRole("button", { name: "notes" }),
    );
    expect(router.state.location.search).toEqual({ path: "notes" });
    expect(
      await within(await folderTable()).findByRole("button", {
        name: "Preview notes/living room.md",
      }),
    ).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumbs" });
    expect(within(crumbs).getByText("notes")).toHaveAttribute(
      "aria-current",
      "page",
    );
    await userEvent.click(
      within(crumbs).getByRole("button", { name: "heating" }),
    );
    expect(router.state.location.search).toEqual({});
  });

  it("opens a deep link to a folder and an item", async () => {
    knowledgeApi((call) =>
      call.path === `${BASE}/items/notes/living%20room.md`
        ? ok(content(must(ITEMS[2]), "Sofa"))
        : undefined,
    );
    renderApp(
      `/knowledge/${SHARED_ID}?path=notes&file=${encodeURIComponent("notes/living room.md")}`,
    );
    const panel = await screen.findByRole("region", {
      name: "Item notes/living room.md",
    });
    expect(await within(panel).findByText("Sofa")).toBeInTheDocument();
    const row = within(await folderTable())
      .getByRole("button", { name: "Preview notes/living room.md" })
      .closest("tr");
    expect(row).toHaveClass("selected");
  });

  it("sorts on the server and marks the sorted column", async () => {
    const api = knowledgeApi();
    renderApp(`/knowledge/${SHARED_ID}`);
    const table = await folderTable();
    await userEvent.click(within(table).getByRole("button", { name: /^Size/ }));
    await waitFor(() => {
      expect(
        api.calls.some(
          (c) =>
            c.path.startsWith(`${BASE}/folders?`) &&
            c.path.includes("sort=size&order=desc"),
        ),
      ).toBe(true);
    });
    const header = within(await folderTable())
      .getByRole("button", { name: /^Size/ })
      .closest("th");
    expect(header).toHaveAttribute("aria-sort", "descending");
    await waitFor(() => {
      const rows = within(
        screen.getByRole("table", { name: "Folder contents" }),
      ).getAllByRole("row");
      expect(rows[2]).toHaveTextContent("boiler.pdf");
    });
    for (const name of [/^Kind/, /^Version/, /^Changed/, /^By/]) {
      await userEvent.click(
        within(await folderTable()).getByRole("button", { name }),
      );
    }
    expect(
      api.calls.some((c) => c.path.includes("sort=updated_by&order=asc")),
    ).toBe(false);
    expect(
      api.calls.some((c) => c.path.includes("sort=updated_by&order=desc")),
    ).toBe(true);
    expect(api.calls.some((c) => c.path.includes("sort=kind&order=asc"))).toBe(
      true,
    );
  });

  it("pages a folder with thousands of items and a tree of 400 folders", async () => {
    const api = knowledgeApi(undefined, manyItems);
    renderApp(`/knowledge/${SHARED_ID}?path=log`);
    const table = await folderTable();
    // One page of 200 rows plus the header.
    expect(within(table).getAllByRole("row")).toHaveLength(201);
    expect(screen.getByText(/shows 200 of 3000 entries/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => {
      expect(
        within(
          screen.getByRole("table", { name: "Folder contents" }),
        ).getAllByRole("row"),
      ).toHaveLength(401);
    });
    expect(
      api.calls.some(
        (c) =>
          c.path.includes("/folders/log?") && c.path.includes("offset=200"),
      ),
    ).toBe(true);
    // Each request asks for one page only.
    for (const c of api.calls.filter((x) => x.path.includes("/folders")))
      expect(c.path).toContain("limit=200");

    const tree = screen.getByRole("navigation", { name: "Folders" });
    await userEvent.click(
      await within(tree).findByRole("button", { name: "Expand rooms" }),
    );
    expect(
      await within(tree).findByRole("button", { name: "room 000" }),
    ).toBeInTheDocument();
    // The tree shows the first page of folders and says that more exist.
    expect(
      within(tree).getAllByRole("button", { name: /^room / }),
    ).toHaveLength(200);
    expect(tree).toHaveTextContent("more sub-folders");
  });

  it("shows a folder and a file with the same name in one folder", async () => {
    knowledgeApi(undefined, () => [
      ...ITEMS,
      {
        path: "notes",
        kind: "file",
        version: 1,
        size: 3,
        updated_at: NOW,
        updated_by_agent_id: null,
      },
    ]);
    renderApp(`/knowledge/${SHARED_ID}`);
    const table = await folderTable();
    expect(
      within(table).getByRole("button", { name: "Open notes" }),
    ).toBeInTheDocument();
    expect(
      within(table).getByRole("button", { name: "Preview notes" }),
    ).toBeInTheDocument();
  });

  it("renders agent Markdown as elements and never as HTML", async () => {
    knowledgeApi((call) =>
      call.path === `${BASE}/items/MAIN.md`
        ? ok(
            content(
              must(ITEMS[0]),
              '# Title\n\n<img src=x onerror="alert(1)">\n\n[bad](javascript:alert(1)) and [good](https://example.com)',
            ),
          )
        : undefined,
    );
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    expect(
      await within(panel).findByRole("heading", { name: "Title" }),
    ).toBeInTheDocument();
    expect(panel.querySelector("img")).toBeNull();
    expect(panel).toHaveTextContent('<img src=x onerror="alert(1)">');
    expect(within(panel).queryByRole("link", { name: "bad" })).toBeNull();
    expect(within(panel).getByRole("link", { name: "good" })).toHaveAttribute(
      "href",
      "https://example.com",
    );
    // Plain text shows the text as it is.
    await userEvent.click(within(panel).getByLabelText("Plain text"));
    expect(within(panel).queryByRole("heading", { name: "Title" })).toBeNull();
  });

  it("reads a document by section and page through the outline", async () => {
    const pdf = must(ITEMS[1]);
    const outline = [
      { heading: "Safety", page: 1 },
      { heading: "Pressure", page: 2 },
      { page: 3 },
    ];
    const api = knowledgeApi((call) => {
      const url = new URL(call.path, "http://x");
      if (url.pathname !== `${BASE}/items/boiler.pdf`) return undefined;
      const section = url.searchParams.get("section");
      if (url.searchParams.get("heading") === "Pressure")
        return ok(
          content(pdf, "Keep 1.5 bar.", { section: "Pressure", outline }),
        );
      if (section?.startsWith("page "))
        return ok(
          content(pdf, `Text of ${section}`, {
            page: Number(section.slice(5)),
            outline,
          }),
        );
      return ok(content(pdf, "All the text", { outline }));
    });
    renderApp(`/knowledge/${SHARED_ID}?file=boiler.pdf`);
    const panel = await screen.findByRole("region", {
      name: "Item boiler.pdf",
    });
    expect(await within(panel).findByText("All the text")).toBeInTheDocument();
    const select = within(panel).getByRole("combobox", { name: "Section" });
    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Whole item", "Page 1: Safety", "Page 2: Pressure", "Page 3"]);
    await userEvent.selectOptions(select, "Page 2: Pressure");
    expect(await within(panel).findByText("Keep 1.5 bar.")).toBeInTheDocument();
    expect(panel).toHaveTextContent("The preview shows only Pressure");
    expect(api.calls.map((c) => c.path)).toContain(
      `${BASE}/items/boiler.pdf?heading=Pressure`,
    );

    await userEvent.click(
      within(panel).getByRole("button", { name: "First page" }),
    );
    expect(
      await within(panel).findByText("Text of page 1"),
    ).toBeInTheDocument();
    await userEvent.click(
      within(panel).getByRole("button", { name: "Next page" }),
    );
    expect(
      await within(panel).findByText("Text of page 2"),
    ).toBeInTheDocument();
    expect(panel).toHaveTextContent("Page 2 of 3");
    await userEvent.click(
      within(panel).getByRole("button", { name: "Previous page" }),
    );
    expect(
      await within(panel).findByText("Text of page 1"),
    ).toBeInTheDocument();
    await userEvent.selectOptions(
      within(panel).getByRole("combobox", { name: "Section" }),
      "",
    );
    expect(await within(panel).findByText("All the text")).toBeInTheDocument();
  });

  it("moves through the parts of a large item", async () => {
    const api = knowledgeApi((call) => {
      const url = new URL(call.path, "http://x");
      if (url.pathname !== `${BASE}/items/MAIN.md`) return undefined;
      const section = url.searchParams.get("section") ?? "part 1";
      const part = Number(section.slice(5));
      return ok(
        content(must(ITEMS[0]), `text of part ${part}`, {
          part,
          parts: 3,
          outline: [],
        }),
      );
    });
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    expect(
      await within(panel).findByText("text of part 1"),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("button", { name: "Previous part" }),
    ).toBeDisabled();
    await userEvent.click(
      within(panel).getByRole("button", { name: "Next part" }),
    );
    expect(
      await within(panel).findByText("text of part 2"),
    ).toBeInTheDocument();
    await userEvent.selectOptions(
      within(panel).getByRole("combobox", { name: "Part" }),
      "part 3",
    );
    expect(
      await within(panel).findByText("text of part 3"),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("button", { name: "Next part" }),
    ).toBeDisabled();
    expect(api.calls.map((c) => c.path)).toContain(
      `${BASE}/items/MAIN.md?section=part%203`,
    );
  });

  it("never edits a section of a file", async () => {
    knowledgeApi((call) => {
      const url = new URL(call.path, "http://x");
      if (url.pathname !== `${BASE}/items/MAIN.md`) return undefined;
      const outline = [{ heading: "Main" }, { heading: "Pump" }];
      return url.searchParams.get("heading") === "Pump"
        ? ok(
            content(must(ITEMS[0]), "In the cupboard.", {
              section: "Pump",
              outline,
            }),
          )
        : ok(
            content(
              must(ITEMS[0]),
              "# Main\nThe boiler.\n# Pump\nIn the cupboard.",
              { outline },
            ),
          );
    });
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await within(panel).findByRole("heading", { name: "Pump" });
    expect(within(panel).getByRole("button", { name: "Edit" })).toBeEnabled();
    await userEvent.selectOptions(
      within(panel).getByRole("combobox", { name: "Section" }),
      "Pump",
    );
    expect(
      await within(panel).findByText("In the cupboard."),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(within(panel).queryByRole("button", { name: "Edit" })).toBeNull();
    });
    expect(within(panel).queryByLabelText("File content")).toBeNull();
  });

  it("uploads into the open folder and deletes from the table", async () => {
    let items = [...ITEMS];
    const api = knowledgeApi(
      (call) => {
        if (call.method === "POST" && call.path.startsWith(`${BASE}/documents`))
          return ok(
            {
              store_id: SHARED_ID,
              path: "notes/manual.pdf",
              version: 1,
              size: 10,
              media_type: "application/pdf",
              pages: 1,
              sections: 1,
              passages: 1,
            },
            201,
          );
        if (call.method === "DELETE") {
          items = items.filter((i) => !call.path.includes(encodeURI(i.path)));
          return ok({ version: 3 });
        }
        return undefined;
      },
      () => items,
    );
    const { router } = renderApp(`/knowledge/${SHARED_ID}?path=notes`);
    await folderTable();
    await userEvent.upload(
      screen.getByLabelText("Upload document"),
      new File(["%PDF"], "manual.pdf", { type: "application/pdf" }),
    );
    await waitFor(() => {
      expect(api.calls.find((c) => c.method === "POST")?.path).toBe(
        `${BASE}/documents?name=${encodeURIComponent("notes/manual.pdf")}`,
      );
    });
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        path: "notes",
        file: "notes/manual.pdf",
      });
    });

    // Delete the last item of the folder: the explorer goes up.
    await userEvent.click(
      within(await folderTable()).getByRole("button", {
        name: "Delete notes/living room.md",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete item" });
    expect(dialog).toHaveTextContent("The history keeps its versions");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete item" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "DELETE",
        path: `${BASE}/items/notes/living%20room.md?base_version=2`,
        body: undefined,
      });
    });
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(
      await within(await folderTable()).findByRole("button", {
        name: "Preview MAIN.md",
      }),
    ).toBeInTheDocument();
  });

  it("offers no change actions in a built-in store", async () => {
    knowledgeApi((call) =>
      call.method === "GET" && call.path === BASE
        ? ok(makeStore({ builtin: true }))
        : undefined,
    );
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await within(panel).findByRole("heading", { name: "Main" });
    expect(within(panel).queryByRole("button", { name: "Edit" })).toBeNull();
    expect(within(panel).queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.queryByLabelText("Upload document")).toBeNull();
    expect(screen.queryByRole("button", { name: "New file" })).toBeNull();
    expect(screen.getByLabelText("Path to open")).toBeInTheDocument();
    expect(
      within(await folderTable()).queryByRole("button", { name: /^Delete / }),
    ).toBeNull();
  });
});

/**
 * Hold the reads of one item URL until `release`. The fake API answers at
 * once, so this wraps its fetch.
 */
function holdReads(pathAndQuery: string) {
  const inner = globalThis.fetch;
  let open!: () => void;
  const gate = new Promise<void>((resolve) => {
    open = resolve;
  });
  let armed = false;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    if (armed && url.pathname + url.search === pathAndQuery)
      return gate.then(() => inner(input, init));
    return inner(input, init);
  });
  return {
    arm: () => {
      armed = true;
    },
    release: () => {
      open();
    },
  };
}

describe("store explorer: review fixes", () => {
  const WHOLE = "# Main\nThe boiler.\n# Pump\nIn the cupboard.";
  const outline = [{ heading: "Main" }, { heading: "Pump" }];
  const readMain =
    (version = 4, text = WHOLE) =>
    (call: Call) => {
      const url = new URL(call.path, "http://x");
      if (call.method !== "GET" || url.pathname !== `${BASE}/items/MAIN.md`)
        return undefined;
      return url.searchParams.get("heading") === "Pump"
        ? ok(
            content(must(ITEMS[0]), "In the cupboard.", {
              section: "Pump",
              outline,
            }),
          )
        : ok(content({ ...must(ITEMS[0]), version }, text, { outline }));
    };

  it("never opens the editor on the text of a section while the whole item loads", async () => {
    const api = knowledgeApi(readMain());
    const { queryClient } = renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await within(panel).findByRole("heading", { name: "Pump" });
    await userEvent.selectOptions(
      within(panel).getByRole("combobox", { name: "Section" }),
      "Pump",
    );
    expect(
      await within(panel).findByText("In the cupboard."),
    ).toBeInTheDocument();
    // The whole item is no longer in the cache, and its read is slow.
    queryClient.removeQueries({
      queryKey: keys.item(SHARED_ID, "MAIN.md", ""),
    });
    const hold = holdReads(`${BASE}/items/MAIN.md`);
    hold.arm();
    await userEvent.selectOptions(
      within(panel).getByRole("combobox", { name: "Section" }),
      "",
    );
    // No Edit while the whole text has not arrived.
    expect(within(panel).queryByRole("button", { name: "Edit" })).toBeNull();
    expect(within(panel).queryByLabelText("File content")).toBeNull();
    hold.release();
    await userEvent.click(
      await within(panel).findByRole("button", { name: "Edit" }),
    );
    const editor = within(panel).getByLabelText("File content");
    expect(editor).toHaveValue(WHOLE);
    await userEvent.type(editor, "!");
    await userEvent.click(
      within(panel).getByRole("button", { name: "Save file" }),
    );
    await waitFor(() => {
      expect(api.calls.find((c) => c.method === "PUT")?.body).toEqual({
        content: `${WHOLE}!`,
        base_version: 4,
      });
    });
    // No save ever sent the text of the section.
    for (const c of api.calls.filter((x) => x.method === "PUT"))
      expect(c.body).not.toEqual(
        expect.objectContaining({ content: "In the cupboard." }),
      );
  });

  it("keeps the draft when an agent saves during the edit, and fails with a conflict", async () => {
    let version = 4;
    const api = knowledgeApi((call) => {
      if (call.method === "PUT")
        return {
          status: 409,
          body: {
            error: {
              code: "version_conflict",
              message: "changed",
              details: { version: 5 },
            },
          },
        };
      return readMain(version, version === 4 ? WHOLE : "# Agent text")(call);
    });
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await userEvent.click(
      await within(panel).findByRole("button", { name: "Edit" }),
    );
    await userEvent.type(
      within(panel).getByLabelText("File content"),
      " Mine.",
    );

    // An agent saves version 5; the change event loads the item again.
    version = 5;
    const reads = () =>
      api.calls.filter((c) => c.path === `${BASE}/items/MAIN.md`).length;
    const before = reads();
    const socket = must(FakeWebSocket.instances[0]);
    socket.emit({ topic: "events", action: "ready", id: "" });
    socket.emit({ topic: "knowledge", action: "file_changed", id: SHARED_ID });
    await waitFor(() => {
      expect(reads()).toBeGreaterThan(before);
    });
    expect(await within(panel).findByRole("note")).toHaveTextContent(
      "saved version 5 while you edit",
    );
    expect(within(panel).getByLabelText("File content")).toHaveValue(
      `${WHOLE} Mine.`,
    );
    await userEvent.click(
      within(panel).getByRole("button", { name: "Save file" }),
    );
    await waitFor(() => {
      expect(api.calls.find((c) => c.method === "PUT")?.body).toEqual({
        content: `${WHOLE} Mine.`,
        base_version: 4,
      });
    });
    expect(
      await within(panel).findByRole("button", {
        name: "Load the current version",
      }),
    ).toBeInTheDocument();
    expect(within(panel).getByLabelText("File content")).toHaveValue(
      `${WHOLE} Mine.`,
    );
  });

  it("reads a heading named like a part as a heading", async () => {
    const api = knowledgeApi((call) => {
      const url = new URL(call.path, "http://x");
      if (url.pathname !== `${BASE}/items/MAIN.md`) return undefined;
      return ok(
        content(
          must(ITEMS[0]),
          `read ${url.searchParams.get("heading") ?? "whole"}`,
          {
            outline: [{ heading: "Part 2" }],
          },
        ),
      );
    });
    renderApp(`/knowledge/${SHARED_ID}?file=MAIN.md`);
    const panel = await screen.findByRole("region", { name: "Item MAIN.md" });
    await within(panel).findByText("read whole");
    await userEvent.selectOptions(
      within(panel).getByRole("combobox", { name: "Section" }),
      "Part 2",
    );
    expect(await within(panel).findByText("read Part 2")).toBeInTheDocument();
    expect(api.calls.map((c) => c.path)).toContain(
      `${BASE}/items/MAIN.md?heading=Part%202`,
    );
  });

  it("drops empty path parts and compares folders without case", async () => {
    const api = knowledgeApi();
    const { router } = renderApp(
      `/knowledge/${SHARED_ID}?path=${encodeURIComponent("NOTES/")}&file=${encodeURIComponent("Notes/Living Room.md")}`,
    );
    expect(router.state.location.search).toEqual({
      path: "NOTES",
      file: "Notes/Living Room.md",
    });
    const table = await folderTable();
    expect(
      api.calls.some((c) => c.path.startsWith(`${BASE}/folders/NOTES?`)),
    ).toBe(true);
    const row = within(table)
      .getByRole("button", { name: "Preview notes/living room.md" })
      .closest("tr");
    expect(row).toHaveClass("selected");
    const tree = screen.getByRole("navigation", { name: "Folders" });
    expect(
      await within(tree).findByRole("button", { name: "notes" }),
    ).toHaveAttribute("aria-current", "page");
  });
});
