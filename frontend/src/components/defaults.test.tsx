import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { DefaultsProvider, FormSection } from "./defaults";
import { changesUnder, sameValue } from "./defaultsContext";
import { Checkbox, Field } from "./fields";

/** A plain number control for the test form. */
function NumberInput({
  path,
  value,
  onChange,
}: {
  path: string;
  value: number;
  onChange: (value: number) => void;
}) {
  return (
    <input
      id={path}
      data-path={path}
      aria-describedby={`${path}-help`}
      type="number"
      value={value}
      onChange={(e) => {
        onChange(Number(e.target.value));
      }}
    />
  );
}

const DEFAULTS = { limits: { count: 5, size: 10 }, on: false };

function Form({
  apply,
  initial = { limits: { count: 7, size: 10 }, on: true },
}: {
  apply?: (paths: string[], next: unknown) => void;
  initial?: typeof DEFAULTS;
}) {
  const [values, setValues] = useState(initial);
  return (
    <DefaultsProvider
      source={{
        values,
        defaults: DEFAULTS,
        apply: (paths, next) => {
          apply?.(paths, next);
          setValues(next as typeof DEFAULTS);
        },
        note: "Undo note.",
      }}
    >
      <FormSection legend="Limits" paths={["limits", "on"]}>
        <Field path="limits.count" label="Count" help="How many.">
          <NumberInput
            path="limits.count"
            value={values.limits.count}
            onChange={(count) => {
              setValues({ ...values, limits: { ...values.limits, count } });
            }}
          />
        </Field>
        <Field path="limits.size" label="Size">
          <NumberInput
            path="limits.size"
            value={values.limits.size}
            onChange={(size) => {
              setValues({ ...values, limits: { ...values.limits, size } });
            }}
          />
        </Field>
        <Checkbox
          path="on"
          label="Turned on"
          value={values.on}
          onChange={(on) => {
            setValues({ ...values, on });
          }}
        />
      </FormSection>
    </DefaultsProvider>
  );
}

describe("modified marks and resets", () => {
  it("marks only the fields that differ and shows each default", () => {
    render(<Form />);
    expect(screen.getAllByText("Modified")).toHaveLength(2);
    // The help text is in the toggletip; the description keeps it.
    expect(screen.getByLabelText("Count")).toHaveAccessibleDescription(
      "How many. Default: 5.",
    );
    expect(screen.getByText("Default: 10.")).toBeInTheDocument();
    expect(screen.getByText("Default: off.")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Reset Count to default" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Reset Size to default" }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "Reset Turned on to default" }),
    ).toBeInTheDocument();
  });

  it("resets one field with the keyboard after a confirmation", async () => {
    const apply = vi.fn();
    render(<Form apply={apply} />);
    const user = userEvent.setup();
    const reset = screen.getByRole("button", {
      name: "Reset Count to default",
    });
    // The reset button is in the tab order.
    while (document.activeElement !== reset) await user.tab();
    await user.keyboard("{Enter}");
    const dialog = screen.getByRole("dialog", {
      name: "Reset Count to default",
    });
    const changes = within(dialog).getByRole("list", { name: "Changes" });
    expect(changes).toHaveTextContent("limits.count: 7 → 5");
    expect(dialog).toHaveTextContent("Undo note.");
    expect(apply).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Reset" }));
    expect(apply).toHaveBeenCalledWith(["limits.count"], {
      limits: { count: 5, size: 10 },
      on: true,
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getAllByText("Modified")).toHaveLength(1);
  });

  it("cancel leaves the values", async () => {
    const apply = vi.fn();
    render(<Form apply={apply} />);
    await userEvent.click(
      screen.getByRole("button", { name: "Reset Turned on to default" }),
    );
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(apply).not.toHaveBeenCalled();
  });

  it("resets a section", async () => {
    const apply = vi.fn();
    render(<Form apply={apply} />);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Reset the section Limits to default",
      }),
    );
    const dialog = screen.getByRole("dialog");
    const items = within(dialog).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      "limits.count: 7 → 5",
      "on: on → off",
    ]);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Reset" }),
    );
    expect(apply).toHaveBeenCalledWith(["limits", "on"], DEFAULTS);
    expect(screen.queryByText("Modified")).toBeNull();
    expect(
      screen.queryByRole("button", { name: /Reset the section/ }),
    ).toBeNull();
  });

  it("shows no mark outside a provider", () => {
    render(
      <Field path="x" label="X">
        <input id="x" />
      </Field>,
    );
    expect(screen.queryByText("Modified")).toBeNull();
    expect(screen.queryByText(/Default:/)).toBeNull();
  });

  it("compares JSON values deeply", () => {
    expect(sameValue({ a: [1, { b: 2 }] }, { a: [1, { b: 2 }] })).toBe(true);
    expect(sameValue({ a: 1, b: 2 }, { b: 2, a: 1 })).toBe(true);
    expect(sameValue([1], [1, 2])).toBe(false);
    expect(sameValue(null, {})).toBe(false);
    expect(
      changesUnder({ a: { b: 1, c: 2 } }, { a: { b: 1, c: 3 } }, ["a"]),
    ).toEqual([{ path: "a.c", old: 2, new: 3 }]);
  });
});
