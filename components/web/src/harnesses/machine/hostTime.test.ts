import { describe, expect, it } from "vitest";
import type { AgentDefinition } from "../../api/types";
import { withHost } from "./hostTime";

const ENDED = "2020-01-01T00:00:00Z";

describe("a host that the operator adds (TASK-293.16)", () => {
  // The app keeps one form of each host (`common/egress_hosts.py`).
  it.each([
    ["A.EXAMPLE:443", "a.example:443"],
    ["a.example.:443", "a.example:443"],
    ["*.A.Example.:443", "*.a.example:443"],
    ["192.0.2.1:80", "192.0.2.1:80"],
    ["[2001:DB8:0:0::1]:443", "[2001:db8::1]:443"],
  ])("opens %s, which the list has as ended", (typed, listed) => {
    const definition = {
      machine: { egress: [listed], egress_ends: { [listed]: ENDED } },
    } as unknown as AgentDefinition;
    expect(withHost(definition, typed, "always").machine).toEqual({
      egress: [listed],
    });
    const { egress, egress_ends } = withHost(definition, typed, "1h").machine;
    expect(egress).toEqual([listed]);
    expect(Object.keys(egress_ends ?? {})).toEqual([listed]);
    expect(egress_ends?.[listed]).not.toBe(ENDED);
  });

  it("leaves a text that is no host to the check of the app", () => {
    const definition = { machine: {} } as unknown as AgentDefinition;
    for (const text of ["no port", "[zz]:443", "http://a.example"])
      expect(withHost(definition, text, "always").machine.egress).toEqual([
        text,
      ]);
  });
});
