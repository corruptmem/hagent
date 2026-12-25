/** The person of a record (TASK-267.2). An app with no login, and a record
 * from before the login, has none. */
export interface PersonRecord {
  user_id?: string | null;
  user_name?: string | null;
}

/** Who acted: the name, or "You" when the app knows no person. The person
 * chose the name, so it is only text, with a text direction of its own. */
export function Actor({ of }: { of: PersonRecord | null | undefined }) {
  return of?.user_name ? <bdi>{of.user_name}</bdi> : <>You</>;
}
