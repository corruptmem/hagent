import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeApi } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { settingsBody } from "../test/settings";

const day = (
  day: string,
  provider_usd: number | null,
  recorded_usd: number,
) => ({
  day,
  provider_usd,
  recorded_usd,
  since: provider_usd === null ? null : `${day}T00:00:01+00:00`,
  until: provider_usd === null ? null : `${day}T09:15:00+00:00`,
  differs: provider_usd !== null && provider_usd - recorded_usd > 1,
});

const SPEND = {
  since: "2026-12-01",
  threshold_usd: 1,
  providers: [
    {
      provider: "openai",
      compared: false,
      days: [day("2026-12-07", null, 0.5)],
    },
    {
      provider: "openrouter",
      compared: true,
      days: [
        day("2026-12-05", null, 0.25),
        day("2026-12-06", 2, 1.25),
        day("2026-12-07", 3, 1.5),
      ],
    },
  ],
};

function api() {
  return fakeApi((call) => {
    const { method } = call;
    const path = call.path.split("?")[0];
    if (method !== "GET") return undefined;
    if (path === "/api/usage/providers") return { status: 200, body: SPEND };
    if (path === "/api/settings") {
      return {
        status: 200,
        body: settingsBody({ defaults: { spend_difference_usd: 1 } }),
      };
    }
    return undefined;
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the provider spend", () => {
  it("shows both numbers of each day, and reads them when it opens", async () => {
    const { calls } = api();
    renderApp("/settings/general/providers");
    const summary = await screen.findByText("Provider spend by day");
    const reads = () =>
      calls.filter((c) => c.path.startsWith("/api/usage/providers?"));
    expect(reads()).toHaveLength(0);
    await userEvent.click(summary);
    const table = await screen.findByRole("table", {
      name: "Provider spend by day",
    });
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) =>
        within(row)
          .getAllByRole("cell")
          .map((cell) => cell.textContent.replace(/\s+/g, " ").trim()),
      );
    expect(rows).toEqual([
      ["2026-12-07", "OpenAI", "not compared", "$0.50"],
      [
        expect.stringMatching(/^2026-12-07.+ to .+$/),
        "OpenRouter",
        "$3.00 higher",
        "$1.50",
      ],
      [
        expect.stringMatching(/^2026-12-06.+ to .+$/),
        "OpenRouter",
        "$2.00",
        "$1.25",
      ],
      ["2026-12-05", "OpenRouter", "no data", "$0.25"],
    ]);
    expect(reads()).toHaveLength(1);
  });
});
