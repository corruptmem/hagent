/**
 * The stop of the turn that runs, at the place of the send button (TASK-307). It
 * takes a press only after it stood there for a moment (`SettledButton`), so the
 * second tap on Send, or on the stop of the turn before, stops nothing.
 */
import { Icon } from "../../components/ui";
import { NOTES } from "../../help";
import { SettledButton } from "./SettledButton";

export function StopButton({
  itemId,
  stopping,
  onStop,
}: {
  itemId: string;
  stopping: boolean;
  onStop: (itemId: string) => void;
}) {
  return (
    <SettledButton
      className="composer-send composer-stop"
      aria-label={stopping ? "Stopping" : "Stop"}
      title={NOTES.stopTurn}
      aim={itemId}
      aria-busy={stopping}
      aria-disabled={stopping}
      onPress={() => {
        if (!stopping) onStop(itemId);
      }}
    >
      {stopping ? null : <Icon name="stop" size={16} />}
    </SettledButton>
  );
}
