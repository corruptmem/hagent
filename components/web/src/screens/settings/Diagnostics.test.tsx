import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { DIAGNOSTICS, fakeApi } from "../../test/fakeApi";
import { Diagnostics } from "./Diagnostics";

// The Troubleshooting card of the settings (TASK-180, TASK-231.1).

const ok = (body: unknown) => ({ status: 200, body });

async function section() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Diagnostics />
    </QueryClientProvider>,
  );
  return screen.findByRole("region", { name: "Troubleshooting" });
}

describe("Diagnostics", () => {
  it("changes the trace through PATCH", async () => {
    const api = fakeApi((call) =>
      call.method === "PATCH" && call.path === "/api/diagnostics"
        ? ok({
            ...DIAGNOSTICS,
            tracemalloc: {
              ...DIAGNOSTICS.tracemalloc,
              enabled:
                (call.body as { tracemalloc?: boolean }).tracemalloc ?? false,
            },
          })
        : undefined,
    );
    const user = userEvent.setup();
    const box = await section();
    // The loop and database lines are on the System health page now.
    expect(
      within(box).queryByRole("status", { name: "Loop status" }),
    ).toBeNull();
    await user.click(
      await within(box).findByRole("checkbox", { name: /Trace/ }),
    );
    await waitFor(() => {
      const bodies = api.calls
        .filter((c) => c.method === "PATCH")
        .map((c) => c.body);
      expect(bodies).toEqual([{ tracemalloc: true }]);
    });
  });
});
