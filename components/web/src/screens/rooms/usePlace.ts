import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from "react";
import { END_SLACK } from "../chat/scroll";

/** The first row that ends below the top edge of the box. */
function firstRow(box: HTMLElement): HTMLElement | undefined {
  const rows = box.querySelectorAll<HTMLElement>("[data-message]");
  let low = 0;
  let high = rows.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    const row = rows[mid];
    if (row && row.offsetTop + row.offsetHeight > box.scrollTop) high = mid;
    else low = mid + 1;
  }
  return rows[low];
}

/**
 * The place of a list of messages that grows at both ends. At the end, the list
 * follows a new message. Else the first message in view stays where it is, also
 * when older messages come above it. The browser does not do this in Safari, so
 * the CSS of the box turns its own way off (`overflow-anchor`).
 *
 * `version` changes with the messages. The rows have `data-message`.
 */
export function usePlace(
  scrollRef: RefObject<HTMLElement | null>,
  listRef: RefObject<HTMLElement | null>,
  version: unknown,
) {
  const [atEnd, setAtEnd] = useState(true);
  const end = useRef(true);
  const place = useRef<{ id: string; top: number } | null>(null);

  const settle = useCallback(() => {
    const box = scrollRef.current;
    if (!box) return;
    const kept = place.current;
    if (end.current) {
      box.scrollTop = box.scrollHeight;
    } else if (kept) {
      const row = box.querySelector<HTMLElement>(`[data-message="${kept.id}"]`);
      if (row) box.scrollTop = row.offsetTop - kept.top;
    }
  }, [scrollRef]);

  useLayoutEffect(settle, [settle, version]);
  // The state of a mention, a formula or the keyboard changes a height later.
  useLayoutEffect(() => {
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(settle);
    if (scrollRef.current) observer.observe(scrollRef.current);
    if (listRef.current) observer.observe(listRef.current);
    return () => {
      observer.disconnect();
    };
  }, [settle, scrollRef, listRef]);

  const onScroll = () => {
    const box = scrollRef.current;
    if (!box) return;
    end.current =
      box.scrollHeight - box.scrollTop - box.clientHeight <= END_SLACK;
    setAtEnd(end.current);
    const row = firstRow(box);
    place.current = row
      ? {
          id: row.dataset.message ?? "",
          top: row.offsetTop - box.scrollTop,
        }
      : null;
  };
  const toEnd = () => {
    end.current = true;
    setAtEnd(true);
    settle();
  };
  return { atEnd, onScroll, toEnd };
}
