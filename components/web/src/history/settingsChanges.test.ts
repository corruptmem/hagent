import { describe, expect, it } from "vitest";
import { compareSettings } from "./settingsChanges";

const DEFAULTS = {
  "machine.daily_budget_usd": 2,
  "machine.agent_daily_budget_usd": 0.5,
  "machine.allowed_models": ["*"],
  "machine.egress_refused_networks": [],
  "machine.default_image": "",
  database_warning_mb: 4096,
};

describe("the comparison of two states of the settings", () => {
  it("names each permission that comes back and each one that goes", () => {
    const found = compareSettings(
      {
        "machine.daily_budget_usd": 1,
        "machine.allowed_models": ["openai/*"],
        "machine.egress_refused_networks": ["203.0.113.0/24"],
      },
      {
        "machine.daily_budget_usd": null,
        "machine.allowed_models": ["openai/*", "anthropic/*"],
        "machine.egress_refused_networks": [],
        "machine.agent_daily_budget_usd": 0.1,
      },
      DEFAULTS,
    );

    expect(found.back).toEqual([
      "Agents use the models anthropic/*",
      "Harness budget (USD per day): 1 → Default (2)",
      "Agents reach the network 203.0.113.0/24",
    ]);
    expect(found.gone).toEqual([
      "Default agent budget (USD per day): Default (0.5) → 0.1",
    ]);
  });
});
