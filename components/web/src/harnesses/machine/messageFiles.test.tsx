/** TASK-315: the pictures and the other files of a message. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { Files } from "./MessageFiles";

it("shows a picture, opens it large, and tells when it does not load", async () => {
  const { container } = render(
    <Files
      agentId="a1"
      files={[
        { id: "file-1", name: "plot.png", size: 9, content_type: "image/png" },
        {
          id: "file-2",
          name: "x.svg",
          size: 9,
          content_type: "image/svg+xml",
        },
      ]}
    />,
  );
  // An SVG can hold a program: it is a download only.
  expect(container.querySelectorAll("img")).toHaveLength(1);
  expect(screen.getByRole("link", { name: "x.svg" })).toHaveAttribute(
    "download",
  );

  const open = screen.getByRole("button", {
    name: "Open the picture plot.png",
  });
  await userEvent.click(open);
  const large = screen.getByRole("dialog", { name: "plot.png" });
  expect(within(large).getByRole("link", { name: "Download" })).toHaveAttribute(
    "href",
    expect.stringContaining("/machine/files/file-1"),
  );
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(open).toHaveFocus();

  const img = container.querySelector("img");
  if (img) fireEvent.error(img);
  expect(screen.getByText(/does not load/)).toBeVisible();
});
