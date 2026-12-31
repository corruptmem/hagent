/** The keys of the chat composer (TASK-183). */
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { NOTES } from "../../help";
import { ChatComposer } from "./ChatComposer";

const COMMANDS = [{ name: "goal", help: "The goal", view: "goal" }];

function Box({
  onSubmit,
  disabled = false,
  pending = false,
}: {
  onSubmit: () => void;
  disabled?: boolean;
  pending?: boolean;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState("");
  return (
    <ChatComposer
      boxRef={ref}
      text={text}
      setText={setText}
      commands={COMMANDS}
      disabled={disabled}
      pending={pending}
      error={null}
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
      }}
      onCommand={() => undefined}
    />
  );
}

/** A touch device with no mouse: the touch query matches. */
function touchDevice() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(hover: none) and (pointer: coarse)",
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

describe("composer keys", () => {
  it("sends with Enter", async () => {
    const onSubmit = vi.fn();
    render(<Box onSubmit={onSubmit} />);
    const box = screen.getByLabelText("Message");
    await userEvent.type(box, "Hello{Enter}");
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(box).toHaveValue("Hello");
    expect(box).toHaveAccessibleDescription(NOTES.chatComposer);
    expect(screen.getByRole("button", { name: "Send" })).toHaveAttribute(
      "title",
      "Send (Enter)",
    );
  });

  it("starts a new line with Shift+Enter and does not send", async () => {
    const onSubmit = vi.fn();
    render(<Box onSubmit={onSubmit} />);
    const box = screen.getByLabelText("Message");
    await userEvent.type(box, "One{Shift>}{Enter}{/Shift}Two");
    expect(onSubmit).not.toHaveBeenCalled();
    expect(box).toHaveValue("One\nTwo");
  });

  it("does not send while an input method composes a word", () => {
    const onSubmit = vi.fn();
    render(<Box onSubmit={onSubmit} />);
    const box = screen.getByLabelText("Message");
    fireEvent.change(box, { target: { value: "にほん" } });
    // Chrome and Firefox: isComposing is true.
    const keep = fireEvent.keyDown(box, { key: "Enter", isComposing: true });
    // Safari: the composition ended, but keyCode is 229.
    const keepSafari = fireEvent.keyDown(box, { key: "Enter", keyCode: 229 });
    expect(keep).toBe(true);
    expect(keepSafari).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("keeps Enter as a new line on a touch device with no mouse", async () => {
    touchDevice();
    const onSubmit = vi.fn();
    render(<Box onSubmit={onSubmit} />);
    const box = screen.getByLabelText("Message");
    await userEvent.type(box, "One{Enter}Two");
    expect(onSubmit).not.toHaveBeenCalled();
    expect(box).toHaveValue("One\nTwo");
    expect(box).toHaveAccessibleDescription(NOTES.chatComposerTouch);
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });
});
