import type {
  MessagePerson,
  NoticeReceiver,
  NoticeState,
} from "../../api/machineChat";
import { Icon } from "../../components/ui";
import { noticeText } from "./noticeText";

/** Who got the notice of a message (TASK-267.4). */
export function NoticeLine({
  notice,
  to,
  named,
}: {
  notice?: NoticeState | undefined;
  to?: NoticeReceiver[] | "unknown" | null | undefined;
  /** The people for whom the message is. */
  named?: MessagePerson[] | null | undefined;
}) {
  const found = noticeText(notice, to, named);
  if (!found) return null;
  return (
    <p className={found.problem ? "machine-notice problem" : "machine-notice"}>
      <Icon name="bell" size={12} />
      <span>{found.text}</span>
    </p>
  );
}
