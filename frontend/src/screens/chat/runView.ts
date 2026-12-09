import {
  createContext,
  type ComponentType,
  type LazyExoticComponent,
} from "react";
import type { RunViewProps } from "../../harnesses/registry";

/**
 * The run view of the harness of the agent of the chat (TASK-210.5). The
 * thread provides it from the harness registry, so the entries never ask
 * the kind of the agent.
 */
export const RunViewContext = createContext<{
  agentId: string;
  view: LazyExoticComponent<ComponentType<RunViewProps>> | undefined;
}>({ agentId: "", view: undefined });
