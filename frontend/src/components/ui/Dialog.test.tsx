import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode, useState } from "react";
import { describe, expect, it } from "vitest";
import { Dialog } from "./Dialog";

function Page() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={() => {
          setOpen(true);
        }}
      >
        Open
      </button>
      {open ? (
        <Dialog
          label="Box"
          onClose={() => {
            setOpen(false);
          }}
        >
          <button type="button">Inside</button>
        </Dialog>
      ) : null}
    </>
  );
}

describe("the focus of a dialog", () => {
  it.each([
    ["the strict mode of React", StrictMode],
    ["the normal mode", "div"],
  ] as const)("goes back to the button in %s", async (_name, Mode) => {
    render(
      <Mode>
        <Page />
      </Mode>,
    );
    const button = screen.getByRole("button", { name: "Open" });
    await userEvent.click(button);
    expect(screen.getByRole("button", { name: "Inside" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(button).toHaveFocus();
  });
});
