import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

// The /triggers view of the chat (TASK-160, TASK-161).

describe("triggers", () => {
  it("shows the type, the delivery, the instructions and the times", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/triggers")
        ? {
            status: 200,
            body: {
              items: [
                {
                  id: "s1",
                  agent_id: AGENT_ID,
                  declared_id: null,
                  type: "time",
                  deliver: "conversation",
                  instructions:
                    "Check the rules of the hall against the instructions. " +
                    "Then report what changed since the last check.",
                  spec: { type: "time", cron: "0 * * * *" },
                  enabled: true,
                  next_due_at: "2026-11-15T11:00:00+00:00",
                  run_at: null,
                  created_at: "2026-11-15T00:00:00+00:00",
                  updated_at: "2026-11-15T00:00:00+00:00",
                  last_run: {
                    due_at: "2026-11-15T10:00:00+00:00",
                    at: "2026-11-15T10:00:00+00:00",
                    status: "submitted",
                    invocation_id: null,
                  },
                  last_event: null,
                },
                {
                  id: "b1",
                  agent_id: AGENT_ID,
                  declared_id: "rooms",
                  type: "event",
                  deliver: "code",
                  instructions: null,
                  spec: { type: "event", entity_ids: ["light.test_lamp"] },
                  enabled: false,
                  next_due_at: null,
                  run_at: null,
                  created_at: "2026-11-15T00:00:00+00:00",
                  updated_at: "2026-11-15T00:00:00+00:00",
                  last_run: null,
                  last_event: null,
                },
              ],
              runs: [],
              events: [],
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=triggers`);
    const table = await screen.findByRole("table", { name: "Triggers" });
    // One agent: no agent column.
    expect(
      within(table).queryByRole("columnheader", { name: "Agent" }),
    ).toBeNull();
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("time");
    expect(rows[0]).toHaveTextContent("cron 0 * * * *");
    expect(rows[0]).toHaveTextContent("conversation");
    expect(rows[0]).toHaveTextContent("Check the rules of the hall");
    expect(rows[0]).toHaveTextContent("…");
    expect(rows[0]).toHaveTextContent("submitted");
    expect(rows[1]).toHaveTextContent("rooms");
    expect(rows[1]).toHaveTextContent("event");
    expect(rows[1]).toHaveTextContent("light.test_lamp");
    expect(rows[1]).toHaveTextContent("code");
    expect(rows[1]).toHaveTextContent("never");
    expect(rows[1]).toHaveTextContent("no");
  });

  it("shows an empty list, and the old path goes to the triggers", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/triggers")
        ? { status: 200, body: { items: [], runs: [], events: [] } }
        : undefined,
    );
    const { router } = renderApp(`/agents/${AGENT_ID}/schedules`);
    expect(await screen.findByText("No triggers.")).toBeVisible();
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    expect(router.state.location.search).toEqual({ view: "triggers" });
  });
});
