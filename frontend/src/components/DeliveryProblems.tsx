/**
 * The approval delivery problems of the installation (TASK-138): why the
 * last approval notification did not reach each approver. Nothing when the
 * list is empty.
 */
export function DeliveryProblems({
  problems,
}: {
  problems: string[] | undefined;
}) {
  if (!problems || problems.length === 0) return null;
  return (
    <div className="warning-box" role="alert">
      <p>Approval notifications do not reach every approver:</p>
      <ul>
        {problems.map((p) => (
          <li key={p}>{p}</li>
        ))}
      </ul>
    </div>
  );
}
