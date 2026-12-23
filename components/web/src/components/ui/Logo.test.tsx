import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import favicon from "../../../public/favicon.svg?raw";
import { Logo } from "./Logo";

/** The geometry and the colours of each shape, with no notation of React. */
function shapes(root: ParentNode): string[][] {
  const names = ["x", "y", "width", "height", "rx", "d", "fill", "stroke"];
  return [...root.querySelectorAll("rect, path")].map((shape) =>
    names.map((name) => shape.getAttribute(name) ?? ""),
  );
}

it("draws the same logo in the top bar and in the browser tab", () => {
  const { container } = render(<Logo />);
  const tab = new DOMParser().parseFromString(favicon, "image/svg+xml");
  expect(shapes(container)).toHaveLength(4);
  expect(shapes(container)).toEqual(shapes(tab));
});
