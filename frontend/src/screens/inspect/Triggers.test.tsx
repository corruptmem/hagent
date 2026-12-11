import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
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

  // One view for each harness: the chat view of a code or a pipeline agent.
  // The /subscriptions panel of a machine agent says it too
  // (machinePermissionPanels.test.tsx, TASK-210.28).
  it.each(["code", "pipeline"])(
    "says why a trigger of a %s agent got no event, and what to do",
    async (kind) => {
      const event = (id: string, detail: string | null, entity?: string) => ({
        id,
        agent_id: AGENT_ID,
        declared_id: id,
        type: "event",
        deliver: "code",
        instructions: null,
        spec: { type: "event", event_type: "test_event" },
        enabled: true,
        next_due_at: null,
        run_at: null,
        created_at: "2026-11-15T00:00:00+00:00",
        updated_at: "2026-11-15T00:00:00+00:00",
        last_run: null,
        last_event: {
          event_type: entity ? "state_changed" : "test_event",
          entity_id: entity ?? null,
          origin: "external",
          received_at: "2026-11-15T10:00:00+00:00",
          outcome: "denied",
          detail,
          invocation_id: null,
        },
      });
      fakeApi((call) => {
        if (call.path === `/api/agents/${AGENT_ID}`) {
          const agent = makeAgent();
          return {
            status: 200,
            body: { ...agent, definition: { ...agent.definition, kind } },
          };
        }
        return call.path.startsWith("/api/inspect/triggers")
          ? {
              status: 200,
              body: {
                items: [
                  event("ha", "ha_refused: not allowed\u202e for you"),
                  event("scope", "out_of_scope", "light.test_lamp"),
                  event("registry", "registry_unavailable", "light.test_lamp"),
                  event("other", "a_new_code", "light.test_lamp"),
                ],
                runs: [],
                events: [],
              },
            }
          : undefined;
      });
      renderApp(`/agents/${AGENT_ID}/chat?view=triggers`);
      const table = await screen.findByRole("table", { name: "Triggers" });
      const [ha, scope, registry, other] = within(table)
        .getAllByRole("row")
        .slice(1);
      expect(ha).toHaveTextContent(
        "Home Assistant refused the event type test_event",
      );
      expect(ha).toHaveTextContent("Reason: not allowed⟨U+202E⟩ for you");
      expect(ha).toHaveTextContent("Ask the agent to use another event type.");
      expect(ha).not.toHaveTextContent(/scope|ha_refused|denied/);
      expect(scope).toHaveTextContent(
        "The scope of the agent does not permit this event (light.test_lamp)",
      );
      expect(scope).toHaveTextContent("Reason: an entity is outside the scope");
      expect(scope).toHaveTextContent(
        "Give the agent more Home Assistant scope",
      );
      expect(scope).not.toHaveTextContent("refused");
      // The app did not know the registry: the scope is not the cause.
      expect(registry).toHaveTextContent("The app could not check the scope");
      expect(registry).toHaveTextContent("Check the connection");
      expect(other).toHaveTextContent("Reason: a_new_code");
    },
  );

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
