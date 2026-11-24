import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  useLayoutEffect,
  useEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
  type SyntheticEvent,
} from "react";
import { api } from "../../api/client";
import {
  agentsQuery,
  chatHeadQuery,
  chatOlderQuery,
  keys,
} from "../../api/queries";
import type { ChatEntry, ChatMessage, ChatTimelinePage } from "../../api/types";
import { aboutText } from "../../components/about";
import { ErrorMessage } from "../../components/ErrorMessage";
import { EmptyState, Loading } from "../../components/ui";
import { useScrollFocus } from "../../components/ui/useScrollFocus";
import { NOTES } from "../../help";
import { EntryView } from "./Entries";
import { dayLabel, localDay } from "../inspect/format";
import { OPEN, STATUS, entryKey } from "./entryInfo";

/** The view counts as "at the bottom" within this distance (px). */
export const END_SLACK = 48;
/** Older entries load when the view is this close to the top (px). */
export const LOAD_AT = 240;
/** The height of the row above the oldest entry (px). */
const OLDER_ROW = 48;

/** One row of the virtual list. */
type Row =
  | { kind: "entry"; key: string; entry: ChatEntry }
  | { kind: "day"; key: string; label: string }
  | { kind: "pending"; key: string; text: string };

function estimate(row: Row | undefined): number {
  if (!row || row.kind === "pending") return 120;
  if (row.kind === "day") return 40;
  const entry = row.entry;
  if (entry.type === "epoch") return 72;
  return entry.source === "chat" ? 180 : 48;
}

/**
 * Lists of entries, each newest first, merged into one list, newest
 * first, with no entry twice. The first list that holds an entry gives
 * its version, so the newest read wins.
 *
 * The screen merges the head page (the newest page, which the change
 * events and the poll update), a gap (pages below a new head page that
 * does not meet the bridge), the bridge (all earlier reads of the head
 * page since the first scroll up) and the older pages (which load once,
 * from the cursor of the head page at the first scroll up).
 */
function merge(lists: ChatEntry[][]): ChatEntry[] {
  const seen = new Set<string>();
  const out: ChatEntry[] = [];
  for (const list of lists) {
    for (const entry of list) {
      const key = entryKey(entry);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(entry);
    }
  }
  return out;
}

/** The newest chat message of a list, oldest first. */
function lastChat(entries: ChatEntry[]): ChatMessage | undefined {
  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const e = entries[i];
    if (e?.type === "turn" && e.source === "chat") return e;
  }
  return undefined;
}

/**
 * The height that lets the chat panel fill the window below its top. On
 * a small screen, the panel takes most of the window and the page
 * scrolls to show it.
 */
function useFillHeight(ref: RefObject<HTMLElement | null>): number | null {
  const [height, setHeight] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => {
      const top = el.getBoundingClientRect().top + window.scrollY;
      const fill = Math.floor(window.innerHeight - top - 16);
      setHeight(
        fill >= 360
          ? fill
          : Math.max(320, Math.floor(window.innerHeight * 0.85)),
      );
    };
    update();
    window.addEventListener("resize", update);
    // Content above the panel (a compaction summary, a warning) can
    // change its top after the first render.
    const above = el.parentElement;
    const observer =
      above && typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(update)
        : null;
    observer?.observe(above as Element);
    return () => {
      window.removeEventListener("resize", update);
      observer?.disconnect();
    };
  }, [ref]);
  return height;
}

/**
 * The conversation: a scrolling, virtual list with the newest entry at
 * the bottom, and the message box under it (task-44).
 */
export function Thread({
  agentId,
  about,
  disabled,
}: {
  agentId: string;
  about?: string | undefined;
  disabled: boolean;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const panelRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const height = useFillHeight(panelRef);
  useScrollFocus(scrollRef);

  // The message box. An `about` item fills it (task-31.3).
  const agents = useQuery({ ...agentsQuery(), enabled: Boolean(about) });
  const aboutName = about?.startsWith("agent:")
    ? agents.data?.find((a) => a.id === about.split(":")[1])?.name
    : undefined;
  const [text, setText] = useState(about ? aboutText(about) : "");
  const [named, setNamed] = useState(false);
  // Add the agent name to the untouched start text when the list arrives.
  if (about && aboutName && !named) {
    setNamed(true);
    if (text === aboutText(about)) setText(aboutText(about, aboutName));
  }

  // The data: the head page, the bridge, a gap and the older pages.
  const head = useQuery(chatHeadQuery(agentId));
  const [older, setOlder] = useState<{
    start: string;
    bridge: ChatEntry[];
    seen: ChatTimelinePage;
  } | null>(null);
  const [gap, setGap] = useState<{ start: string; head: ChatEntry[] } | null>(
    null,
  );
  const history = useInfiniteQuery({
    ...chatOlderQuery(agentId, older?.start ?? ""),
    enabled: older != null,
  });
  const gapPages = useInfiniteQuery({
    ...chatOlderQuery(agentId, gap?.start ?? ""),
    enabled: gap != null,
  });
  // Each new read of the head page goes into the bridge, so entries that
  // leave the head page stay. When more new entries than one page arrive
  // between two reads, the head page and the bridge do not meet: the
  // pages below the new head page fill the gap.
  if (older && head.data && older.seen !== head.data && !gap) {
    const known = new Set(older.bridge.map(entryKey));
    if (
      !head.data.next_cursor ||
      head.data.entries.some((e) => known.has(entryKey(e)))
    ) {
      setOlder({
        ...older,
        seen: head.data,
        bridge: merge([head.data.entries, older.bridge]),
      });
    } else {
      setOlder({ ...older, seen: head.data });
      setGap({ start: head.data.next_cursor, head: head.data.entries });
    }
  }
  const gapEntries = useMemo(
    () => gapPages.data?.pages.flatMap((p) => p.entries) ?? [],
    [gapPages.data],
  );
  const gapClosed =
    gap != null &&
    older != null &&
    (gapPages.isError ||
      (gapPages.isSuccess &&
        !gapPages.isFetchingNextPage &&
        (!gapPages.hasNextPage ||
          gapEntries.some((e) =>
            older.bridge.some((b) => entryKey(b) === entryKey(e)),
          ))));
  if (gap && older && gapClosed) {
    setOlder({
      ...older,
      bridge: merge([gap.head, gapEntries, older.bridge]),
    });
    setGap(null);
  }
  useEffect(() => {
    if (
      gap &&
      !gapClosed &&
      gapPages.isSuccess &&
      gapPages.hasNextPage &&
      !gapPages.isFetchingNextPage
    ) {
      void gapPages.fetchNextPage();
    }
  });
  const entries = useMemo(
    () =>
      merge([
        head.data?.entries ?? [],
        gap?.head ?? [],
        gapEntries,
        older?.bridge ?? [],
        history.data?.pages.flatMap((p) => p.entries) ?? [],
      ]).reverse(),
    [head.data, gap, gapEntries, older, history.data],
  );
  // A failed older page does not load again on its own. The row at the
  // top offers a retry.
  const olderFailed =
    older != null &&
    (history.isFetchNextPageError || (history.isError && !history.data));
  const hasOlder = older
    ? history.hasNextPage
    : Boolean(head.data?.next_cursor);
  // The list holds the oldest entry of the history.
  const atStart = older
    ? history.isSuccess && !history.hasNextPage && !history.isFetching
    : head.data != null && !head.data.next_cursor;
  const fetchingOlder =
    older != null &&
    !olderFailed &&
    (history.isPending || history.isFetchingNextPage);
  const loadOlder = () => {
    if (fetchingOlder || olderFailed || !head.data) return;
    if (!older) {
      if (head.data.next_cursor) {
        setOlder({
          start: head.data.next_cursor,
          bridge: head.data.entries,
          seen: head.data,
        });
      }
    } else if (history.hasNextPage) {
      void history.fetchNextPage();
    }
  };
  const retryOlder = () => {
    if (history.data) void history.fetchNextPage();
    else void history.refetch();
  };

  // Send a message. The message shows as a pending bubble until the
  // timeline holds its turn.
  const [sent, setSent] = useState<{ id: string; text: string } | null>(null);
  const stick = useRef(false);
  const send = useMutation({
    mutationFn: (message: string) => api.sendChatMessage(agentId, message),
    onError: () => {
      stick.current = false;
    },
    onSuccess: (result, message) => {
      setText("");
      setSent({ id: result.invocation_id, text: message });
      void client.invalidateQueries({ queryKey: keys.chat });
      // The item is sent, so a reload must not fill the box again.
      if (about) {
        void navigate({
          to: "/agents/$agentId/chat",
          params: { agentId },
          search: {},
          replace: true,
        });
      }
    },
  });
  const present = sent
    ? entries.some((e) => e.type === "turn" && e.invocation_id === sent.id)
    : false;
  if (sent && present) setSent(null);
  const pendingText = send.isPending ? send.variables : sent?.text;
  const rows = useMemo<Row[]>(() => {
    // A day line above the first entry of each local day (task-56). The
    // oldest loaded entry gets one only at the start of the history: an
    // older page that arrives later must not remove a line, or the rows
    // in view would move.
    let lastDay = !atStart && entries[0] ? localDay(entries[0].created_at) : "";
    const list: Row[] = [];
    for (const entry of entries) {
      const day = localDay(entry.created_at);
      if (day !== lastDay) {
        // Its own row: an older page that adds a day line above the rows
        // in view does not move them (the list anchors to the end).
        list.push({
          kind: "day",
          key: `day:${day}`,
          label: dayLabel(entry.created_at),
        });
      }
      lastDay = day;
      list.push({ kind: "entry", key: entryKey(entry), entry });
    }
    if (pendingText != null) {
      list.push({ kind: "pending", key: "pending", text: pendingText });
    }
    return list;
  }, [entries, pendingText, atStart]);

  // The virtualizer returns new values on each render, so the React
  // Compiler does not memoize this component. That is correct here.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (i) => estimate(rows[i]),
    getItemKey: (i) => rows[i]?.key ?? i,
    overscan: 6,
    paddingStart: OLDER_ROW,
    paddingEnd: 8,
    // Keep the view still when older pages arrive above it, and keep it
    // at the bottom when new entries arrive below it.
    anchorTo: "end",
    followOnAppend: true,
    scrollEndThreshold: END_SLACK,
    useFlushSync: false,
  });

  // Pinning: the view starts at the bottom, and a send goes there.
  const [atEnd, setAtEnd] = useState(true);
  const started = useRef(false);
  const ready = rows.length > 0;
  useLayoutEffect(() => {
    if (ready && !started.current) {
      started.current = true;
      virtualizer.scrollToEnd();
    }
  }, [ready, virtualizer]);
  // A send goes to the bottom when its row (the pending message or its
  // turn) arrives.
  const lastKey = rows.at(-1)?.key ?? "";
  useLayoutEffect(() => {
    if (stick.current) {
      stick.current = false;
      virtualizer.scrollToEnd();
    }
  }, [lastKey, virtualizer]);

  // A row at the bottom can grow after it arrived (a running turn gets its
  // reply and its footer). While the view is at the bottom, it follows
  // (task-56): followOnAppend reacts only to new rows.
  const totalSize = virtualizer.getTotalSize();
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!atEnd || !el) return;
    if (el.scrollHeight - el.scrollTop - el.clientHeight > 1) {
      virtualizer.scrollToEnd();
    }
  }, [totalSize, atEnd, virtualizer]);

  // New entries below the view while the person reads older ones.
  const [seenKey, setSeenKey] = useState(lastKey);
  if (atEnd && seenKey !== lastKey) setSeenKey(lastKey);
  const unseen = !atEnd && seenKey !== lastKey;

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const end = el.scrollHeight - el.scrollTop - el.clientHeight <= END_SLACK;
    setAtEnd(end);
    if (el.scrollTop < LOAD_AT) loadOlder();
  };
  // Load more when the list does not fill the view, or when an older
  // page left the view near the top.
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !head.data || fetchingOlder || olderFailed || !hasOlder) {
      return;
    }
    if (el.scrollTop < LOAD_AT || el.scrollHeight <= el.clientHeight + 1) {
      loadOlder();
    }
  });

  // One status message for the newest chat turn, so that a screen reader
  // does not read old replies again when they scroll into view.
  const last = lastChat(entries);
  const [seenTurn, setSeenTurn] = useState<string | null>(null);
  const [announce, setAnnounce] = useState("");
  const turnState = last ? `${last.invocation_id}:${last.status}` : null;
  if (turnState !== seenTurn) {
    if (last && seenTurn?.startsWith(last.invocation_id)) {
      setAnnounce(
        last.status === "waiting_approval"
          ? "The agent waits for an approval."
          : OPEN.has(last.status)
            ? ""
            : `The agent turn ended: ${STATUS[last.status][0]}.`,
      );
    }
    setSeenTurn(turnState);
  }

  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    if (!text.trim() || send.isPending || disabled) return;
    // A send always goes to the bottom, where the pending message shows.
    stick.current = true;
    send.mutate(text);
  };
  const empty =
    head.data && !hasOlder && !entries.some((e) => e.type === "turn");
  const items = virtualizer.getVirtualItems();
  return (
    <section
      ref={panelRef}
      className="chat-thread"
      aria-label="Chat"
      style={height ? { height } : undefined}
    >
      {head.isPending ? <Loading /> : null}
      <ErrorMessage error={head.error ?? history.error} />
      {empty ? (
        <EmptyState>
          Write a message to start. Each message runs a real agent turn, with
          its tools, approvals and budget. The turns of the other sources also
          show here.
        </EmptyState>
      ) : null}
      <div className="chat-scroll" ref={scrollRef} onScroll={onScroll}>
        <div
          className="chat-list"
          role="list"
          aria-label="Chat history"
          aria-busy={fetchingOlder}
          style={{ height: virtualizer.getTotalSize() }}
        >
          <div
            className="chat-older"
            role="listitem"
            style={{ height: OLDER_ROW }}
          >
            {fetchingOlder ? (
              <Loading inline text="Loading older entries…" />
            ) : olderFailed ? (
              <span>
                <span className="muted">Older entries did not load. </span>
                <button
                  type="button"
                  className="link"
                  title={NOTES.chatOlderRetry}
                  onClick={retryOlder}
                >
                  Try again
                </button>
              </span>
            ) : hasOlder ? (
              <button
                type="button"
                className="link"
                title={NOTES.chatOlder}
                onClick={loadOlder}
              >
                Load older entries
              </button>
            ) : head.data && entries.length > 0 ? (
              <span className="muted">This is the start of the history.</span>
            ) : null}
          </div>
          {items.map((item) => {
            const row = rows[item.index];
            if (!row) return null;
            return (
              <div
                key={item.key}
                data-index={item.index}
                ref={virtualizer.measureElement}
                role="listitem"
                className={
                  row.kind === "day" ? "chat-row chat-day-row" : "chat-row"
                }
                style={{ transform: `translateY(${String(item.start)}px)` }}
              >
                {row.kind === "pending" ? (
                  <PendingRow text={row.text} />
                ) : row.kind === "day" ? (
                  <div className="chat-day">
                    <span>{row.label}</span>
                  </div>
                ) : (
                  <EntryView agentId={agentId} entry={row.entry} />
                )}
              </div>
            );
          })}
        </div>
      </div>
      <div className="chat-jump-wrap">
        {atEnd ? null : (
          <button
            type="button"
            className="chat-jump"
            title={NOTES.chatJump}
            onClick={() => {
              setAtEnd(true);
              virtualizer.scrollToEnd();
              boxRef.current?.focus({ preventScroll: true });
            }}
          >
            {unseen ? "New entries: jump to latest" : "Jump to latest"}
          </button>
        )}
      </div>
      <p className="visually-hidden" role="status">
        {announce}
      </p>
      <Composer
        boxRef={boxRef}
        text={text}
        setText={setText}
        disabled={disabled}
        pending={send.isPending}
        error={send.error}
        onSubmit={submit}
      />
    </section>
  );
}

/** A sent message before the timeline holds its turn. */
function PendingRow({ text }: { text: string }) {
  return (
    <div className="chat-message chat-pending">
      <div className="chat-bubble user pending">
        <span className="visually-hidden">You: </span>
        <span className="chat-user-text">{text}</span>
        <div className="chat-meta">
          <span className="spinner" aria-hidden="true" />
          Sending…
        </div>
      </div>
    </div>
  );
}

/** The message box: several lines, Ctrl+Enter sends. */
function Composer({
  boxRef,
  text,
  setText,
  disabled,
  pending,
  error,
  onSubmit,
}: {
  boxRef: RefObject<HTMLTextAreaElement | null>;
  text: string;
  setText: (text: string) => void;
  disabled: boolean;
  pending: boolean;
  error: Error | null;
  onSubmit: (e: SyntheticEvent) => void;
}) {
  // Grow with the text, up to the maximum height of the style.
  useLayoutEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    box.style.height = "";
    if (box.scrollHeight > box.clientHeight) {
      box.style.height = `${String(box.scrollHeight + 2)}px`;
    }
  }, [boxRef, text]);
  return (
    <form className="chat-composer" onSubmit={onSubmit}>
      <ErrorMessage error={error} />
      <div className="chat-composer-row">
        <label htmlFor="chat-text" className="visually-hidden">
          Message
        </label>
        <textarea
          ref={boxRef}
          id="chat-text"
          rows={2}
          value={text}
          maxLength={8000}
          disabled={disabled}
          placeholder="Write a message. Ctrl+Enter sends."
          aria-describedby="chat-text-help"
          onChange={(e) => {
            setText(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) onSubmit(e);
          }}
        />
        <button
          type="submit"
          className="primary"
          disabled={disabled || !text.trim() || pending}
          aria-busy={pending}
        >
          Send
        </button>
      </div>
      <small className="visually-hidden" id="chat-text-help">
        {NOTES.chatComposer}
      </small>
    </form>
  );
}
