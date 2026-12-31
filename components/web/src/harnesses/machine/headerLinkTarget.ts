import type { HeaderLink } from "../../api/machineChat";

/** The address and the host of a link, or null for a link that is off. The app
 * checked the address; an address with another form does not open. */
export function linkTarget(
  link: HeaderLink,
): { href: string; host: string | null } | null {
  if (link.state !== "active" || !link.url) return null;
  try {
    const url = new URL(link.url);
    if (url.username || url.password) return null;
    if (link.port !== null)
      // The page of a port, on the origin that the app gave this agent.
      return url.protocol === "https:" || url.protocol === "http:"
        ? { href: url.href, host: null }
        : null;
    return url.protocol === "https:"
      ? { href: url.href, host: url.host }
      : null;
  } catch {
    return null;
  }
}
