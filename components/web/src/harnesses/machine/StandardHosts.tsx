import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { STANDARD_HOSTS_TEXT as TEXT } from "../../help";
import { useStandardHosts } from "./useStandardHosts";

/** The fold that shows the hosts. */
export function StandardHosts() {
  const { hosts, error } = useStandardHosts();
  if (!hosts) return <ErrorMessage error={error} />;
  return (
    <details className="standard-hosts">
      <summary>{TEXT.count(hosts.length)}</summary>
      <ul aria-label={TEXT.list}>
        {hosts.map((host) => (
          <li key={host}>
            <code>{nameText(host, 300)}</code>
          </li>
        ))}
      </ul>
    </details>
  );
}
