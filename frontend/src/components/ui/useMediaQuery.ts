import { useEffect, useState } from "react";

function matches(query: string): boolean {
  return typeof window.matchMedia === "function"
    ? window.matchMedia(query).matches
    : false;
}

/** True while the media query matches. False when the browser cannot tell. */
export function useMediaQuery(query: string): boolean {
  const [value, setValue] = useState(() => matches(query));
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const list = window.matchMedia(query);
    const update = () => {
      setValue(list.matches);
    };
    update();
    list.addEventListener("change", update);
    return () => {
      list.removeEventListener("change", update);
    };
  }, [query]);
  return value;
}

/** The phone layout of the UI: 720 px wide or less (see styles.css). */
export const PHONE_QUERY = "(max-width: 720px)";
