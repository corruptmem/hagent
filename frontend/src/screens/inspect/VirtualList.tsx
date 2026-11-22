import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useScrollFocus } from "../../components/ui/useScrollFocus";

/** The height that the list assumes before the browser lays it out. */
const FALLBACK_HEIGHT = 600;

/**
 * A list with fixed-height rows that renders only the rows in view
 * (virtualisation), so that thousands of rows stay fast. The list scrolls
 * inside its own box. `onNearEnd` runs when the last rows come into view,
 * for example to load the next page.
 */
export function VirtualList<T>({
  items,
  rowHeight,
  label,
  getKey,
  renderRow,
  onNearEnd,
  onScroll,
  overscan = 8,
  topKey,
}: {
  items: T[];
  rowHeight: number;
  label: string;
  getKey: (item: T) => string;
  renderRow: (item: T, index: number) => ReactNode;
  onNearEnd?: (() => void) | undefined;
  onScroll?: (scrollTop: number) => void;
  overscan?: number;
  /** A change scrolls the list back to the top. */
  topKey?: number;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [height, setHeight] = useState(FALLBACK_HEIGHT);
  useScrollFocus(box);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => {
      setHeight(el.clientHeight || FALLBACK_HEIGHT);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => {
      observer.disconnect();
    };
  }, []);

  // A new `topKey` resets the window during render, and the effect moves
  // the scroll box (React: "adjusting state when a prop changes").
  const [lastTopKey, setLastTopKey] = useState(topKey);
  if (topKey !== lastTopKey) {
    setLastTopKey(topKey);
    setScrollTop(0);
  }
  useEffect(() => {
    if (topKey !== undefined && box.current) box.current.scrollTop = 0;
  }, [topKey]);

  const first = Math.max(0, Math.floor(scrollTop / rowHeight) - overscan);
  const last = Math.min(
    items.length,
    Math.ceil((scrollTop + height) / rowHeight) + overscan,
  );

  useEffect(() => {
    if (onNearEnd && items.length > 0 && last >= items.length - overscan) {
      onNearEnd();
    }
  }, [last, items.length, overscan, onNearEnd]);

  return (
    <div
      ref={box}
      className="virtual-list"
      onScroll={(e) => {
        const top = e.currentTarget.scrollTop;
        setScrollTop(top);
        onScroll?.(top);
      }}
    >
      <ul
        aria-label={label}
        style={{ height: `${String(items.length * rowHeight)}px` }}
      >
        {items.slice(first, last).map((item, offset) => {
          const index = first + offset;
          return (
            <li
              key={getKey(item)}
              aria-setsize={items.length}
              aria-posinset={index + 1}
              style={{
                top: `${String(index * rowHeight)}px`,
                height: `${String(rowHeight)}px`,
              }}
            >
              {renderRow(item, index)}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
