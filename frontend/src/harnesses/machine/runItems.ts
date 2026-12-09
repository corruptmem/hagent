/** The pure helpers of the run view (TASK-210.5). */
import type { AguiItem } from "../../api/types";
import { groupPhrase, toolName } from "../../toolNames";

export type ToolItem = Extract<AguiItem, { kind: "tool" }>;

/** One block of the view: a text, a group of tool calls, or one item. */
export type Block =
  | { kind: "tools"; key: string; tools: ToolItem[] }
  | { kind: "item"; key: string; item: AguiItem };

/** The items of a run in blocks: tool calls next to each other group. */
export function blocks(items: AguiItem[]): Block[] {
  const out: Block[] = [];
  items.forEach((item, i) => {
    if (item.kind === "step" || item.kind === "state") return;
    if (item.kind === "custom") return;
    if (item.kind === "text" && item.role !== "assistant") return;
    const last = out.at(-1);
    if (item.kind === "tool") {
      if (last?.kind === "tools") last.tools.push(item);
      else out.push({ kind: "tools", key: `t${String(i)}`, tools: [item] });
      return;
    }
    out.push({ kind: "item", key: `i${String(i)}`, item });
  });
  return out;
}

/** The summary of a group of tool calls: "Called 2 tools" and similar. */
export function groupLine(tools: ToolItem[]): string {
  const groups = new Set(tools.map((t) => toolName(t.name).group));
  const [first] = groups;
  const group = groups.size === 1 && first !== undefined ? first : "other";
  const phrase = groupPhrase(group, tools.length);
  return phrase.charAt(0).toUpperCase() + phrase.slice(1);
}

/** The resource URI of an MCP Apps activity, or null. */
export function viewUri(content: unknown): string | null {
  if (content === null || typeof content !== "object") return null;
  const uri = (content as Record<string, unknown>).resourceUri;
  return typeof uri === "string" ? uri : null;
}
