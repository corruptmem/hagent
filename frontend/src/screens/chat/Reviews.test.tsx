/** Review rows in the chat timeline and the trace header words (task-59). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import type { ChatMessage, InvocationPath } from "../../api/types";
import { requestReview, reviewWords } from "../inspect/reviewText";
import { EntryView } from "./Entries";

function message(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    type: "turn",
    invocation_id: "9".repeat(32),
    source: "review",
    text: "Check the rooms",
    created_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:00:01Z",
    status: "ok",
    invocation_status: "ok",
    path: "agent_turn",
    fallback_reason: null,
    error: null,
    reply: "Done",
    turn_id: "8".repeat(32),
    stop_reason: null,
    tool_calls: [],
    cost_usd: 0.001,
    peer: null,
    review: null,
    ...change,
  };
}

function withClient(node: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return render(
    <QueryClientProvider client={client}>{node}</QueryClientProvider>,
  );
}

describe("review labels", () => {
  it("reads the review reason of a stored request", () => {
    const manual = { data: { review: { reason: "manual" } } };
    expect(requestReview("review", manual)).toBe("manual");
    expect(requestReview("system", manual)).toBe("manual");
    expect(requestReview("review", {})).toBe("wake_up");
    // Only the app writes data.review: other sources never count.
    expect(requestReview("invoke", manual)).toBeNull();
    // A schedule needs the mark of the scheduler.
    expect(requestReview("schedule", manual)).toBeNull();
    expect(
      requestReview("schedule", {
        caller: { review: "schedule" },
        data: { review: { reason: "schedule" } },
      }),
    ).toBe("schedule");
    expect(reviewWords("wake_up")).toBe("wake-up");
    // TASK-160: a trigger that delivers to the conversation.
    const trigger = { data: { review: { reason: "trigger" } } };
    expect(requestReview("review", trigger)).toBe("trigger");
    expect(reviewWords("trigger")).toBe("trigger (conversation)");
    expect(reviewWords("manual")).toBe("review (manual)");
    expect(reviewWords(null)).toBeNull();
  });

  it("labels an old review row with its real reason", () => {
    withClient(
      <EntryView entry={message({ review: "instructions_changed" })} />,
    );
    expect(
      screen.getByText("Review (instructions changed)"),
    ).toBeInTheDocument();
  });

  it("shows the trigger card of a conversation trigger of a pipeline agent", async () => {
    withClient(
      <EntryView
        entry={message({
          review: "trigger",
          text: "This is a review turn. A trigger fired.",
          trigger: {
            id: "morning",
            type: "time",
            deliver: "conversation",
            due_at: "2026-01-01T07:00:00Z",
            note: "Check the heating",
            data: { room: "hall" },
          },
        })}
      />,
    );
    // The row names the trigger, not the first line of the request.
    expect(screen.getByText("morning")).toBeInTheDocument();
    await userEvent.click(screen.getByText("morning"));
    const card = await screen.findByTestId("trigger-card");
    expect(card).toHaveTextContent("Trigger morning");
    expect(card).toHaveTextContent("Check the heating");
    expect(card).toHaveTextContent('"room":"hall"');
  });

  it("shows no trigger card for another review", () => {
    withClient(<EntryView entry={message({ review: "manual" })} />);
    expect(screen.queryByTestId("trigger-card")).toBeNull();
  });

  it("labels the wake-up and the app source", () => {
    withClient(<EntryView entry={message({ review: "wake_up" })} />);
    expect(screen.getByText("Wake-up")).toBeInTheDocument();
  });

  it("labels a system row without a reason as the app", () => {
    withClient(<EntryView entry={message({ source: "system" })} />);
    expect(screen.getByText("App")).toBeInTheDocument();
  });

  it.each([
    ["machine", "Answered by the machine"],
    ["rule", "Answered by a rule"],
    ["agent_turn", "Agent turn"],
  ] as [InvocationPath, string][])(
    "names what answered a row of path %s",
    async (path, words) => {
      // TASK-210.10 (9e): a machine agent has no model turn.
      withClient(
        <EntryView
          entry={message({ source: "schedule", path, review: null })}
        />,
      );
      await userEvent.click(screen.getByText("Check the rooms"));
      expect(await screen.findByText(words)).toBeInTheDocument();
    },
  );
});
