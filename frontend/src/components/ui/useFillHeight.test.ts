import { afterEach, describe, expect, it } from "vitest";
import { bottomBarHeight } from "./useFillHeight";

/** A navigation bar as the shell renders it, with a given position. */
function addBar(position: string, height: number): HTMLElement {
  const sidebar = document.createElement("nav");
  sidebar.className = "sidebar";
  const bar = document.createElement("div");
  bar.className = "nav-links";
  bar.style.position = position;
  bar.getBoundingClientRect = () => ({ height }) as DOMRect;
  sidebar.append(bar);
  document.body.append(sidebar);
  return sidebar;
}

describe("bottomBarHeight (TASK-106)", () => {
  afterEach(() => {
    document.body.replaceChildren();
  });

  it("gives the height of the fixed bar at phone width", () => {
    addBar("fixed", 57);
    expect(bottomBarHeight()).toBe(57);
  });

  it("gives 0 when the navigation is not a fixed bar", () => {
    addBar("static", 300);
    expect(bottomBarHeight()).toBe(0);
  });

  it("gives 0 without a navigation", () => {
    expect(bottomBarHeight()).toBe(0);
  });
});
