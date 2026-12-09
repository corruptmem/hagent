/**
 * The AG-UI runs of a machine agent in the chat (TASK-210.5).
 *
 * The app folds the events of each run into items. The view shows the
 * text of the agent, the tool calls in groups with friendly names, the
 * reasoning closed, and the MCP Apps views as cards. Steps, state and
 * custom events are run plumbing: the Inspect trace shows them.
 */
import type { AguiItem, AguiRun } from "../../api/types";
import { Markdown } from "../../components/Markdown";
import { cutText } from "../../components/markdownText";
import { ShowMore } from "../../components/ShowMore";
import { CodeBlock, LazyDetails, StatusChip } from "../../components/ui";
import type { RunViewProps } from "../registry";
import { toolName } from "../../toolNames";
import { blocks, groupLine, viewUri, type ToolItem } from "./runItems";
import { McpAppView } from "./McpAppView";

const RESULT_CUT: [number, number] = [40, 4000];

function ToolGroupView({ tools }: { tools: ToolItem[] }) {
  return (
    <LazyDetails
      className="chat-tools agui-tools"
      summary={<span>{groupLine(tools)}</span>}
    >
      {() => (
        <ul aria-label="Tool calls">
          {tools.map((t) => (
            <li key={t.tool_call_id}>
              <ToolRow tool={t} />
            </li>
          ))}
        </ul>
      )}
    </LazyDetails>
  );
}

function ToolRow({ tool }: { tool: ToolItem }) {
  return (
    <LazyDetails
      className="chat-tool"
      summary={
        <>
          <span>{toolName(tool.name).label}</span>{" "}
          {tool.done ? null : <StatusChip tone="info">running</StatusChip>}
        </>
      }
    >
      {() => (
        <>
          <code className="muted">{tool.name}</code>
          {tool.args ? (
            <ShowMore
              full={tool.args}
              cut={cutText(tool.args, ...RESULT_CUT)}
              render={(t) => <CodeBlock label="Arguments">{t}</CodeBlock>}
            />
          ) : null}
          {tool.result !== null ? (
            <ShowMore
              full={tool.result}
              cut={cutText(tool.result, ...RESULT_CUT)}
              render={(t) => <CodeBlock label="Result">{t}</CodeBlock>}
            />
          ) : null}
        </>
      )}
    </LazyDetails>
  );
}

function ItemView({ item, agentId }: { item: AguiItem; agentId: string }) {
  switch (item.kind) {
    case "text":
      return <Markdown text={item.text} />;
    case "reasoning":
      return (
        <LazyDetails
          className="agui-reasoning"
          summary={<span className="muted">Reasoning</span>}
        >
          {() => <p className="agui-reasoning-text">{item.text}</p>}
        </LazyDetails>
      );
    case "activity": {
      const uri = viewUri(item.content);
      if (item.activity_type === "mcp-apps" && uri) {
        const content = item.content as Record<string, unknown>;
        return (
          <McpAppView
            agentId={agentId}
            uri={uri}
            toolInput={content.toolInput}
            toolResult={content.result}
          />
        );
      }
      return null;
    }
    case "error":
      return (
        <p className="agui-error">
          <StatusChip tone="error">{item.code ?? "error"}</StatusChip>{" "}
          {item.message ?? "The run failed."}
        </p>
      );
    case "interrupt":
      return (
        <p className="agui-interrupt">
          <StatusChip tone="warning">Waits for you</StatusChip>{" "}
          {item.message ?? item.reason}
        </p>
      );
    default:
      return null;
  }
}

function RunBody({ run, agentId }: { run: AguiRun; agentId: string }) {
  const parts = blocks(run.items);
  return (
    <div className={`agui-run run-${run.status}`} data-run={run.run_id}>
      {parts.map((b) =>
        b.kind === "tools" ? (
          <ToolGroupView key={b.key} tools={b.tools} />
        ) : (
          <ItemView key={b.key} item={b.item} agentId={agentId} />
        ),
      )}
      {run.status === "running" && parts.length === 0 ? (
        <p className="muted">Working…</p>
      ) : null}
      {run.status === "error" && run.error && !hasError(run.items) ? (
        <p className="agui-error">
          <StatusChip tone="error">error</StatusChip> {run.error}
        </p>
      ) : null}
    </div>
  );
}

function hasError(items: AguiItem[]): boolean {
  return items.some((i) => i.kind === "error");
}

/** The runs of one chat entry, oldest first. */
export default function RunView({ agentId, runs }: RunViewProps) {
  return (
    <div className="agui-runs">
      {runs.map((run) => (
        <RunBody key={run.run_id} run={run} agentId={agentId} />
      ))}
    </div>
  );
}
