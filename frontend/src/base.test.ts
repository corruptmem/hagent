import { describe, expect, it } from "vitest";
import { appUrl, routerBasePath, wsUrl } from "./base";

function setBase(href: string) {
  const base = document.createElement("base");
  base.href = href;
  document.head.prepend(base);
}

describe("base path", () => {
  it("uses the <base> element that the app adds", () => {
    setBase("/some/base/");
    expect(routerBasePath()).toBe("/some/base");
    expect(appUrl("api/agents").pathname).toBe("/some/base/api/agents");
    // A leading slash must not escape the base path.
    expect(appUrl("/api/agents").pathname).toBe("/some/base/api/agents");
    expect(wsUrl("api/events")).toMatch(
      /^ws:\/\/[^/]+\/some\/base\/api\/events$/,
    );
  });

  it("uses the site root without a <base> element", () => {
    expect(routerBasePath()).toBe("");
    expect(appUrl("api/agents").pathname).toBe("/api/agents");
  });
});
