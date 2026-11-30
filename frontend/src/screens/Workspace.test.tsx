import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  WorkspaceFilePart,
  WorkspaceFolder,
  WorkspaceFolderEntry,
} from "../api/types";
import { AGENT_ID, DEFAULTS, fakeApi, makeAgent } from "../test/fakeApi";
import type { Call } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { parseCsv } from "../components/explorer/csv";
import { dayLabel } from "../components/explorer/paths";

// A fake workspace on the folder, read and delete routes (task-45). It
// sorts and pages on the "server", as the app does.

interface FakeFile {
  path: string;
  content?: string;
  binary?: boolean;
  size?: number;
  modified?: string;
}

const BASE = `/api/agents/${AGENT_ID}/workspace`;
const NOW = new Date().toISOString();
const OLD = "2026-11-01T10:00:00+00:00";

function folderOf(
  files: FakeFile[],
  path: string,
  pins: readonly string[] = [],
): WorkspaceFolderEntry[] {
  const prefix = path ? `${path}/` : "";
  const entries = new Map<string, WorkspaceFolderEntry>();
  for (const f of files) {
    if (!f.path.startsWith(prefix)) continue;
    const rest = f.path.slice(prefix.length);
    const name = rest.split("/")[0] ?? "";
    const isDir = rest.includes("/");
    const size = f.size ?? f.content?.length ?? 0;
    const modified = f.modified ?? OLD;
    const current = entries.get(name);
    if (isDir) {
      const dir = current ?? {
        name,
        path: prefix + name,
        kind: "dir" as const,
        size: 0,
        modified,
        entries: 0,
        total_bytes: 0,
        addressable: true,
      };
      dir.entries = (dir.entries ?? 0) + 1;
      dir.total_bytes = (dir.total_bytes ?? 0) + size;
      if (modified > dir.modified) dir.modified = modified;
      entries.set(name, dir);
    } else {
      entries.set(name, {
        name,
        path: prefix + name,
        kind: "file",
        size,
        modified,
        addressable: !name.includes(":"),
        last_used: modified,
        pinned: pins.includes(prefix + name),
      });
    }
  }
  return [...entries.values()];
}

type Flags = Partial<
  Pick<
    WorkspaceFolder,
    "listing_truncated" | "totals_truncated" | "used_partial"
  >
>;

function listFolder(
  files: FakeFile[],
  path: string,
  query: URLSearchParams,
  flags: Flags = {},
  pins: readonly string[] = [],
) {
  const sort = query.get("sort") ?? "name";
  const order = query.get("order") ?? "asc";
  const offset = Number(query.get("offset") ?? 0);
  const limit = Number(query.get("limit") ?? 200);
  const all = folderOf(files, path, pins);
  const value = (e: WorkspaceFolderEntry): string | number =>
    sort === "size"
      ? (e.total_bytes ?? e.size)
      : sort === "modified"
        ? e.modified
        : e.name.toLowerCase();
  all.sort((a, b) => {
    const x = value(a);
    const y = value(b);
    const cmp = x < y ? -1 : x > y ? 1 : 0;
    return order === "desc" ? -cmp : cmp;
  });
  all.sort((a, b) => Number(a.kind !== "dir") - Number(b.kind !== "dir"));
  const page = all.slice(offset, offset + limit);
  const end = offset + page.length;
  const body: WorkspaceFolder = {
    path,
    entries: page,
    count: all.length,
    offset,
    limit,
    sort: sort as WorkspaceFolder["sort"],
    order: order as WorkspaceFolder["order"],
    truncated: end < all.length,
    next_offset: end < all.length ? end : null,
    listing_truncated: false,
    totals_truncated: false,
    used_partial: false,
    ...flags,
    used_bytes: 2048,
    workspace_entries: files.length,
    quota_bytes: 100 * 1024 * 1024,
    max_entries: 10000,
    quota_mb: 100,
    quota_source: "settings",
  };
  return body;
}

function readFile(file: FakeFile, query: URLSearchParams): WorkspaceFilePart {
  const offset = Number(query.get("offset") ?? 0);
  const length = Number(query.get("length") ?? 65536);
  const content = file.content ?? "";
  const size = file.size ?? content.length;
  if (file.binary) {
    return {
      path: file.path,
      size,
      offset,
      length: Math.min(length, size - offset),
      content: null,
      binary: true,
      content_type: "image/png",
      truncated: false,
      next_offset: null,
    };
  }
  const part = content.slice(offset, offset + length);
  const end = offset + part.length;
  return {
    path: file.path,
    size,
    offset,
    length: part.length,
    content: part,
    binary: false,
    content_type: file.path.endsWith(".md") ? "text/markdown" : "text/plain",
    truncated: end < size,
    next_offset: end < size ? end : null,
  };
}

function withFiles(files: FakeFile[], workspaceOn = true, flags: Flags = {}) {
  const state = { files: [...files], pins: [] as string[] };
  const api = fakeApi((call: Call) => {
    if (call.path === `/api/agents/${AGENT_ID}`) {
      const agent = makeAgent();
      return {
        status: 200,
        body: {
          ...agent,
          definition: {
            ...agent.definition,
            tools: { ...DEFAULTS.tools, workspace: workspaceOn },
          },
        },
      };
    }
    if (!call.path.startsWith(BASE)) return undefined;
    const url = new URL(call.path, "http://x");
    const rest = url.pathname.slice(BASE.length);
    const target = rest
      .split("/")
      .slice(2)
      .map((p) => decodeURIComponent(p))
      .join("/");
    if (call.method === "GET" && rest.startsWith("/folders")) {
      return {
        status: 200,
        body: listFolder(
          state.files,
          target,
          url.searchParams,
          flags,
          state.pins,
        ),
      };
    }
    if (call.method === "GET" && rest.startsWith("/files/")) {
      const file = state.files.find((f) => f.path === target);
      if (!file)
        return {
          status: 404,
          body: { error: { code: "not_found", message: "missing" } },
        };
      return { status: 200, body: readFile(file, url.searchParams) };
    }
    if (call.method === "DELETE" && rest.startsWith("/files/")) {
      state.files = state.files.filter(
        (f) => f.path !== target && !f.path.startsWith(`${target}/`),
      );
      return { status: 200, body: { deleted: target, kind: "file" } };
    }
    if (rest.startsWith("/pins/")) {
      state.pins =
        call.method === "PUT"
          ? [...state.pins, target]
          : state.pins.filter((p) => p !== target);
      return { status: 200, body: { pins: state.pins } };
    }
    if (call.method === "DELETE" && rest === "") {
      state.files = [];
      return { status: 200, body: { cleared: true, entries: 1 } };
    }
    return undefined;
  });
  return { api, state };
}

const SMALL: FakeFile[] = [
  { path: "data/kitchen.csv", content: "time,value\n1,2\n" },
  { path: "data/deep/notes.md", content: "# Title\n\nSome **bold** text." },
  { path: "readme.txt", content: "hello workspace" },
];

const folderTable = () =>
  screen.findByRole("table", { name: "Folder contents" });

describe("workspace explorer: navigation", () => {
  it("lists the top folder with the quota bar, the tree and folder totals", async () => {
    withFiles(SMALL);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    const table = await folderTable();
    const rows = within(table).getAllByRole("row");
    // Header, then the folder first, then the file.
    expect(rows[1]).toHaveTextContent("data/");
    expect(rows[1]).toHaveTextContent("2 entries");
    expect(rows[2]).toHaveTextContent("readme.txt");
    expect(
      screen.getByRole("meter", { name: "Workspace use" }),
    ).toHaveAttribute("aria-valuetext", "2.0 kB of 100 MiB");
    expect(screen.getByText(/In use: 2.0 kB of 100 MiB/)).toBeInTheDocument();
    expect(screen.getByText(/3 of 10,000 entries/)).toBeInTheDocument();
    const tree = screen.getByRole("navigation", { name: "Folders" });
    expect(
      await within(tree).findByRole("button", { name: "data" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Workspace" })).toHaveClass(
      "active",
    );
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("opens folders from the table, the tree and the breadcrumbs", async () => {
    const { api } = withFiles(SMALL);
    const { router } = renderApp(`/agents/${AGENT_ID}/workspace`);
    await userEvent.click(
      within(await folderTable()).getByRole("button", { name: "Open data" }),
    );
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumbs" });
    expect(within(crumbs).getByText("data")).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(router.state.location.search).toEqual({ path: "data" });
    expect(
      await within(await folderTable()).findByRole("button", {
        name: "Preview data/kitchen.csv",
      }),
    ).toBeInTheDocument();
    expect(
      api.calls.some((c) => c.path.startsWith(`${BASE}/folders/data?`)),
    ).toBe(true);

    // The tree opened the folder on the path: its sub-folder shows.
    const tree = screen.getByRole("navigation", { name: "Folders" });
    await userEvent.click(
      await within(tree).findByRole("button", { name: "deep" }),
    );
    expect(router.state.location.search).toEqual({ path: "data/deep" });
    expect(
      await within(await folderTable()).findByRole("button", {
        name: "Preview data/deep/notes.md",
      }),
    ).toBeInTheDocument();

    // A tree node collapses and expands.
    const toggle = within(tree).getByRole("button", { name: "Collapse data" });
    await userEvent.click(toggle);
    expect(
      within(tree).queryByRole("button", { name: "deep" }),
    ).not.toBeInTheDocument();
    await userEvent.click(
      within(tree).getByRole("button", { name: "Expand data" }),
    );
    expect(
      await within(tree).findByRole("button", { name: "deep" }),
    ).toBeInTheDocument();

    await userEvent.click(
      within(screen.getByRole("navigation", { name: "Breadcrumbs" })).getByRole(
        "button",
        { name: "Workspace" },
      ),
    );
    expect(router.state.location.search).toEqual({});
    expect(
      await within(await folderTable()).findByRole("button", {
        name: "Preview readme.txt",
      }),
    ).toBeInTheDocument();
  });

  it("opens a deep link to a folder and a file", async () => {
    withFiles(SMALL);
    renderApp(
      `/agents/${AGENT_ID}/workspace?path=data&file=${encodeURIComponent("data/kitchen.csv")}`,
    );
    expect(
      await screen.findByRole("region", {
        name: "Preview of data/kitchen.csv",
      }),
    ).toBeInTheDocument();
    const row = within(await folderTable())
      .getByRole("button", { name: "Preview data/kitchen.csv" })
      .closest("tr");
    expect(row).toHaveClass("selected");
  });

  it("sorts on the server and marks the sorted column", async () => {
    const { api } = withFiles([
      { path: "a.txt", content: "x" },
      { path: "b.txt", content: "xxxxx" },
    ]);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    const table = await folderTable();
    expect(
      within(table).getByRole("columnheader", { name: /Name/ }),
    ).toHaveAttribute("aria-sort", "ascending");
    await userEvent.click(within(table).getByRole("button", { name: "Size" }));
    await waitFor(() => {
      expect(
        api.calls.some((c) => c.path.includes("sort=size&order=desc")),
      ).toBe(true);
    });
    await waitFor(async () => {
      const rows = within(await folderTable()).getAllByRole("row");
      expect(rows[1]).toHaveTextContent("b.txt");
    });
    expect(
      within(await folderTable()).getByRole("columnheader", { name: /Size/ }),
    ).toHaveAttribute("aria-sort", "descending");
    await userEvent.click(
      within(await folderTable()).getByRole("button", { name: /^Size/ }),
    );
    await waitFor(() => {
      expect(
        api.calls.some((c) => c.path.includes("sort=size&order=asc")),
      ).toBe(true);
    });
  });
});

describe("workspace explorer: eviction (task-50)", () => {
  it("shows the last use and pins and unpins a file", async () => {
    const { api, state } = withFiles(SMALL);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    const table = await folderTable();
    expect(
      within(table).getByRole("button", { name: "Last used" }),
    ).toBeInTheDocument();
    await userEvent.click(
      within(table).getByRole("button", { name: "Pin readme.txt" }),
    );
    await waitFor(() => {
      expect(state.pins).toEqual(["readme.txt"]);
    });
    expect(
      api.calls.some(
        (c) => c.method === "PUT" && c.path === `${BASE}/pins/readme.txt`,
      ),
    ).toBe(true);
    const unpin = await within(await folderTable()).findByRole("button", {
      name: "Unpin readme.txt",
    });
    expect(within(table).getByText("pinned")).toBeInTheDocument();
    await userEvent.click(unpin);
    await waitFor(() => {
      expect(state.pins).toEqual([]);
    });
  });
});

describe("workspace explorer: large folders", () => {
  it("shows one page of a folder with 5000 files and loads more", async () => {
    const files: FakeFile[] = Array.from({ length: 5000 }, (_, i) => ({
      path: `bulk/f${String(i).padStart(5, "0")}.json`,
      content: "{}",
    }));
    const { api } = withFiles(files);
    renderApp(`/agents/${AGENT_ID}/workspace?path=bulk`);
    const table = await folderTable();
    // The header row and one page of 200 rows: never all 5000.
    expect(within(table).getAllByRole("row")).toHaveLength(201);
    expect(
      screen.getByText(/The table shows 200 of 5000 entries/),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => {
      expect(within(table).getAllByRole("row")).toHaveLength(401);
    });
    expect(
      api.calls.some((c) =>
        c.path.includes(
          "/folders/bulk?sort=name&order=asc&offset=200&limit=200",
        ),
      ),
    ).toBe(true);
    // No call ever asks for the whole workspace.
    expect(api.calls.some((c) => c.path === BASE)).toBe(false);
  });

  it("lists thousands of tool-result turns newest first, by day", async () => {
    const files: FakeFile[] = [];
    for (let turn = 0; turn < 300; turn += 1) {
      const id = turn.toString(16).padStart(32, "0");
      for (let call = 0; call < 10; call += 1) {
        files.push({
          path: `tool-results/${id}/ha__get_history-c${call}-abc.json`,
          content: "{}",
          modified: turn === 299 ? NOW : OLD,
        });
      }
    }
    const { api } = withFiles(files);
    renderApp(`/agents/${AGENT_ID}/workspace?path=tool-results`);
    const table = await folderTable();
    expect(
      api.calls.some((c) =>
        c.path.includes("/folders/tool-results?sort=modified&order=desc"),
      ),
    ).toBe(true);
    const newest = "0".repeat(29) + "12b";
    // The newest turn comes first, under "Today", with a short label.
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("Today");
    expect(rows[2]).toHaveTextContent("Turn 00000000");
    expect(rows[2]).toHaveTextContent(newest);
    expect(rows[2]).toHaveTextContent("10 entries");
    expect(rows[3]).toHaveTextContent(dayLabel(OLD));
    expect(
      within(table).getByRole("button", { name: "About Tool results" }),
    ).toBeInTheDocument();
    // 200 turn rows and 2 day rows on the first page.
    expect(within(table).getAllByRole("row")).toHaveLength(203);
    await userEvent.click(
      within(table).getByRole("button", {
        name: `Open tool-results/${newest}`,
      }),
    );
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumbs" });
    expect(within(crumbs).getByText("Turn 00000000")).toHaveAttribute(
      "aria-current",
      "page",
    );
  });
});

describe("workspace explorer: preview", () => {
  it("shows a text file and loads a large file in parts", async () => {
    const big = "line\n".repeat(30000); // 150,000 characters
    const { api } = withFiles([
      { path: "log.txt", content: big },
      { path: "readme.txt", content: "hello workspace" },
    ]);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    await userEvent.click(
      within(await folderTable()).getByRole("button", {
        name: "Preview readme.txt",
      }),
    );
    const small = await screen.findByRole("region", {
      name: "Preview of readme.txt",
    });
    expect(
      await within(small).findByText("hello workspace"),
    ).toBeInTheDocument();
    expect(within(small).queryByRole("radiogroup")).not.toBeInTheDocument();

    await userEvent.click(
      within(await folderTable()).getByRole("button", {
        name: "Preview log.txt",
      }),
    );
    const region = await screen.findByRole("region", {
      name: "Preview of log.txt",
    });
    expect(
      await within(region).findByText(/shows the first 65.5 kB of 150.0 kB/),
    ).toBeInTheDocument();
    await userEvent.click(
      within(region).getByRole("button", { name: "Load more" }),
    );
    await waitFor(() => {
      expect(
        within(region).queryByRole("button", { name: "Load more" }),
      ).not.toBeInTheDocument();
    });
    expect(region.querySelector("pre")?.textContent).toHaveLength(150000);
    expect(
      api.calls.some((c) =>
        c.path.endsWith("/files/log.txt?offset=65536&length=262144"),
      ),
    ).toBe(true);
  });

  it("renders Markdown as elements and never as HTML", async () => {
    withFiles([
      {
        path: "notes.md",
        content:
          "# Report\n\nSome **bold** and `code`.\nSame paragraph.\n\n- one\n- two\n\n<script>alert(1)</script>\n\n[site](https://example.org) [bad](javascript:alert(1))\n\n| a | b |\n|---|---|\n| 1 | 2 |",
      },
    ]);
    renderApp(`/agents/${AGENT_ID}/workspace?file=notes.md`);
    const region = await screen.findByRole("region", {
      name: "Preview of notes.md",
    });
    expect(
      await within(region).findByRole("heading", { name: "Report" }),
    ).toBeInTheDocument();
    expect(within(region).getByText("bold").tagName).toBe("STRONG");
    // The preview joins the lines of a paragraph, as Markdown does.
    expect(within(region).getByText("bold").closest("p")?.textContent).toBe(
      "Some bold and code. Same paragraph.",
    );
    expect(within(region).getAllByRole("listitem")).toHaveLength(2);
    expect(region.querySelector("script")).toBeNull();
    expect(
      within(region).getByText("<script>alert(1)</script>"),
    ).toBeInTheDocument();
    expect(within(region).getByRole("link", { name: "site" })).toHaveAttribute(
      "href",
      "https://example.org",
    );
    expect(
      within(region).queryByRole("link", { name: "bad" }),
    ).not.toBeInTheDocument();
    expect(within(region).getByRole("cell", { name: "2" })).toBeInTheDocument();
    // Plain text shows the source.
    await userEvent.click(
      within(region).getByRole("radio", { name: "Plain text" }),
    );
    expect(region.querySelector("pre")?.textContent).toContain("# Report");
  });

  it("shows JSON with folding nodes", async () => {
    const value = {
      entity: "sensor.<room>_temperature",
      rows: Array.from({ length: 450 }, (_, i) => ({ i })),
      ok: true,
    };
    withFiles([{ path: "out.json", content: JSON.stringify(value) }]);
    renderApp(`/agents/${AGENT_ID}/workspace?file=out.json`);
    const region = await screen.findByRole("region", {
      name: "Preview of out.json",
    });
    const tree = await within(region).findByRole("group", {
      name: "JSON tree",
    });
    expect(within(tree).getByText("{3 keys}")).toBeInTheDocument();
    expect(
      within(tree).getByText('"sensor.<room>_temperature"'),
    ).toBeInTheDocument();
    expect(within(tree).getByText("true")).toBeInTheDocument();
    // A closed node renders no children until it opens.
    expect(within(tree).queryByText("{1 key}")).not.toBeInTheDocument();
    await userEvent.click(within(tree).getByText("[450 items]"));
    await waitFor(() => {
      expect(within(tree).getAllByText("{1 key}")).toHaveLength(200);
    });
    await userEvent.click(
      within(tree).getByRole("button", { name: "Show 200 more of 250" }),
    );
    expect(within(tree).getAllByText("{1 key}")).toHaveLength(400);
  });

  it("shows CSV as a table with a row cap", async () => {
    const lines = ["entity,value"];
    for (let i = 0; i < 600; i += 1) lines.push(`"light.<room>, ${i}",${i}`);
    withFiles([{ path: "rows.csv", content: `${lines.join("\n")}\n` }]);
    renderApp(`/agents/${AGENT_ID}/workspace?file=rows.csv`);
    const region = await screen.findByRole("region", {
      name: "Preview of rows.csv",
    });
    const table = await within(region).findByRole("table", {
      name: "CSV rows",
    });
    expect(within(table).getAllByRole("row")).toHaveLength(501);
    expect(
      within(table).getByRole("cell", { name: "light.<room>, 0" }),
    ).toBeInTheDocument();
    expect(
      within(region).getByText(/shows the first 500 rows/),
    ).toBeInTheDocument();
  });

  it("shows the size and type of a binary file with a download link", async () => {
    withFiles([{ path: "plot.png", binary: true, size: 4096 }]);
    renderApp(`/agents/${AGENT_ID}/workspace?file=plot.png`);
    const region = await screen.findByRole("region", {
      name: "Preview of plot.png",
    });
    expect(
      await within(region).findByText(/The file is binary/),
    ).toBeInTheDocument();
    expect(within(region).getByText(/4.1 kB · image\/png/)).toBeInTheDocument();
    const link = within(region).getByRole("link", { name: "Download" });
    expect(link.getAttribute("href")).toMatch(
      new RegExp(`/api/agents/${AGENT_ID}/workspace/download/plot.png$`),
    );
    expect(link).toHaveAttribute("download", "plot.png");
  });

  it("copies the workspace path", async () => {
    const user = userEvent.setup();
    withFiles(SMALL);
    renderApp(
      `/agents/${AGENT_ID}/workspace?path=data&file=data%2Fkitchen.csv`,
    );
    const region = await screen.findByRole("region", {
      name: "Preview of data/kitchen.csv",
    });
    await user.click(within(region).getByRole("button", { name: "Copy path" }));
    expect(await navigator.clipboard.readText()).toBe("data/kitchen.csv");
    expect(
      within(region).getByText("Copied data/kitchen.csv."),
    ).toHaveAttribute("role", "status");
  });
});

describe("workspace explorer: copy fallback", () => {
  it("shows the path in a field when the browser refuses to copy", async () => {
    // Plain http has no clipboard API.
    const original = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", {
      value: undefined,
      configurable: true,
    });
    try {
      withFiles(SMALL);
      renderApp(`/agents/${AGENT_ID}/workspace?file=readme.txt`);
      const region = await screen.findByRole("region", {
        name: "Preview of readme.txt",
      });
      await userEvent.click(
        within(region).getByRole("button", { name: "Copy path" }),
      );
      expect(
        await within(region).findByText(/does not let the app copy/),
      ).toBeInTheDocument();
      expect(
        within(region).getByRole("textbox", { name: "Workspace path" }),
      ).toHaveValue("readme.txt");
    } finally {
      if (original) Object.defineProperty(navigator, "clipboard", original);
      else delete (navigator as { clipboard?: unknown }).clipboard;
    }
  });
});

describe("workspace explorer: delete", () => {
  it("deletes the previewed file after a confirmation and closes the preview", async () => {
    const { api } = withFiles(SMALL);
    const { router } = renderApp(
      `/agents/${AGENT_ID}/workspace?path=data&file=data%2Fkitchen.csv`,
    );
    const region = await screen.findByRole("region", {
      name: "Preview of data/kitchen.csv",
    });
    await userEvent.click(
      within(region).getByRole("button", { name: "Delete" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete entry" });
    expect(dialog).toHaveTextContent(
      "Delete data/kitchen.csv from the workspace?",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete" }),
    );
    expect(
      api.calls.some(
        (c) =>
          c.method === "DELETE" && c.path === `${BASE}/files/data/kitchen.csv`,
      ),
    ).toBe(true);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ path: "data" });
    });
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Preview data/kitchen.csv" }),
      ).not.toBeInTheDocument();
    });
  });

  it("deletes a folder from the table", async () => {
    const { api } = withFiles(SMALL);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    await userEvent.click(
      within(await folderTable()).getByRole("button", { name: "Delete data" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete entry" });
    expect(dialog).toHaveTextContent("A folder goes with all its content.");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete" }),
    );
    expect(
      api.calls.some(
        (c) => c.method === "DELETE" && c.path === `${BASE}/files/data`,
      ),
    ).toBe(true);
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Open data" }),
      ).not.toBeInTheDocument();
    });
  });

  it("clears the workspace after a confirmation", async () => {
    const { api } = withFiles(SMALL);
    const { router } = renderApp(`/agents/${AGENT_ID}/workspace?path=data`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Clear workspace" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Clear workspace" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Clear" }),
    );
    expect(
      api.calls.some((c) => c.method === "DELETE" && c.path === BASE),
    ).toBe(true);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(
      await screen.findByText("The workspace is empty."),
    ).toBeInTheDocument();
  });

  it("shows an empty workspace and the group-off note", async () => {
    withFiles([], false);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    expect(
      await screen.findByText("The workspace is empty."),
    ).toBeInTheDocument();
    expect(await screen.findByRole("note")).toHaveTextContent(
      "workspace tool group of this agent is off",
    );
    expect(
      screen.getByRole("button", { name: "Clear workspace" }),
    ).toBeDisabled();
  });
});

describe("workspace explorer: review fixes", () => {
  it("never opens or deletes an entry that the routes cannot name", async () => {
    withFiles([
      { path: "bad:name.txt", content: "x" },
      { path: "ok.txt", content: "y" },
    ]);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    const table = await folderTable();
    expect(
      within(table).queryByRole("button", { name: "Preview bad:name.txt" }),
    ).not.toBeInTheDocument();
    expect(
      within(table).getByRole("button", { name: "Delete bad:name.txt" }),
    ).toBeDisabled();
    expect(
      within(table).getByText(/cannot open or delete bad:name.txt/),
    ).toBeInTheDocument();
    expect(
      within(table).getByRole("button", { name: "Delete ok.txt" }),
    ).toBeEnabled();
  });

  it("says when a walk stopped at the entry limit", async () => {
    withFiles(SMALL, true, {
      listing_truncated: true,
      totals_truncated: true,
      used_partial: true,
    });
    renderApp(`/agents/${AGENT_ID}/workspace`);
    await folderTable();
    expect(screen.getByRole("note")).toHaveTextContent(
      "more entries than the entry limit",
    );
    expect(
      screen.getByText(/folder sizes and entry counts are the least values/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/the space in use is the least value/),
    ).toBeInTheDocument();
  });

  it("caps quote nesting and stays fast on hostile Markdown", async () => {
    const deep = `${">".repeat(60)} deep`;
    const hostile = `${"[".repeat(20000)}\n\n${"*a".repeat(10000)}\n\n${"|-".repeat(10000)}`;
    withFiles([{ path: "x.md", content: `${deep}\n\n${hostile}` }]);
    const start = performance.now();
    renderApp(`/agents/${AGENT_ID}/workspace?file=x.md`);
    const region = await screen.findByRole("region", {
      name: "Preview of x.md",
    });
    await waitFor(() => {
      expect(region.querySelector(".ws-md")).not.toBeNull();
    });
    // Loose bound for a loaded host. The test time limit (30 s in vite.config.ts) is above
    // it, so a slow render fails here with its time.
    expect(performance.now() - start).toBeLessThan(5000);
    expect(region.querySelectorAll("blockquote").length).toBeLessThanOrEqual(
      10,
    );
    expect(region.querySelector("blockquote pre")).not.toBeNull();
  });

  it("shows large Markdown as plain text", async () => {
    withFiles([{ path: "big.md", content: `# Big\n${"x".repeat(70000)}` }]);
    renderApp(`/agents/${AGENT_ID}/workspace?file=big.md`);
    const region = await screen.findByRole("region", {
      name: "Preview of big.md",
    });
    expect(
      await within(region).findByText(/too large to format as Markdown/),
    ).toBeInTheDocument();
    expect(within(region).queryByRole("heading", { name: "Big" })).toBeNull();
  });
});

describe("workspace CSV parser", () => {
  it("keeps at most 200 columns of a row", () => {
    const wide = Array.from({ length: 250 }, (_, i) => `c${i}`).join(",");
    const table = parseCsv(`${wide}\n1,2\n`, 10);
    expect(table.rows[0]).toHaveLength(200);
    expect(table.rows[1]).toEqual(["1", "2"]);
    expect(table.wide).toBe(true);
  });

  it("handles quotes, commas, line breaks and the cap", () => {
    const table = parseCsv(
      'a,b\n"x, y","say ""hi"""\r\n"multi\nline",2\n3,4',
      3,
    );
    expect(table.rows).toEqual([
      ["a", "b"],
      ["x, y", 'say "hi"'],
      ["multi\nline", "2"],
    ]);
    expect(table.more).toBe(true);
    expect(parseCsv("a,b\n1,2", 10)).toEqual({
      rows: [
        ["a", "b"],
        ["1", "2"],
      ],
      more: false,
      wide: false,
    });
  });
});
