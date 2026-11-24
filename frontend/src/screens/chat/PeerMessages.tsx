import type { ChatToolCall } from "../../api/types";
import { StatusChip } from "../../components/ui";
import { sentMessages } from "./peerInfo";

/**
 * The messages that an invocation sent to peer agents, one line each,
 * below the row of the invocation. A refused message shows its code.
 */
export function SentMessages({ calls }: { calls: ChatToolCall[] }) {
  const sent = sentMessages(calls);
  if (sent.length === 0) return null;
  return (
    <ul className="chat-peer-sent" aria-label="Messages to peer agents">
      {sent.map((m) => (
        <li key={m.seq}>
          <StatusChip tone={m.ok ? "info" : "error"}>
            {m.ok ? `To ${m.to}` : `Not sent to ${m.to}`}
          </StatusChip>{" "}
          <span className="chat-peer-text">{m.text}</span>
          {m.ok ? null : (
            <>
              {" "}
              <code>{m.errorCode ?? "error"}</code>
            </>
          )}
        </li>
      ))}
    </ul>
  );
}
