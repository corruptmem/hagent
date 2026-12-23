import { useRef } from "react";

/**
 * A function that does nothing while its last call runs. A disabled button is
 * not enough: the second click of a double click can come before React
 * renders the button again (TASK-230). Give it `mutateAsync`; the mutation
 * shows the error.
 */
export function useOneAtATime<T>(
  run: (value: T) => Promise<unknown>,
): (value: T) => void {
  const busy = useRef(false);
  return (value) => {
    if (busy.current) return;
    busy.current = true;
    run(value)
      .catch(() => undefined)
      .finally(() => {
        busy.current = false;
      });
  };
}
