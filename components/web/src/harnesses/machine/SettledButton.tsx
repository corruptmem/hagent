/**
 * A button for an action that the operator must mean: Approve, Undo, Revert
 * and Delete of a version. A press does nothing while the button is new or
 * just moved (`settled.ts`).
 */
import { useLayoutEffect, useRef, type ComponentProps } from "react";
import { isSettled, watch } from "./settled";

export function SettledButton({
  onPress,
  ...props
}: Omit<
  ComponentProps<"button">,
  "onClick" | "onPointerDown" | "onKeyDown" | "ref" | "type"
> & { onPress: () => void }) {
  const node = useRef<HTMLButtonElement>(null);
  // A press that began too early stays refused at its release.
  const early = useRef(false);
  useLayoutEffect(() => (node.current ? watch(node.current) : undefined), []);
  return (
    <button
      {...props}
      ref={node}
      type="button"
      onPointerDown={() => {
        early.current = !node.current || !isSettled(node.current);
      }}
      onKeyDown={() => {
        early.current = false;
      }}
      onClick={() => {
        const meant =
          !early.current && node.current !== null && isSettled(node.current);
        early.current = false;
        if (meant) onPress();
      }}
    />
  );
}
