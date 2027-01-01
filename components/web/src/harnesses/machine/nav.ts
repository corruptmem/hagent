import { createContext, use } from "react";

/** How a part of the machine chat opens a panel (TASK-210.22). */
export interface MachineNav {
  open: (panel: string) => void;
  /** Open the trace panel at one turn. */
  openTrace: (traceId: string) => void;
  /** Scroll the chat to a message. At phone width it closes the panel. */
  showMessage: (messageId: string) => void;
  /** The turn that the trace panel marks, or null. */
  trace: string | null;
  /** True in the pins panel: its cards need no link to it. */
  inPins?: boolean;
  /** The operator lets the agent send critical messages
   * (`machine.notify_critical`). Without it none shows as critical. */
  criticalAllowed: boolean;
}

export const MachineNavContext = createContext<MachineNav>({
  open: () => undefined,
  openTrace: () => undefined,
  showMessage: () => undefined,
  trace: null,
  criticalAllowed: false,
});

/** Keep the end of the chat in view, if the person reads there. A text that grows
 * calls it, because the chat itself does not draw again (TASK-310). */
export const FollowContext = createContext<() => void>(() => undefined);

export function useFollow(): () => void {
  return use(FollowContext);
}

export function useMachineNav(): MachineNav {
  return use(MachineNavContext);
}
