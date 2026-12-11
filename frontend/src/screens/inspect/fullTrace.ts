import { createContext } from "react";

/** True when a run of the Invocations list opens the full trace page, not
 * the side panel of the Report route: the list is in a panel of another
 * page (TASK-231.10). */
export const FullTrace = createContext(false);
