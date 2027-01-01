/**
 * The chat of a machine agent (TASK-210.16, design-machine section 18; the
 * design is TASK-210.22). The agent posts messages, steps and questions
 * through its channel; an operator message goes into the inbox of the
 * agent. The change events (`machine_chat`) reload the newest page.
 *
 * This view owns the layout of the page: the chat column and one panel next
 * to it. `panels/registry.ts` lists the panels. The open panel is in the
 * address (`?view=`). A `/word` in agent text opens a panel and nothing
 * else.
 */
import {
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
  type SyntheticEvent,
} from "react";
import {
  machineChatApi,
  machineChatKeys,
  type MachineEntry,
  type MachineFile,
  type OptionValues,
} from "../../api/machineChat";
import { agentQuery } from "../../api/queries";
import { ErrorMessage } from "../../components/ErrorMessage";
import { MarkdownCommands } from "../../components/markdownCommands";
import { EmptyState, Loading, useMediaQuery } from "../../components/ui";
import { useFillHeight } from "../../components/ui/useFillHeight";
import { NOTES } from "../../help";
import { ChatComposer } from "../../screens/chat/ChatComposer";
import { END_SLACK } from "../../screens/chat/scroll";
import { SIDE_PANEL_QUERY } from "../../screens/chat/views";
import type { ChatViewProps } from "../registry";
import {
  AttachButton,
  BudgetMeter,
  FileChips,
  MAX_FILES,
  OptionControls,
} from "./ComposerTools";
import { ChatBlock } from "./ChatBlock";
import { readDraft, useDraft } from "./chatDraft";
import { changePending, readPending, writePending } from "./chatPending";
import { useOptionValues } from "./chatOptions";
import { OlderRequests } from "./OlderRequests";
import { newSendId } from "./sendId";
import { MachineProblems } from "./MachineProblems";
import { PanelFrame } from "./PanelFrame";
import { StopButton } from "./StopButton";
import { BackgroundNote } from "./BackgroundNote";
import { WorkingLine } from "./WorkingLine";
import { LINE_TEXT, type LineState } from "./workingText";
import {
  blocksOf,
  entryKey,
  isRemark,
  progressOf,
  runningItem,
  useMachinePages,
} from "./entries";
import { FollowContext, MachineNavContext, type MachineNav } from "./nav";
import { useHeldCard } from "./settled";
import { useMarkRead } from "./useMarkRead";
import { MACHINE_COMMANDS, PANEL_TITLES, panelOf } from "./panels/registry";

export default function MachineChat({
  agentId,
  disabled,
  agentLoading,
  onCommand,
  notices,
  view,
  onView,
  message,
  onMessageShown,
}: ChatViewProps) {
  const client = useQueryClient();
  const docked = useMediaQuery(SIDE_PANEL_QUERY);
  const panel = panelOf(view);
  const [trace, setTrace] = useState<string | null>(null);
  const [target, setTarget] = useState<string | null>(null);
  const show = useRef(onView);
  useEffect(() => {
    show.current = onView;
  });
  const shown = useRef(onMessageShown);
  useEffect(() => {
    shown.current = onMessageShown;
  });
  useEffect(() => {
    if (message === null) return;
    // The loaded chat can be older than the notice. So read it again before
    // the search.
    let left = false;
    void client
      .invalidateQueries({ queryKey: machineChatKeys.agent(agentId) })
      .then(() => {
        if (left) return;
        setTarget(message);
        shown.current();
      });
    return () => {
      left = true;
    };
  }, [agentId, message, client]);
  const agent = useQuery(agentQuery(agentId));
  const criticalAllowed =
    agent.data?.definition.machine.notify_critical ?? false;
  const nav = useMemo<MachineNav>(
    () => ({
      trace,
      criticalAllowed,
      open: (name) => {
        setTrace(null);
        show.current(name);
      },
      openTrace: (id) => {
        setTrace(id);
        show.current("trace");
      },
      showMessage: (id) => {
        setTarget(id);
        if (!docked) show.current(null);
      },
    }),
    [trace, criticalAllowed, docked],
  );
  const links = useMemo(
    () => ({ titles: PANEL_TITLES, onOpen: nav.open }),
    [nav],
  );
  const close = () => {
    setTrace(null);
    onView(null);
  };
  return (
    <MachineNavContext value={nav}>
      <MarkdownCommands value={links}>
        <div className={panel && docked ? "chat-layout docked" : "chat-layout"}>
          <div
            className="chat"
            onKeyDown={(e) => {
              // The slash list marks its own Escape as handled.
              if (
                e.key !== "Escape" ||
                e.defaultPrevented ||
                !panel ||
                !docked ||
                !(e.target instanceof Element) ||
                !e.target.closest(".composer textarea")
              )
                return;
              e.preventDefault();
              close();
            }}
          >
            {notices}
            <Conversation
              agentId={agentId}
              disabled={disabled}
              agentLoading={agentLoading}
              onCommand={onCommand}
              // The closed panel gives the focus back first.
              target={docked || !panel ? target : null}
              onTarget={setTarget}
              covered={Boolean(panel) && !docked}
            />
          </div>
          {panel ? (
            <PanelFrame
              key={panel.name}
              agentId={agentId}
              panel={panel}
              docked={docked}
              onClose={close}
            />
          ) : null}
        </div>
      </MarkdownCommands>
    </MachineNavContext>
  );
}

/** A message of the composer, as it goes to the app. */
interface Outgoing {
  id: string;
  text: string;
  options: OptionValues;
  files: MachineFile[];
}

/** How often the chat asks what the agent does, while it has a message. */
const HOLD_MS = 10_000;

/** The most pages that the chat loads to find a message. */
const FIND_PAGES = 20;

/**
 * Scroll to the message `target` and give it the focus. The chat loads older
 * pages until it has the message. True when it did not find the message.
 */
function useShowMessage(
  scrollRef: RefObject<HTMLDivElement | null>,
  pages: ReturnType<typeof useMachinePages>["pages"],
  target: string | null,
  onTarget: (messageId: string | null) => void,
): boolean {
  const [missing, setMissing] = useState(false);
  const { data, isFetching, isFetchNextPageError, hasNextPage, fetchNextPage } =
    pages;
  const loaded = data?.pages.length ?? 0;
  useEffect(() => {
    if (target === null || loaded === 0 || isFetching) return;
    const found = [
      ...(scrollRef.current?.querySelectorAll<HTMLElement>("[data-message]") ??
        []),
    ].find((el) => el.dataset.message === target);
    if (!found && hasNextPage && !isFetchNextPageError && loaded < FIND_PAGES) {
      void fetchNextPage();
      return;
    }
    found?.scrollIntoView({ block: "center" });
    found?.focus({ preventScroll: true });
    setMissing(!found);
    onTarget(null);
  }, [
    target,
    loaded,
    isFetching,
    isFetchNextPageError,
    hasNextPage,
    fetchNextPage,
    onTarget,
    scrollRef,
  ]);
  return missing;
}

function Conversation({
  agentId,
  disabled,
  agentLoading,
  onCommand,
  target,
  onTarget,
  covered,
}: Pick<
  ChatViewProps,
  "agentId" | "disabled" | "agentLoading" | "onCommand"
> & {
  /** The message that the chat must show, or null. */
  target: string | null;
  onTarget: (messageId: string | null) => void;
  /** A panel covers the chat. */
  covered: boolean;
}) {
  const client = useQueryClient();
  const sectionRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const height = useFillHeight(sectionRef);
  const [text, setText] = useDraft(agentId);
  // The newest text of the box, for the end of a send.
  const textRef = useRef(text);
  useEffect(() => {
    textRef.current = text;
  });
  // The files of a message that came back stay with its text after a reload.
  const [files, setFiles] = useState<MachineFile[]>(() => {
    const left = readPending(agentId);
    return left?.back ? left.files : [];
  });
  const { pages, entries } = useMachinePages(agentId);
  const options = useQuery({
    queryKey: machineChatKeys.options(agentId),
    queryFn: () => machineChatApi.options(agentId),
  });
  const [values, setValues, stored] = useOptionValues(
    agentId,
    options.data ?? [],
  );
  // With no declaration the stored values would not go with the message.
  const unread = stored && options.data === undefined;
  const newest = entries.at(-1);
  const newestKey = newest
    ? `${entryKey(newest)}:${newest.type === "message" ? newest.text.length : 0}`
    : "";
  const running = runningItem(entries);
  const busyAgent =
    running !== null || progressOf(entries, null).state !== null;
  // No event comes when a lease ends or when the agent starts to wait. So the chat
  // asks, but only while the agent has or gets a message.
  const problems = useQuery({
    queryKey: machineChatKeys.problems(agentId),
    queryFn: () => machineChatApi.problems(agentId),
    refetchInterval: busyAgent ? HOLD_MS : false,
  });
  const progress = progressOf(entries, problems.data?.hold ?? null);

  // The view follows a new entry or more draft text only while it is at
  // the bottom, and not while the pointer or a finger is on an open request
  // card: a press must land where the operator aimed it. The ref holds the value for the effect, the state for the
  // jump button.
  const [atEnd, setAtEnd] = useState(true);
  const atEndRef = useRef(true);
  const topRef = useRef(0);
  // The newest entry that the view showed at its bottom.
  const lastKey = newest ? entryKey(newest) : "";
  const [seenKey, setSeenKey] = useState("");
  const toEnd = () => {
    atEndRef.current = true;
    setAtEnd(true);
    setSeenKey(lastKey);
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };
  const { handlers: cardHandlers, held } = useHeldCard();
  // The key of the row of each entry, for the life of this chat.
  const [rowKeys] = useState(() => new Map<string, string>());
  // The text of the message on its way.
  const [sending, setSending] = useState<string | null>(null);
  const follow = useCallback(() => {
    const el = scrollRef.current;
    if (!el || !atEndRef.current) return;
    if (held() && el.scrollHeight - el.scrollTop - el.clientHeight > 1) {
      atEndRef.current = false;
      setAtEnd(false);
      return;
    }
    el.scrollTop = el.scrollHeight;
    topRef.current = el.scrollTop;
  }, [held, setAtEnd]);
  useLayoutEffect(() => {
    follow();
    if (scrollRef.current && atEndRef.current) setSeenKey(lastKey);
    // The on-screen keyboard changes the height.
  }, [
    newestKey,
    lastKey,
    progress.state,
    problems.isPending,
    height,
    follow,
    sending,
  ]);
  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const up = el.scrollTop < topRef.current;
    topRef.current = el.scrollTop;
    // A text that grows follows several times each second. So each move up counts:
    // else a slow one never leaves the end (TASK-310).
    const writing = newest?.type === "message" && newest.state === "draft";
    const slack = up && writing ? 1 : END_SLACK;
    const end = el.scrollHeight - el.scrollTop - el.clientHeight <= slack;
    atEndRef.current = end;
    setAtEnd(end);
    if (end) setSeenKey(lastKey);
  };

  // The messages below the newest entry that the operator saw at the
  // bottom. Older pages arrive above it, so they do not count.
  const unseen = atEnd ? 0 : unseenMessages(entries, seenKey);
  const unseenText =
    unseen === 1 ? "1 new message" : unseen > 1 ? `${unseen} new messages` : "";

  // A message is read when the view showed it.
  useMarkRead(
    agentId,
    pages.data?.pages[0]?.read_to,
    atEnd && !covered && seenKey === lastKey,
  );

  const missing = useShowMessage(scrollRef, pages, target, onTarget);

  const send = useMutation({
    mutationKey: ["machine-chat-send", agentId],
    mutationFn: async (sent: Outgoing) => {
      await machineChatApi.send(agentId, sent.text, {
        ...(Object.keys(sent.options).length > 0
          ? { options: sent.options }
          : {}),
        ...(sent.files.length > 0
          ? { attachments: sent.files.map((f) => f.id) }
          : {}),
        client_id: sent.id,
      });
      if (readPending(agentId)?.id === sent.id) writePending(agentId, null);
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
    },
    // The box is free at once, for the next message. The draft goes too: a
    // chat that opens in between must not offer the same message again.
    onMutate: (sent) => {
      setText("");
      setFiles([]);
      setSending(sent.text);
    },
    onError: () => {
      // The app can refuse a value that the agent does not offer any more.
      void client.invalidateQueries({
        queryKey: machineChatKeys.options(agentId),
      });
    },
    onSettled: () => {
      setSending(null);
    },
  });
  const stop = useMutation({
    mutationFn: (itemId: string) => machineChatApi.stopItem(agentId, itemId),
    onSettled: () =>
      client.invalidateQueries({ queryKey: machineChatKeys.agent(agentId) }),
  });
  // When the turn ended before the stop, another item runs.
  const ownStop = running !== null && stop.variables === running.id;
  const stopping = ownStop && stop.isPending;
  // Before the first answer of the app, the chat does not know if the agent
  // works. An agent that is off does not work: its message waits.
  const line: LineState | null = problems.isPending
    ? null
    : stopping
      ? "stopping"
      : disabled && progress.state
        ? "waiting"
        : progress.state;
  // The line goes a moment before the end of the item. The turn still runs, so a
  // screen reader does not hear "Working" again.
  const heard = line ?? (running && !problems.isPending ? "working" : null);
  // The sends of this agent on their way, also of a chat that closed since.
  const flying = useIsMutating({ mutationKey: ["machine-chat-send", agentId] });
  // A message with no answer comes back into the box: after a failure, after
  // a reload and in a chat that opened again during the send. Text that the
  // operator typed since stays, below the message.
  useEffect(() => {
    const cache = client.getMutationCache();
    const giveBack = () => {
      const sends = cache.findAll({
        mutationKey: ["machine-chat-send", agentId],
      });
      // A send that starts is "idle" for a moment.
      if (sends.some((m) => ["idle", "pending"].includes(m.state.status)))
        return;
      const left = readPending(agentId);
      if (!left || left.back) return;
      const typed = readDraft(agentId) || textRef.current;
      setText(typed ? `${left.text}\n${typed}` : left.text);
      setFiles((now) => [...left.files, ...now]);
      writePending(agentId, { ...left, back: true });
    };
    const first = window.setTimeout(giveBack);
    const stop = cache.subscribe(giveBack);
    return () => {
      window.clearTimeout(first);
      stop();
    };
  }, [agentId, client, setText]);
  const busy = send.isPending || flying > 0;

  const upload = useMutation({
    mutationFn: async (chosen: File[]) => {
      for (const file of chosen) {
        const stored = await machineChatApi.upload(agentId, file);
        setFiles((now) => [...now, stored]);
      }
    },
  });

  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    const later = busy || upload.isPending || agentLoading || unread;
    if (!text.trim() || disabled || later) return;
    // A send always goes to the bottom, and its message stays there.
    toEnd();
    const message = {
      text,
      options: values,
      files,
    };
    const of = JSON.stringify([text, values, files.map((f) => f.id)]);
    const left = readPending(agentId);
    const id = left?.of === of ? left.id : newSendId();
    writePending(agentId, { id, of, text, files, back: false });
    send.mutate({ ...message, id });
  };

  return (
    <section
      ref={sectionRef}
      className="chat-thread machine-chat"
      aria-label="Chat"
      style={height ? { height } : undefined}
    >
      <MachineProblems agentId={agentId} />
      {pages.isPending ? <Loading /> : null}
      <ErrorMessage error={pages.error} />
      {missing ? (
        <p className="meta" role="status">
          The message is older than the loaded chat.
        </p>
      ) : null}
      {pages.data ? (
        <OlderRequests agentId={agentId} entries={entries} />
      ) : null}
      {pages.data && entries.length === 0 && sending === null ? (
        <EmptyState>Write a message to start.</EmptyState>
      ) : null}
      <div
        className="chat-scroll"
        ref={scrollRef}
        onScroll={onScroll}
        {...cardHandlers}
      >
        <div
          className="machine-chat-list"
          role="list"
          aria-label="Chat history"
        >
          {pages.hasNextPage ? (
            <div className="chat-older" role="listitem">
              {pages.isFetchingNextPage ? (
                <Loading inline text="Loading older entries…" />
              ) : (
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    void pages.fetchNextPage();
                  }}
                >
                  Load older entries
                </button>
              )}
            </div>
          ) : null}
          <FollowContext value={follow}>
            {blocksOf(entries, rowKeys).map((block, i) => (
              // A tap gives the row the focus, and the row shows its details.
              <div
                key={block.key}
                role="listitem"
                className="machine-row"
                tabIndex={-1}
              >
                <ChatBlock
                  agentId={agentId}
                  block={block}
                  cut={i === 0 && pages.hasNextPage}
                />
              </div>
            ))}
          </FollowContext>
          {sending === null ? null : (
            <div role="listitem" className="machine-row">
              <div className="machine-operator">
                <div className="machine-bubble">
                  <span className="visually-hidden">You: </span>
                  <span className="chat-user-text">{sending}</span>
                </div>
                <span className="meta">Sending…</span>
              </div>
            </div>
          )}
          <BackgroundNote
            agentId={agentId}
            idle={
              !busyAgent && !sending && !disabled && !covered && pages.isSuccess
            }
          />
          {line ? (
            <div role="listitem" className="machine-row">
              <WorkingLine state={line} since={progress.since} />
            </div>
          ) : null}
        </div>
      </div>
      <div className="chat-jump-wrap">
        {atEnd ? null : (
          <button
            type="button"
            className="chat-jump"
            title={NOTES.chatJump}
            onClick={() => {
              toEnd();
              boxRef.current?.focus({ preventScroll: true });
            }}
          >
            {unseenText || "Jump to latest"}
          </button>
        )}
      </div>
      <p className="visually-hidden" role="status">
        {unseenText}
      </p>
      <p className="visually-hidden" role="status">
        {heard ? LINE_TEXT[heard] : ""}
      </p>
      {unread && options.isError ? (
        <div className="machine-skills-failure">
          <p>The message options of the agent did not load.</p>
          <ErrorMessage error={options.error} />
          <button
            type="button"
            className="small"
            onClick={() => {
              void options.refetch();
            }}
          >
            Try again
          </button>
        </div>
      ) : null}
      <ChatComposer
        boxRef={boxRef}
        text={text}
        setText={(next) => {
          setText(next);
          // The operator removed the message: its ID goes with it.
          if (!next && files.length === 0 && readPending(agentId)?.back)
            writePending(agentId, null);
        }}
        commands={MACHINE_COMMANDS}
        disabled={disabled}
        agentLoading={agentLoading || unread}
        pending={busy || upload.isPending}
        error={send.error ?? upload.error ?? (ownStop ? stop.error : null)}
        onSubmit={submit}
        onCommand={onCommand}
        above={
          <FileChips
            files={files}
            onRemove={(id) => {
              const rest = files.filter((f) => f.id !== id);
              setFiles(rest);
              if (readPending(agentId)?.back)
                changePending(agentId, { files: rest });
            }}
          />
        }
        tools={
          <>
            <AttachButton
              busy={upload.isPending}
              disabled={disabled || files.length >= MAX_FILES}
              onFiles={(chosen) => {
                upload.mutate(chosen.slice(0, MAX_FILES - files.length));
              }}
            />
            <OptionControls
              options={options.data ?? []}
              values={values}
              onChange={setValues}
            />
          </>
        }
        gauge={<BudgetMeter agentId={agentId} />}
        stop={
          running &&
          !text.trim() &&
          files.length === 0 &&
          !busy &&
          !upload.isPending ? (
            <StopButton
              itemId={running.id}
              stopping={stopping}
              onStop={stop.mutate}
            />
          ) : null
        }
      />
    </section>
  );
}

/**
 * The number of messages after the entry `seenKey`. A step, a remark, a request and a
 * wake line do not count. A draft does not count either: it can become a remark.
 */
function unseenMessages(entries: MachineEntry[], seenKey: string): number {
  const seen = entries.findIndex((entry) => entryKey(entry) === seenKey);
  if (seen < 0) return 0;
  return entries
    .slice(seen + 1)
    .filter(
      (entry) =>
        entry.type === "message" && entry.state !== "draft" && !isRemark(entry),
    ).length;
}
