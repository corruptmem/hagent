import type { ProgramSender } from "../../api/machineChat";
import { nameText } from "../../components/plainText";
import { PROGRAM_TEXT } from "../../help";

/** Who sent the message of a connected program (TASK-274): the name of the
 * program, then the person who connected it. The program chose its name, so each
 * name is an own element: a name cannot look like the other part. */
export function ProgramName({
  of,
}: {
  of: Partial<ProgramSender> | undefined;
}) {
  const person = of?.user_name;
  return (
    <>
      <bdi className="machine-program-name">
        {nameText(typeof of?.program === "string" ? of.program : "", 100)}
      </bdi>
      {typeof person === "string" ? (
        <span className="machine-program-by">
          {PROGRAM_TEXT.by} <bdi>{nameText(person, 80)}</bdi>
        </span>
      ) : null}
    </>
  );
}
