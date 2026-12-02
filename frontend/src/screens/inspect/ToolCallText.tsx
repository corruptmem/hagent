import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { TraceToolCall } from "../../api/types";
import {
  transcriptPartQuery,
  transcriptTurnQuery,
  type TranscriptPart,
  type TranscriptTurn,
} from "../../api/transcript";
import { ErrorMessage } from "../../components/ErrorMessage";
import { CodeBlock } from "../../components/ui";
import { Json } from "./common";

/**
 * The arguments of a tool call. A text argument with more than one line,
 * for example the code of a code tool, shows as its plain text, so that
 * its line breaks do not show as escapes. The other arguments show as
 * JSON. A text value shows as it is.
 */
export function ToolArguments({ value }: { value: unknown }) {
  if (typeof value === "string") {
    return (
      <CodeBlock label="Arguments" variant="content">
        {value}
      </CodeBlock>
    );
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return <Json label="Arguments" value={value} />;
  }
  const entries = Object.entries(value);
  const lines = (v: unknown): v is string =>
    typeof v === "string" && v.includes("\n");
  const texts = entries.filter((e): e is [string, string] => lines(e[1]));
  if (texts.length === 0) return <Json label="Arguments" value={value} />;
  const rest = entries.filter((e) => !lines(e[1]));
  return (
    <>
      {rest.length > 0 ? (
        <Json label="Arguments" value={Object.fromEntries(rest)} />
      ) : null}
      {texts.map(([key, text]) => (
        <CodeBlock key={key} label={`Argument ${key}`} variant="content">
          {text}
        </CodeBlock>
      ))}
    </>
  );
}

/** The conversation turn of a trace: its agent and its turn ID. */
export interface TurnSource {
  agentId: string;
  turnId: number;
}

type ToolCallPart = Extract<TranscriptPart, { kind: "tool_call" }>;

/** The text of `field` from the part in full. */
function PartText({
  agentId,
  turn,
  part,
  field,
  children,
}: {
  agentId: string;
  turn: TranscriptTurn;
  part: ToolCallPart;
  field: "arguments" | "result";
  children: (text: string | null) => ReactNode;
}) {
  const cut = Boolean(part[`${field}_cut`]);
  const full = useQuery({
    ...transcriptPartQuery(agentId, turn, part),
    enabled: cut,
  });
  const loaded = full.data?.part;
  const source =
    loaded?.kind === "tool_call" && loaded.tool_call_id === part.tool_call_id
      ? loaded
      : part;
  if (cut && source === part) {
    return (
      <>
        {children(null)}
        <ErrorMessage error={full.error} />
      </>
    );
  }
  return <>{children(source[field])}</>;
}

/**
 * The full arguments or result of a tool call of a conversation turn. The
 * trace holds a preview of at most 2,000 characters. The conversation
 * routes read the call from the history of the turn in the tree of the
 * agent. The preview shows until the full text loads, and stays when the
 * routes cannot give it (for example when the setting `code_agents` is
 * off).
 */
export function FullToolCallText({
  source,
  call,
  field,
}: {
  source: TurnSource;
  call: TraceToolCall;
  field: "arguments" | "result";
}) {
  const turn = useQuery(transcriptTurnQuery(source.agentId, source.turnId));
  const preview =
    field === "arguments" ? (
      <ToolArguments value={call.arguments} />
    ) : (
      <Json label="Tool result" value={call.result} />
    );
  const part = turn.data?.parts.find(
    (p): p is ToolCallPart =>
      p.kind === "tool_call" && p.tool_call_id === call.tool_call_id,
  );
  if (!turn.data || !part) {
    return (
      <>
        {preview}
        <ErrorMessage error={turn.error} />
      </>
    );
  }
  return (
    <PartText
      agentId={source.agentId}
      turn={turn.data}
      part={part}
      field={field}
    >
      {(text) =>
        text == null ? (
          preview
        ) : field === "arguments" ? (
          <ToolArguments value={parseJson(text)} />
        ) : (
          <CodeBlock label="Tool result" variant="content">
            {text}
          </CodeBlock>
        )
      }
    </PartText>
  );
}

/** The JSON value of `text`, or `text` when it is not JSON. */
function parseJson(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}
