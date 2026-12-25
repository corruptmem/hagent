import { useQuery } from "@tanstack/react-query";
import { sessionQuery } from "../../api/session";
import type { MessagePerson } from "../../api/machineChat";

const LIST = new Intl.ListFormat("en-GB", { type: "conjunction" });

/** For whom a message is (TASK-267.5): "For you and Ben". All people can read
 * and answer it. A message for everyone has no such line. */
export function Addressees({ to }: { to: MessagePerson[] | null | undefined }) {
  const { data: session } = useQuery(sessionQuery());
  if (!to?.length) return null;
  const reader = session?.person?.id;
  const others = to.filter((p) => p.id !== reader).map((p) => p.name);
  const mine = others.length < to.length;
  return (
    <p className={mine ? "machine-for mine" : "machine-for"}>
      {"For "}
      {LIST.formatToParts(mine ? ["you", ...others] : others).map((part, n) =>
        // The person chose the name: text with a direction of its own.
        part.type === "element" ? <bdi key={n}>{part.value}</bdi> : part.value,
      )}
    </p>
  );
}
