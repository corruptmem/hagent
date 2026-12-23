/** The place of a screen while its chunk loads (TASK-185): no text and
 * no motion, so a fast load shows no flash. */
export function PagePending() {
  return <div className="page-pending" aria-busy="true" />;
}
