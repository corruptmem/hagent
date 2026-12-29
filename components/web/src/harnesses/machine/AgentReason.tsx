/**
 * The reason of a harness request (TASK-260). It is text of the agent, so it
 * never stands alone on a card: it has a label and quotes, below the title of
 * the app. A reason can say something else than the request asks for.
 */
import { CommandText } from "../../components/Markdown";
import { nameText } from "../../components/plainText";

/** The longest reason that the app takes. */
const MAX_REASON = 2000;

export function AgentReason({
  reason,
  max = MAX_REASON,
}: {
  reason: string;
  max?: number;
}) {
  return (
    <figure className="agent-card-reason">
      <figcaption>Reason from the agent</figcaption>
      <blockquote>
        “<CommandText text={nameText(reason, max)} />”
      </blockquote>
    </figure>
  );
}
