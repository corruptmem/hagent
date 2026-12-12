import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  CodeChanges,
  CodeCommit,
  CodeCommitSummary,
  CodeFile,
  CodeFolder,
  CodeLog,
  CodeStorage,
} from "../api/code";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import type { Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

// The read-only repository view of a code agent (TASK-66.13.1).

const BASE = `/api/agents/${AGENT_ID}/code`;
const SHA = "c".repeat(40);
const PARENT = "d".repeat(40);

function codeAgent() {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function folder(path: string, entries: CodeFolder["entries"]): CodeFolder {
  return {
    path,
    entries,
    count: entries.length,
    offset: 0,
    limit: 200,
    truncated: false,
    next_offset: null,
    listing_truncated: false,
  };
}

const ROOT = folder("", [
  { name: "src", path: "src", kind: "dir", size: 0, entries: 1 },
  { name: "AGENTS.md", path: "AGENTS.md", kind: "file", size: 12 },
  { name: "logo.png", path: "logo.png", kind: "file", size: 3 },
  {
    name: "out",
    path: "out",
    kind: "symlink",
    size: 0,
    target: null,
    outside: true,
  },
]);
const SRC = folder("src", [
  { name: "main.py", path: "src/main.py", kind: "file", size: 20 },
]);
const FILES: Record<string, CodeFile> = {
  "AGENTS.md": {
    path: "AGENTS.md",
    kind: "file",
    size: 12,
    content: "# Rules\nBe kind\n",
  },
  "logo.png": { path: "logo.png", kind: "file", size: 3, binary: true },
  "src/main.py": {
    path: "src/main.py",
    kind: "file",
    size: 20,
    content: "def handle():\n    pass\n",
  },
  "notes.txt": {
    path: "notes.txt",
    kind: "file",
    size: 12,
    content: "def not code\n",
  },
  "big.py": {
    path: "big.py",
    kind: "file",
    size: 100_004,
    content: "def f():\n" + "#".repeat(100_000),
  },
  "page.html": {
    path: "page.html",
    kind: "file",
    size: 40,
    content: '<script>alert(1)</script>\n<img src=x onerror="x()">\n',
  },
};
const NEWEST: CodeCommitSummary = {
  id: SHA,
  time: "2026-11-28T10:00:00+00:00",
  author: { name: "agent", email: "agent@hagent.invalid" },
  subject: "Fix the handler",
  message: "Fix the handler\n\nMore text.",
};
const LOG: CodeLog = {
  commits: [
    NEWEST,
    {
      id: PARENT,
      time: "2026-11-27T10:00:00+00:00",
      author: { name: "app", email: "app@hagent.invalid" },
      subject: "Create the repository",
      message: "Create the repository",
    },
  ],
  skip: 0,
  limit: 50,
  next_skip: null,
};
const COMMIT: CodeCommit = {
  ...NEWEST,
  parents: [PARENT],
  files: [{ status: "M", path: "src/main.py" }],
  diff: "diff --git a/src/main.py b/src/main.py\n--- a/src/main.py\n+++ b/src/main.py\n@@ -1,2 +1,2 @@\n def handle():\n-    pass\n+    return 1\n",
  truncated: false,
};
const CHANGES: CodeChanges = {
  head: SHA,
  dirty: true,
  files: [{ status: "A", path: "src/extra.py" }],
  refused: [{ path: "src/link", reason: "symlink" }],
  diff: "+X = 1\n",
  truncated: false,
};

const STORAGE: CodeStorage = {
  git_bytes: 2_500_000,
  warning_bytes: 512 * 1024 * 1024,
  warning: false,
  repack: {
    time: "2026-11-28T03:00:00+00:00",
    head: SHA,
    before_bytes: 9_000_000,
    after_bytes: 2_500_000,
    error: null,
  },
};

function withRepo(
  options: {
    agent?: unknown;
    changes?: CodeChanges;
    storage?: CodeStorage;
    error?: boolean;
  } = {},
) {
  return fakeApi((call: Call) => {
    if (call.path === `/api/agents/${AGENT_ID}`) {
      return { status: 200, body: options.agent ?? codeAgent() };
    }
    if (!call.path.startsWith(BASE)) return undefined;
    if (options.error) {
      return {
        status: 409,
        body: {
          error: {
            code: "code_agents_off",
            message: "the setting code_agents is off",
          },
        },
      };
    }
    const url = new URL(`http://x${call.path}`);
    const rest = url.pathname.slice(BASE.length);
    const path = url.searchParams.get("path") ?? "";
    if (rest === "/folder") {
      return { status: 200, body: path === "src" ? SRC : ROOT };
    }
    if (rest === "/file") {
      const file = FILES[path];
      return file
        ? { status: 200, body: file }
        : {
            status: 404,
            body: { error: { code: "not_found", message: "no" } },
          };
    }
    if (rest === "/commits") return { status: 200, body: LOG };
    if (rest === `/commits/${SHA}`) return { status: 200, body: COMMIT };
    if (rest === "/storage") {
      return { status: 200, body: options.storage ?? STORAGE };
    }
    if (rest === "/changes") {
      return { status: 200, body: options.changes ?? CHANGES };
    }
    return undefined;
  });
}

/** The class of the diff line with the text `text`. */
function lineClass(diff: HTMLElement, text: string): string | undefined {
  const spans = [...diff.querySelectorAll("span")];
  return spans.find((s) => s.textContent === `${text}\n`)?.className;
}

describe("code view: tabs", () => {
  it("shows the workspace below the Code tab of a pipeline agent", async () => {
    withRepo({ agent: makeAgent() });
    renderApp(`/agents/${AGENT_ID}/workspace`);
    const nav = await screen.findByRole("navigation", { name: "Pipeline" });
    expect(
      within(nav).getByRole("link", { name: "Workspace" }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("replaces the workspace with the Code tab for a code agent", async () => {
    const { calls } = withRepo();
    const { router } = renderApp(`/agents/${AGENT_ID}/workspace`);
    await screen.findByRole("table", { name: "Folder contents" });
    expect(screen.getByRole("link", { name: "Code" })).toHaveClass("active");
    expect(screen.queryByRole("link", { name: "Workspace" })).toBeNull();
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/code`);
    // No request for the analysis workspace.
    expect(calls.some((c) => c.path.includes("/workspace"))).toBe(false);
  });
});

describe("code view: files", () => {
  it("lists the tree and shows a file with line numbers", async () => {
    withRepo();
    const user = userEvent.setup();
    renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", { name: "Folder contents" });
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("src/");
    expect(rows[1]).toHaveTextContent("1 entry");
    expect(
      within(table).getByText(/points out of the working tree/),
    ).toBeInTheDocument();
    await user.click(within(table).getByRole("button", { name: "Open src" }));
    await user.click(
      await screen.findByRole("button", { name: "View src/main.py" }),
    );
    const content = await screen.findByLabelText("Content of src/main.py");
    expect(content.textContent).toBe("def handle():\n    pass");
    const gutter = content.parentElement?.querySelector(".code-gutter");
    expect(gutter?.textContent).toBe("1\n2");
  });

  it("highlights a known file type and keeps the text and lines", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?file=src/main.py`);
    const content = await screen.findByLabelText("Content of src/main.py");
    await waitFor(() => {
      expect(content.querySelector(".hljs-keyword")).not.toBeNull();
    });
    expect(content.querySelector(".hljs-keyword")?.textContent).toBe("def");
    expect(content.textContent).toBe("def handle():\n    pass");
    const gutter = content.parentElement?.querySelector(".code-gutter");
    expect(gutter?.textContent).toBe("1\n2");
  });

  it("shows markup in a file as text, never as elements", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?file=page.html`);
    const content = await screen.findByLabelText("Content of page.html");
    await waitFor(() => {
      expect(content.querySelector(".hljs-tag")).not.toBeNull();
    });
    expect(content.querySelector("script, img")).toBeNull();
    expect(content.textContent).toBe(
      '<script>alert(1)</script>\n<img src=x onerror="x()">',
    );
  });

  it("keeps an unknown file type plain", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?file=notes.txt`);
    const content = await screen.findByLabelText("Content of notes.txt");
    // A known type in the same test run proves that the chunk loads.
    await import("../components/code/highlighter");
    expect(content.querySelector("span")).toBeNull();
    expect(content.textContent).toBe("def not code");
  });

  it("keeps a file above the limit plain", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?file=big.py`);
    const content = await screen.findByLabelText("Content of big.py");
    await import("../components/code/highlighter");
    expect(content.querySelector("span")).toBeNull();
    expect(content.textContent).toHaveLength(100_009);
  });

  it("marks a binary file", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?file=logo.png`);
    expect(await screen.findByText(/The file is binary/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Content of logo.png")).toBeNull();
  });

  it("shows the error when the app refuses the view", async () => {
    withRepo({ error: true });
    renderApp(`/agents/${AGENT_ID}/code`);
    expect(
      await screen.findByText(
        /the setting code_agents is off \(code_agents_off\)/,
      ),
    ).toBeInTheDocument();
  });
});

describe("code view: one column (TASK-107)", () => {
  it("shows no folder tree", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?path=src`);
    await screen.findByRole("table", { name: "Folder contents" });
    expect(screen.queryByRole("tree")).toBeNull();
    expect(document.querySelector(".ws-tree, .ws-explorer")).toBeNull();
  });

  it("opens a file in place of the folder and goes back out", async () => {
    withRepo();
    const user = userEvent.setup();
    const { router } = renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", { name: "Folder contents" });
    await user.click(within(table).getByRole("button", { name: "Open src" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ path: "src" });
    });
    await user.click(
      await screen.findByRole("button", { name: "View src/main.py" }),
    );
    await screen.findByLabelText("Content of src/main.py");
    // The file replaces the folder list.
    expect(screen.queryByRole("table", { name: "Folder contents" })).toBeNull();
    expect(router.state.location.search).toEqual({
      path: "src",
      file: "src/main.py",
    });
    expect(screen.getByRole("heading", { name: "main.py" })).toHaveFocus();

    // Up returns to the folder of the file.
    await user.click(screen.getByRole("button", { name: "Up to src" }));
    await screen.findByRole("button", { name: "View src/main.py" });
    expect(screen.queryByLabelText("Content of src/main.py")).toBeNull();
    expect(router.state.location.search).toEqual({ path: "src" });
  });

  it("shows breadcrumbs and opens each folder from them", async () => {
    withRepo();
    const user = userEvent.setup();
    const { router } = renderApp(`/agents/${AGENT_ID}/code?file=src/main.py`);
    await screen.findByLabelText("Content of src/main.py");
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumbs" });
    const items = within(crumbs).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      "Repository",
      "src",
      "main.py",
    ]);
    expect(within(crumbs).getByText("main.py")).toHaveAttribute(
      "aria-current",
      "page",
    );
    await user.click(within(crumbs).getByRole("button", { name: "src" }));
    await screen.findByRole("button", { name: "View src/main.py" });
    expect(router.state.location.search).toEqual({ path: "src" });
    const top = screen.getByRole("navigation", { name: "Breadcrumbs" });
    await user.click(within(top).getByRole("button", { name: "Repository" }));
    await screen.findByRole("button", { name: "Open src" });
    expect(router.state.location.search).toEqual({});
  });

  it("follows the browser back and forward buttons", async () => {
    withRepo();
    const user = userEvent.setup();
    const { router } = renderApp(`/agents/${AGENT_ID}/code?path=src`);
    await user.click(
      await screen.findByRole("button", { name: "View src/main.py" }),
    );
    await screen.findByLabelText("Content of src/main.py");
    router.history.back();
    await screen.findByRole("button", { name: "View src/main.py" });
    expect(screen.queryByLabelText("Content of src/main.py")).toBeNull();
    router.history.forward();
    await screen.findByLabelText("Content of src/main.py");
    expect(screen.queryByRole("table", { name: "Folder contents" })).toBeNull();
  });

  it("keeps commits and uncommitted changes reachable", async () => {
    withRepo();
    const user = userEvent.setup();
    renderApp(`/agents/${AGENT_ID}/code?file=src/main.py`);
    await screen.findByLabelText("Content of src/main.py");
    const nav = screen.getByRole("navigation", { name: "Code view" });
    await user.click(within(nav).getByRole("button", { name: "Commits" }));
    await screen.findByRole("table", { name: "Commits" });
    await user.click(
      within(nav).getByRole("button", { name: "Uncommitted changes" }),
    );
    await screen.findByRole("list", { name: "Uncommitted files" });
  });
});

describe("code view: history", () => {
  it("lists the commits and shows the diff of one", async () => {
    withRepo();
    const user = userEvent.setup();
    const { router } = renderApp(`/agents/${AGENT_ID}/code?view=commits`);
    const table = await screen.findByRole("table", { name: "Commits" });
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("Fix the handler");
    expect(rows[2]).toHaveTextContent("Create the repository");
    await user.click(
      within(table).getByRole("button", { name: "Fix the handler" }),
    );
    const diff = await screen.findByLabelText(`Diff of commit ${SHA}`);
    expect(lineClass(diff, "+    return 1")).toBe("new");
    expect(lineClass(diff, "-    pass")).toBe("old");
    expect(lineClass(diff, "+++ b/src/main.py")).toBe("meta");
    expect(lineClass(diff, "@@ -1,2 +1,2 @@")).toBe("hunk");
    expect(
      within(screen.getByRole("list", { name: "Changed files" })).getByText(
        "src/main.py",
      ),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        view: "commits",
        commit: SHA,
      });
    });
  });

  it("shows the uncommitted changes and the refused files", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code?view=changes`);
    const files = await screen.findByRole("list", {
      name: "Uncommitted files",
    });
    expect(files).toHaveTextContent("added");
    expect(files).toHaveTextContent("src/extra.py");
    expect(
      screen.getByRole("list", { name: "Refused files" }),
    ).toHaveTextContent("src/link (symlink)");
    expect(
      lineClass(screen.getByLabelText("Diff against HEAD"), "+X = 1"),
    ).toBe("new");
  });

  it("shows the names only above the cap of changed files", async () => {
    withRepo({
      changes: {
        ...CHANGES,
        refused: [],
        diff: "",
        file_count: 250,
        too_many_files: true,
      },
    });
    renderApp(`/agents/${AGENT_ID}/code?view=changes`);
    expect(
      await screen.findByRole("list", { name: "Uncommitted files" }),
    ).toHaveTextContent("src/extra.py");
    expect(screen.getByRole("note")).toHaveTextContent(
      "The working tree has 250 changed files:",
    );
    expect(screen.queryByLabelText("Diff against HEAD")).toBeNull();
  });

  it("says when the tree is clean", async () => {
    withRepo({
      changes: { head: SHA, dirty: false, files: [], refused: [], diff: "" },
    });
    renderApp(`/agents/${AGENT_ID}/code?view=changes`);
    expect(
      await screen.findByText("The working tree has no uncommitted changes."),
    ).toBeInTheDocument();
  });
});

describe("code view: footer", () => {
  it("shows the git size and the last repack", async () => {
    withRepo();
    renderApp(`/agents/${AGENT_ID}/code`);
    const footer = await screen.findByRole("contentinfo", {
      name: "Repository size",
    });
    await waitFor(() => {
      expect(footer).toHaveTextContent("Git directory: 2.5 MB");
    });
    expect(footer).toHaveTextContent("last repack");
    expect(within(footer).queryByRole("note")).toBeNull();
  });

  it("shows the error of a failed repack", async () => {
    withRepo({
      storage: {
        ...STORAGE,
        repack: {
          time: "2026-11-28T03:00:00+00:00",
          head: SHA,
          before_bytes: 9_000_000,
          after_bytes: null,
          error: "git repack took longer than 120 seconds",
        },
      },
    });
    renderApp(`/agents/${AGENT_ID}/code`);
    const footer = await screen.findByRole("contentinfo", {
      name: "Repository size",
    });
    await waitFor(() => {
      expect(footer).toHaveTextContent("last repack failed");
    });
    expect(footer).toHaveTextContent("git repack took longer than 120 seconds");
  });

  it("shows the failure of the run history backup in one line", async () => {
    withRepo({
      storage: {
        ...STORAGE,
        push: {
          brain_error:
            "git push failed: error: failed to push some refs\nhint: more",
        },
      },
    });
    renderApp(`/agents/${AGENT_ID}/code`);
    const footer = await screen.findByRole("contentinfo", {
      name: "Repository size",
    });
    await waitFor(() => {
      expect(footer).toHaveTextContent("Run history backup failed");
    });
    expect(footer).toHaveTextContent("failed to push some refs");
    expect(footer).not.toHaveTextContent("hint: more");
  });

  it("shows no backup line when the brain push works", async () => {
    withRepo({ storage: { ...STORAGE, push: { brain_error: null } } });
    renderApp(`/agents/${AGENT_ID}/code`);
    const footer = await screen.findByRole("contentinfo", {
      name: "Repository size",
    });
    await waitFor(() => {
      expect(footer).toHaveTextContent("Git directory");
    });
    expect(footer).not.toHaveTextContent("Run history backup failed");
  });

  it("warns above the git size limit", async () => {
    withRepo({
      storage: {
        ...STORAGE,
        git_bytes: 600_000_000,
        warning: true,
        repack: null,
      },
    });
    renderApp(`/agents/${AGENT_ID}/code`);
    const footer = await screen.findByRole("contentinfo", {
      name: "Repository size",
    });
    expect(footer).toHaveTextContent("no repack yet");
    expect(within(footer).getByRole("note")).toHaveTextContent(
      "above the warning limit of 512 MiB",
    );
    expect(within(footer).getByRole("note")).toHaveTextContent(
      "only a change of the history outside the app",
    );
  });
});
