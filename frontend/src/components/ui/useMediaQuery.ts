import { createContext, useContext, useEffect, useState } from "react";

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

/**
 * True inside a box that is as narrow as a phone in a wide window: the
 * side panel of the chat views (TASK-183).
 */
export const NarrowBox = createContext(false);

/** The phone layout: a phone-width window, or a box in `NarrowBox`. */
export function usePhoneLayout(): boolean {
  const phone = useMediaQuery(PHONE_QUERY);
  const narrow = useContext(NarrowBox);
  return phone || narrow;
}
