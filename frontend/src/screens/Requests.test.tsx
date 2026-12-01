import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { ChangeRequest, ChangeRequestWithPreview } from "../api/requests";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import type { Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

// The change requests of a code agent (TASK-66.9.1).

const BASE = `/api/agents/${AGENT_ID}/requests`;
const CORE_ID = "a".repeat(32);
const OPERATOR_ID = "b".repeat(32);
const CORE_TEXT =
  'reason = "Turns run out."\n\n[turns]\nerror_turns_per_day = 100\n';

function codeAgent() {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function request(
  id: string,
  changes: Partial<ChangeRequest> = {},
): ChangeRequest {
  return {
    id,
    agent_id: AGENT_ID,
    kind: "core",
    path: "requests/core.toml",
    status: "pending",
    commit: "c".repeat(40),
    text: CORE_TEXT,
    edited: null,
    reason: "Turns run out.",
    base_version: 1,
    result_version: null,
    note: null,
    error: null,
    detail: {},
    created_at: "2026-11-30T10:00:00+00:00",
    updated_at: "2026-11-30T10:00:00+00:00",
    decided_at: null,
    decision_commit: null,
    ...changes,
  };
}

const CORE: ChangeRequestWithPreview = {
  ...request(CORE_ID),
  preview: {
    version: 3,
    changes: [{ path: "turns.error_turns_per_day", old: 12, new: 100 }],
  },
};
const OPERATOR: ChangeRequestWithPreview = {
  ...request(OPERATOR_ID, {
    kind: "operator",
    path: "requests/OPERATOR.md",
    text: "Reason: a rule\nOld rule.\nNew rule.\n",
    reason: "a rule",
  }),
  preview: {
    version: 3,
    old_text: "Old rule.",
    new_text: "Old rule.\nNew rule.",
    diff: [
      "--- OPERATOR.md (current)",
      "+++ OPERATOR.md (request)",
      "@@ -1 +1,2 @@",
      " Old rule.",
      "+New rule.",
    ],
  },
};

function withRequests(options: { agent?: unknown } = {}) {
  let core = CORE;
  return fakeApi((call: Call) => {
    if (call.path === `/api/agents/${AGENT_ID}`) {
      return { status: 200, body: options.agent ?? codeAgent() };
    }
    if (call.method === "GET" && call.path === BASE) {
      return {
        status: 200,
        body: { requests: [CORE, OPERATOR], pending: 2 },
      };
    }
    if (call.method === "GET" && call.path === `${BASE}/${CORE_ID}`) {
      return { status: 200, body: core };
    }
    if (call.method === "GET" && call.path === `${BASE}/${OPERATOR_ID}`) {
      return { status: 200, body: OPERATOR };
    }
    if (call.method === "PUT" && call.path === `${BASE}/${CORE_ID}`) {
      core = { ...CORE, edited: (call.body as { text: string }).text };
      return { status: 200, body: core };
    }
    if (call.path === `${BASE}/${CORE_ID}/approve`) {
      return {
        status: 200,
        body: request(CORE_ID, { status: "approved", result_version: 4 }),
      };
    }
    if (call.path === `${BASE}/${OPERATOR_ID}/reject`) {
      return {
        status: 200,
        body: request(OPERATOR_ID, { status: "rejected" }),
      };
    }
    return undefined;
  });
}

const PACKAGES_ID = "d".repeat(32);
const PACKAGES: ChangeRequestWithPreview = {
  ...request(PACKAGES_ID, {
    kind: "packages",
    path: "requests/packages.toml",
    status: "applying",
    text: '[[package]]\nname = "rich"\nreason = "tables"\n',
    reason: "tables",
    detail: {
      lock_diff: {
        added: [{ name: "rich", version: "13.9.0" }],
        removed: [],
        changed: [{ name: "numpy", old: "2.0.0", new: "2.1.3" }],
      },
    },
  }),
  preview: null,
};

const APPLIED_ID = "e".repeat(32);
const APPLIED: ChangeRequestWithPreview = {
  ...request(APPLIED_ID, {
    kind: "packages",
    path: "requests/packages.toml",
    status: "approved",
    text: '[[package]]\nname = "rich"\nreason = "tables"\n',
    reason: "tables",
    note: "Applied without approval: the package policy allows it.",
    detail: {
      lock_diff: {
        added: [{ name: "rich", version: "13.9.0" }],
        removed: [],
        changed: [],
      },
      previous: { rich: null },
    },
  }),
  preview: null,
};

describe("requests tab", () => {
  it("revokes an applied package request", async () => {
    const { calls } = fakeApi((call: Call) => {
      if (call.path === `/api/agents/${AGENT_ID}`) {
        return { status: 200, body: codeAgent() };
      }
      if (call.path === BASE) {
        return { status: 200, body: { requests: [APPLIED], pending: 0 } };
      }
      if (call.path === `${BASE}/${APPLIED_ID}`) {
        return { status: 200, body: APPLIED };
      }
      if (call.path === `${BASE}/${APPLIED_ID}/revoke`) {
        return { status: 202, body: { ...APPLIED, status: "applying" } };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/requests?request=${APPLIED_ID}`);
    await screen.findByRole("table", { name: "Lock change" });
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("/revoke"))).toBe(true);
    });
  });

  it("shows the lock change of a package request that applies", async () => {
    fakeApi((call: Call) => {
      if (call.path === `/api/agents/${AGENT_ID}`) {
        return { status: 200, body: codeAgent() };
      }
      if (call.path === BASE) {
        return { status: 200, body: { requests: [PACKAGES], pending: 0 } };
      }
      if (call.path === `${BASE}/${PACKAGES_ID}`) {
        return { status: 200, body: PACKAGES };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/requests?request=${PACKAGES_ID}`);
    const table = await screen.findByRole("table", { name: "Lock change" });
    expect(within(table).getByText("13.9.0")).toBeInTheDocument();
    expect(within(table).getByText("2.1.3")).toBeInTheDocument();
    expect(screen.getByRole("status")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("shows the tab only for a code agent", async () => {
    withRequests({ agent: makeAgent() });
    renderApp(`/agents/${AGENT_ID}/invocations`);
    await screen.findByRole("link", { name: "Invocations" });
    expect(screen.queryByRole("link", { name: "Requests" })).toBeNull();
  });

  it("lists the requests and shows the field change of a core request", async () => {
    withRequests();
    const { router } = renderApp(`/agents/${AGENT_ID}/requests`);
    const table = await screen.findByRole("table", {
      name: "Change requests",
    });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(screen.getByText("2 pending")).toBeInTheDocument();
    await userEvent.click(
      within(table).getByRole("button", { name: "requests/core.toml" }),
    );
    expect(router.state.location.search).toEqual({ request: CORE_ID });
    const change = await screen.findByRole("table", { name: "Change" });
    expect(
      within(change).getByText("turns.error_turns_per_day"),
    ).toBeInTheDocument();
    expect(within(change).getByText("12")).toBeInTheDocument();
    expect(within(change).getByText("100")).toBeInTheDocument();
  });

  it("saves an edit, then approves with the preview version", async () => {
    const { calls } = withRequests();
    renderApp(`/agents/${AGENT_ID}/requests?request=${CORE_ID}`);
    const text = await screen.findByLabelText("Request text");
    const approve = screen.getByRole("button", { name: "Approve" });
    await userEvent.clear(text);
    await userEvent.type(text, 'reason = "x"');
    // An unsaved edit blocks the approval.
    expect(approve).toBeDisabled();
    await userEvent.click(
      screen.getByRole("button", { name: "Save the edit" }),
    );
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.body).toEqual({ text: 'reason = "x"' });
    await userEvent.type(screen.getByLabelText("Note to the agent"), "Fine.");
    await waitFor(() => {
      expect(approve).toBeEnabled();
    });
  });

  it("approves a request with the version of the preview", async () => {
    const { calls } = withRequests();
    renderApp(`/agents/${AGENT_ID}/requests?request=${CORE_ID}`);
    await screen.findByLabelText("Request text");
    await userEvent.type(screen.getByLabelText("Note to the agent"), "Fine.");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("/approve"))).toBe(true);
    });
    const post = calls.find((c) => c.path.endsWith("/approve"));
    expect(post?.body).toEqual({ base_version: 3, note: "Fine." });
  });

  it("shows the text diff of an OPERATOR.md request and rejects it", async () => {
    const { calls } = withRequests();
    renderApp(`/agents/${AGENT_ID}/requests?request=${OPERATOR_ID}`);
    const diff = await screen.findByLabelText("Diff of OPERATOR.md");
    const added = [...diff.querySelectorAll("span")].find(
      (s) => s.textContent === "+New rule.\n",
    );
    expect(added).toHaveClass("new");
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("/reject"))).toBe(true);
    });
  });
});
