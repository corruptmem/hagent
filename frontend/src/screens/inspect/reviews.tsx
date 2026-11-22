import type { ReviewSchedule } from "../../api/types";
import { Json } from "./common";

/** The review brief: the note and the data for the next review. */
export function ReviewBrief({ review }: { review: ReviewSchedule }) {
  const brief = review.brief;
  if (!brief) return <>none</>;
  return (
    <>
      {brief.note ? <div>{brief.note}</div> : null}
      {brief.data !== undefined ? (
        <Json value={brief.data} label="Brief data" />
      ) : null}
    </>
  );
}
